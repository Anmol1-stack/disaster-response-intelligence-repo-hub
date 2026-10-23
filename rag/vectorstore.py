"""
FAISS vector store built from the embeddings already stored in ChromaDB.

Why: the course asks for a comparison of RAG architectures (ChromaDB
vs FAISS). Embedding the collection again is slow (35 min on this VM for
the 5,698 Ushahidi chunks alone; since 2026-10-21 the collection holds
6,361 chunks of two repositories), so the FAISS index is built from the
SAME vectors Chroma holds: collection.get(include=["embeddings"])
returned the 5,698 x 768 matrix in ~3.4 s before the second repository
was added, and the whole FAISS build over the 6,361 chunks took 583 ms
in the 2026-10-21 ablation (reports/rag-ablation-2026-10-21.json, warm
cache). The embeddings are L2-normalised at ingestion, so an
inner-product index (faiss.IndexFlatIP) returns cosine similarity and
1 - ip is exactly Chroma's cosine distance: both stores can be compared
on identical numbers, and FAISS (exact search) doubles as a correctness
check of Chroma's approximate HNSW index.

FaissStore mimics the small part of the Chroma collection API that
retrieval.py uses (query / get / count / metadata), including the
where-filter shapes {"k": v}, {"k": {"$ne": v}} and {"$and": [...]}.
"""

import time


# Over-fetch factor for filtered queries: search k * 8 vectors, then
# keep those that pass the filter; if fewer than k remain, score every
# vector (brute force) so a narrow filter never returns too few rows.
FILTER_OVERFETCH = 8

DEFAULT_INCLUDE = ("documents", "metadatas")


# ============================================================
# 1. Where-filter Evaluation (Chroma subset)
# ============================================================

def matches_document(document, where_document):
    """
    True when `document` satisfies a Chroma-style where_document clause:
    {"$contains": "text"}, {"$not_contains": "text"}, {"$and": [...]},
    {"$or": [...]}. None/{} matches everything.
    """

    if not where_document:

        return True

    document = document or ""

    for key, condition in where_document.items():

        if key == "$and":

            if not all(matches_document(document, clause) for clause in condition):

                return False

        elif key == "$or":

            if not any(matches_document(document, clause) for clause in condition):

                return False

        elif key == "$contains":

            if str(condition) not in document:

                return False

        elif key == "$not_contains":

            if str(condition) in document:

                return False

        else:

            raise ValueError(f"unsupported where_document operator {key!r}")

    return True


def matches_where(metadata, where):
    """
    True when `metadata` satisfies a Chroma-style where clause:
    equality, {"$eq"/"$ne"/"$in"/"$nin"/"$gt"/"$gte"/"$lt"/"$lte"},
    {"$and": [...]}, {"$or": [...]}. None/{} matches everything.
    Like Chroma, a missing key never matches an equality test.
    """

    if not where:

        return True

    metadata = metadata or {}

    for key, condition in where.items():

        if key == "$and":

            if not all(matches_where(metadata, clause) for clause in condition):

                return False

            continue

        if key == "$or":

            if not any(matches_where(metadata, clause) for clause in condition):

                return False

            continue

        value = metadata.get(key)

        if not isinstance(condition, dict):

            condition = {"$eq": condition}

        for operator, expected in condition.items():

            if operator == "$eq" and not (key in metadata and value == expected):

                return False

            if operator == "$ne" and not (key not in metadata or value != expected):

                return False

            if operator == "$in" and value not in expected:

                return False

            if operator == "$nin" and value in expected:

                return False

            if operator in ("$gt", "$gte", "$lt", "$lte"):

                if value is None:

                    return False

                if operator == "$gt" and not value > expected:

                    return False

                if operator == "$gte" and not value >= expected:

                    return False

                if operator == "$lt" and not value < expected:

                    return False

                if operator == "$lte" and not value <= expected:

                    return False

    return True


# ============================================================
# 2. FAISS Store
# ============================================================

