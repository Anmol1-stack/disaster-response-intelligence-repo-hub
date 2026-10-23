"""
Test doubles shared by the retrieval/data-layer tests: an in-memory
Chroma-like collection and a small two-repository data set.
"""


class FakeCollection:
    """
    In-memory stand-in for a Chroma collection: rows keyed by id with
    (document, metadata, embedding). query() ranks by cosine distance and
    honours the where shapes retrieval.build_where produces.
    """

    def __init__(self, rows=None, metadata=None, name="fake"):
        self.rows = {}
        self.metadata = metadata or {"hnsw:space": "cosine"}
        self.name = name
        self.updates = []
        self.deleted = []
        for row in rows or []:
            self.rows[row["id"]] = (row["document"], dict(row["metadata"]), list(row.get("embedding") or [1.0, 0.0]))

    def count(self):
        return len(self.rows)

    def _matches(self, metadata, where):
        from vectorstore import matches_where
        return matches_where(metadata, where)

    def _include(self, ids, include):
        include = ["documents", "metadatas"] if include is None else list(include)
        out = {"ids": ids}
        if "documents" in include:
            out["documents"] = [self.rows[i][0] for i in ids]
        if "metadatas" in include:
            out["metadatas"] = [self.rows[i][1] for i in ids]
        if "embeddings" in include:
            out["embeddings"] = [self.rows[i][2] for i in ids]
        return out

    def get(self, ids=None, where=None, include=None, limit=None, offset=0):
        ids = [i for i in (ids if ids is not None else list(self.rows)) if i in self.rows]
        ids = [i for i in ids if self._matches(self.rows[i][1], where)]
        if limit is not None:
            ids = ids[offset:offset + limit]
        return self._include(ids, include)

    def query(self, query_embeddings, n_results=10, where=None, include=None, where_document=None):
        from vectorstore import matches_document

        import retrieval
        vector = query_embeddings[0]
        scored = sorted(
            ((retrieval.cosine_distance(vector, row[2]), chunk_id) for chunk_id, row in self.rows.items()
             if self._matches(row[1], where) and matches_document(row[0], where_document)),
            key=lambda pair: (pair[0], pair[1]),
        )[:n_results]
        ids = [chunk_id for _, chunk_id in scored]
        out = self._include(ids, include)
        return {key: [value] for key, value in out.items()} | {"distances": [[distance for distance, _ in scored]]}

    def add(self, ids, embeddings, documents, metadatas):
        for chunk_id, embedding, document, metadata in zip(ids, embeddings, documents, metadatas, strict=True):
            if chunk_id in self.rows:
                raise ValueError(f"duplicate id {chunk_id}")
            self.rows[chunk_id] = (document, dict(metadata), list(embedding))

    def update(self, ids, metadatas):
        self.updates.append(list(ids))
        for chunk_id, metadata in zip(ids, metadatas, strict=True):
            document, _, embedding = self.rows[chunk_id]
            self.rows[chunk_id] = (document, dict(metadata), embedding)

    def delete(self, ids=None, where=None):
        ids = list(ids) if ids is not None else [i for i, row in self.rows.items() if self._matches(row[1], where)]
        self.deleted.extend(ids)
        for chunk_id in ids:
            self.rows.pop(chunk_id, None)


class FakeChromaClient:
    """
    Stand-in for chromadb.PersistentClient as the Retriever uses it:
    get_collection(name) raises like Chroma ("... does not exist") for an
    unknown name. `collections` can be swapped to simulate a rebuild.
    """

    def __init__(self, collections=None):
        self.collections = dict(collections or {})
        self.calls = 0

    def get_collection(self, name):
        self.calls += 1
        if name not in self.collections:
            raise ValueError(f"Collection [{name}] does not exist")
        return self.collections[name]


def make_rows():
    """Six chunks over two repos: PHP code, a doc, Python code."""
    return [
        {"id": "0", "document": "class PostRepository { function get($id) {} }", "embedding": [1.0, 0.0, 0.0],
         "metadata": {"source": "src/PostRepository.php", "filename": "PostRepository.php", "class": "PostRepository", "method": "get",
                      "type": "method", "abstract": False, "start_line": 10, "end_line": 20, "namespace": "Ushahidi\\Core"}},
        {"id": "1", "document": "# Posts\nHow posts are stored", "embedding": [0.9, 0.1, 0.0],
         "metadata": {"repo": "ushahidi", "source": "docs/posts.md", "filename": "posts.md", "method": "Posts", "type": "doc",
                      "abstract": False, "start_line": 1, "end_line": 3, "class": "", "namespace": ""}},
        {"id": "2", "document": "class PostRepository { function store($post) {} }", "embedding": [0.8, 0.2, 0.0],
         "metadata": {"repo": "ushahidi", "commit": "78f81b4b", "source": "src/PostRepository.php", "filename": "PostRepository.php",
                      "class": "PostRepository", "method": "store", "type": "method", "abstract": False, "start_line": 22, "end_line": 40,
                      "namespace": "Ushahidi\\Core"}},
        {"id": "self:0", "document": "def search(question):\n    return []", "embedding": [0.2, 1.0, 0.0],
         "metadata": {"repo": "self", "commit": "abc1234", "source": "rag/retrieval.py", "filename": "retrieval.py", "class": "Retriever",
                      "method": "search", "type": "method", "abstract": False, "start_line": 5, "end_line": 30, "namespace": "rag.retrieval"}},
        {"id": "self:1", "document": "# README\nthe hub", "embedding": [0.1, 0.9, 0.0],
         "metadata": {"repo": "self", "commit": "abc1234", "source": "README.md", "filename": "README.md", "class": "", "method": "README",
                      "type": "doc", "abstract": False, "start_line": 1, "end_line": 2, "namespace": ""}},
        {"id": "self:2", "document": "def helper():\n    pass", "embedding": [0.0, 0.1, 1.0],
         "metadata": {"repo": "self", "commit": "abc1234", "source": "rag/retrieval.py", "filename": "retrieval.py", "class": "",
                      "method": "helper", "type": "function", "abstract": True, "start_line": 40, "end_line": 42, "namespace": "rag.retrieval"}},
    ]