class FaissStore:
    """Exact inner-product index over a Chroma collection's stored vectors."""

    name = "faiss"

    def __init__(self, collection, progress=None):

        import faiss
        import numpy as np

        started = time.perf_counter()

        rows = collection.get(include=["embeddings", "documents", "metadatas"])

        self.ids = list(rows["ids"])

        self.documents = list(rows["documents"] or [])

        self.metadatas = [dict(m or {}) for m in (rows["metadatas"] or [])]

        self.position = {chunk_id: index for index, chunk_id in enumerate(self.ids)}

        self.metadata = dict(getattr(collection, "metadata", None) or {})

        self.collection_name = getattr(collection, "name", "")

        vectors = np.asarray(rows["embeddings"] if len(self.ids) else [], dtype="float32")

        if vectors.ndim != 2:

            vectors = vectors.reshape(len(self.ids), -1) if len(self.ids) else np.zeros((0, 1), dtype="float32")

        self.dimension = int(vectors.shape[1])

        # Ingestion normalises already; normalising again is a no-op that
        # protects the "inner product == cosine" assumption.
        if len(self.ids):

            faiss.normalize_L2(vectors)

        self.vectors = vectors

        self.index = faiss.IndexFlatIP(self.dimension)

        if len(self.ids):

            self.index.add(vectors)

        self.build_ms = round((time.perf_counter() - started) * 1000)

        if progress:

            progress(f"FAISS IndexFlatIP built: {len(self.ids)} vectors x {self.dimension} in {self.build_ms} ms")

    # --------------------------------------------------------
    # Chroma-shaped API
    # --------------------------------------------------------

    def count(self):

        return len(self.ids)

    def _row(self, index, include, out):

        out["ids"].append(self.ids[index])

        if "documents" in include:

            out["documents"].append(self.documents[index])

        if "metadatas" in include:

            out["metadatas"].append(self.metadatas[index])

        if "embeddings" in include:

            out["embeddings"].append(self.vectors[index].tolist())

    def get(self, ids=None, where=None, include=None, limit=None, offset=0):
        """Rows by id and/or filter, in stored order (like Chroma's get)."""

        include = tuple(DEFAULT_INCLUDE if include is None else include)

        out = {"ids": []}

        for key in ("documents", "metadatas", "embeddings"):

            if key in include:

                out[key] = []

        if ids is not None:

            positions = sorted(self.position[i] for i in set(ids) if i in self.position)

        else:

            positions = range(len(self.ids))

        taken = 0

        for index in positions:

            if not matches_where(self.metadatas[index], where):

                continue

            if offset:

                offset -= 1

                continue

            self._row(index, include, out)

            taken += 1

            if limit is not None and taken >= limit:

                break

        return out

    def _search(self, vector, k):

        import numpy as np

        query = np.asarray([vector], dtype="float32")

        k = max(1, min(int(k), len(self.ids)))

        scores, positions = self.index.search(query, k)

        return [(int(p), float(s)) for p, s in zip(positions[0], scores[0], strict=True) if p >= 0]

    def _filtered_search(self, vector, n_results, where, where_document=None):

        if not where and not where_document:

            return self._search(vector, n_results)

        def allowed(position):

            return (matches_where(self.metadatas[position], where)
                    and matches_document(self.documents[position], where_document))

        hits = [
            (position, score)
            for position, score in self._search(vector, n_results * FILTER_OVERFETCH)
            if allowed(position)
        ]

        if len(hits) >= n_results or len(self.ids) <= n_results * FILTER_OVERFETCH:

            return hits[:n_results]

        # Brute force on every vector: exact and still fast for a few
        # thousand rows (one matrix-vector product).
        import numpy as np

        scores = self.vectors @ np.asarray(vector, dtype="float32")

        candidates = [index for index in range(len(self.ids)) if allowed(index)]

        candidates.sort(key=lambda index: -scores[index])

        return [(index, float(scores[index])) for index in candidates[:n_results]]

    def query(self, query_embeddings, n_results=10, where=None, include=None, where_document=None, **_ignored):
        """
        Nearest neighbours in Chroma's result shape:
        {"ids": [[...]], "documents": [[...]], "metadatas": [[...]], "distances": [[...]]}
        with distances = 1 - inner product (cosine distance).
        """

        include = tuple(DEFAULT_INCLUDE if include is None else include)

        result = {"ids": [], "documents": [], "metadatas": [], "distances": []}

        if "embeddings" in include:

            result["embeddings"] = []

        for vector in query_embeddings:

            hits = self._filtered_search(vector, n_results, where, where_document) if len(self.ids) else []

            ids, documents, metadatas, distances, embeddings = [], [], [], [], []

            for position, score in hits:

                ids.append(self.ids[position])

                documents.append(self.documents[position])

                metadatas.append(self.metadatas[position])

                distances.append(1.0 - score)

                if "embeddings" in include:

                    embeddings.append(self.vectors[position].tolist())

            result["ids"].append(ids)

            result["documents"].append(documents)

            result["metadatas"].append(metadatas)

            result["distances"].append(distances)

            if "embeddings" in include:

                result["embeddings"].append(embeddings)

        return result
