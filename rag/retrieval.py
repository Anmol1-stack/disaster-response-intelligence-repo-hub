"""
Shared retrieval logic used by the web API (rag_api.py), the CLI
(search.py) and the evaluation (evaluate.py), so all three measure
and serve exactly the same pipeline.

The scoring helpers at the top are pure functions with no heavy
dependencies, so they can be unit-tested without ChromaDB or torch.
"""

import math
import os
import re
import threading
import time

import config
import intent as intent_routing


STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were",
    "how", "what", "where", "when", "why", "which",
    "who", "does", "do", "did", "can", "could",
    "would", "should", "this", "that", "these",
    "those", "to", "of", "in", "on", "for", "from",
    "with", "and", "or", "as", "by", "me", "show",
    "it", "be", "its", "there", "explain",
}

# Weights of the hybrid score. Semantic similarity (0..1) is the
# base; lexical evidence adds a bonus on top of it. Measured on the
# 33-question benchmark (evaluate.py): with these weights hybrid MRR@10
# is 0.614 vs 0.587 semantic-only (2026-10-07, reports/eval/2026-10-07-
# 1712-semantic-hybrid.json; the same on 2026-10-21 with repo=ushahidi,
# 2026-10-21-2140-semantic-hybrid.json). Five variants were tried on
# 2026-10-07 (deduplicated file/class bonus, down-weighted one-word
# identifiers, exact_identifier 0.08 / 0.15): none improved without
# pushing another question down (best +0.007 MRR, but "V5 API routes"
# fell from rank 3 to 10), so the weights stayed; table in
# reports/session-2026-10-07/README.md. Re-run evaluate.py after a change.
WEIGHTS = {
    "exact_identifier": 0.10,
    "identifier": 0.03,
    "code": 0.01,
    "structural": 0.01,
    "implementation": 0.02,
    # A question identifier (RERANK_TOP_K, verifyEntityLoaded) that occurs
    # verbatim in the chunk text, per distinct identifier - the same weight
    # as an exact metadata match, because a settings block or a caller
    # that names the identifier is as direct an answer as the definition.
    # Added 2026-10-23 for module-level code of this project; measured on
    # the 33-question Ushahidi benchmark in the same commit.
    "verbatim_identifier": 0.10,
}

# Vector-search candidates per question. Measured 2026-10-21 (tools/
# rag_ablation.py): see reports/rag-ablation-*.md for 10 / 30 / 50.
CANDIDATES = int(os.environ.get("CANDIDATES", "30"))

# Bound at import for backwards compatibility; Retriever.search reads
# config.RERANK_TOP_K at call time so ablations can change it.
RERANK_TOP_K = config.RERANK_TOP_K

# Source-file extensions the question analysis understands. The scorer
# strips them from filenames and detect_filename() recognises them.
CODE_EXTENSIONS = ("php", "py", "md", "js")

# Chunk types that are an implementation (a body that does the work) and
# earn WEIGHTS["implementation"] unless declared abstract. Declarations of
# a whole file or of the code between definitions ("file", "module",
# "class" bodies: imports, settings, attributes) and docs get no bonus:
# the bonus exists to rank a concrete method above its interface
# declaration (2026-10-07), not to rank code above configuration.
IMPLEMENTATION_TYPES = ("method", "function")

# --repo / "repo" value that means "every repository" (no filter); the
# API (rag_api.effective_repo), evaluate.py, search.py and
# tools/sourcegraph_eval.py share this rule so they measure one pipeline.
ALL_REPOS = "all"


# ============================================================
# 1. Question Analysis
# ============================================================

def normalize_identifier(identifier):
    """
    Split a programming identifier into lowercase words:
    "FetchDataSourceQuery" -> ["fetch", "data", "source", "query"]
    """

    identifier = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", identifier or "")

    identifier = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", identifier)

    identifier = re.sub(r"[_\-\\/.:]", " ", identifier)

    return identifier.lower().split()


def extract_question_words(question):

    words = set()

    for word in re.findall(r"[a-zA-Z0-9_]+", question):

        if word.lower() in STOPWORDS:

            continue

        words.add(word.lower())

        words.update(
            token
            for token in normalize_identifier(word)
            if token not in STOPWORDS
        )

    return words


_IDENTIFIER_TOKEN = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def question_identifiers(question, limit=4):
    """
    Identifiers named verbatim in the question, in order, without
    duplicates, at most `limit`: snake_case / UPPER_CASE (an inner
    underscore), CamelCase / camelCase (a capital after the first letter),
    all-caps names of 4+ letters, and names written as code (`name()`,
    `Class::name`, `->name`, `$name`). Plain English words never qualify,
    so "where is the map pin logic" yields nothing.
    """

    question = question or ""

    found = []

    for match in _IDENTIFIER_TOKEN.finditer(question):

        token = match.group(0)

        if len(token) < 4 or token in found or token.lower() in STOPWORDS:

            continue

        before = question[max(0, match.start() - 2):match.start()]

        after = question[match.end():match.end() + 1]

        inner = token.strip("_")

        shaped = (
            "_" in inner
            or any(c.isupper() for c in token[1:]) and any(c.islower() for c in token)
            or (token.isupper() and len(token) >= 4)
        )

        written_as_code = after == "(" or before.endswith(("::", "->", "$"))

        if shaped or written_as_code:

            found.append(token)

        if len(found) == limit:

            break

    return found


def detect_filename(question):
    """A source/doc file name mentioned in the question ("UpdateUsecase.php", "retrieval.py")."""

    pattern = r"\b[\w.-]+\.(?:" + "|".join(CODE_EXTENSIONS) + r")\b"

    match = re.search(pattern, question, re.IGNORECASE)

    return match.group(0) if match else None


def resolve_repo(name):
    """
    Repository filter for a search: None or "" -> config.DEFAULT_REPO
    (what the API searches when a request names none), "all" -> None
    (every repository), anything else unchanged.
    """

    if name is None or not str(name).strip():

        return config.DEFAULT_REPO

    name = str(name).strip()

    return None if name.lower() == ALL_REPOS else name


def strip_extension(filename):
    """"Retriever.php" -> "Retriever", "retrieval.py" -> "retrieval"; other names unchanged."""

    name = filename or ""

    for extension in CODE_EXTENSIONS:

        if name.lower().endswith("." + extension):

            return name[: -(len(extension) + 1)]

    return name


# ============================================================
# 2. Hybrid Scoring
# ============================================================

def normalize_code(text):

    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")

    return text.replace("_", " ").lower()


def score_candidate(question_words, document, metadata, distance, asked_identifiers=()):

    identifiers = [
        strip_extension(metadata.get("filename", "")),
        metadata.get("class", ""),
        metadata.get("method", ""),
    ]

    identifier_words = set()

    for identifier in identifiers + [metadata.get("namespace", "")]:

        identifier_words.update(normalize_identifier(identifier))

    identifier_matches = question_words & identifier_words

    # An identifier counts as an exact match when every one of its
    # words appears in the question ("UpdateUsecase" <- "update usecase")
    exact_identifier_score = sum(
        1
        for identifier in identifiers
        if normalize_identifier(identifier)
        and all(
            token in question_words
            for token in normalize_identifier(identifier)
        )
    )

    normalized_code = normalize_code(document)

    code_matches = sorted({
        word
        for word in question_words
        if len(word) >= 3 and word in normalized_code
    })

    normalized_structural = normalize_code(" ".join([
        metadata.get("calls", ""),
        metadata.get("parameter_types", ""),
        metadata.get("assignments", ""),
    ]))

    structural_matches = sorted({
        word
        for word in question_words
        if len(word) >= 3 and word in normalized_structural
    })

    implementation_score = (
        1
        if metadata.get("type") in IMPLEMENTATION_TYPES
        and metadata.get("abstract") is False
        else 0
    )

    # Cosine distance -> similarity
    similarity = 1.0 - distance

    verbatim_identifiers = [name for name in asked_identifiers if name and name in (document or "")]

    # An identifier the chunk assigns ("RERANK_TOP_K = ...") is defined
    # there: as direct an answer as a class or method of that name, so it
    # earns the exact-identifier weight too (2026-10-23)
    assigned = {part.split("=", 1)[0].strip() for part in str(metadata.get("assignments") or "").split(" | ")}

    defined_identifiers = [name for name in asked_identifiers if name in assigned]

    score = (
        similarity
        + WEIGHTS["exact_identifier"] * exact_identifier_score
        + WEIGHTS["identifier"] * len(identifier_matches)
        + WEIGHTS["code"] * len(code_matches)
        + WEIGHTS["structural"] * len(structural_matches)
        + WEIGHTS["implementation"] * implementation_score
        + WEIGHTS["verbatim_identifier"] * len(verbatim_identifiers)
        + WEIGHTS["exact_identifier"] * len(defined_identifiers)
    )

    return {
        "score": score,
        "similarity": similarity,
        "distance": distance,
        "exact_identifier_score": exact_identifier_score,
        "identifier_matches": sorted(identifier_matches),
        "code_matches": code_matches,
        "structural_matches": structural_matches,
        "implementation_score": implementation_score,
        "verbatim_identifiers": verbatim_identifiers,
        "defined_identifiers": defined_identifiers,
    }


def build_result(document, metadata, distance, semantic_rank, question_words, identifiers=()):

    result = {
        "semantic_rank": semantic_rank,
        # Rows without the key predate it (2026-10-21) and are Ushahidi
        # chunks; Retriever.connect() tags them, this covers the moment before
        "repo": metadata.get("repo", "") or config.LEGACY_REPO,
        "source": metadata.get("source", ""),
        "filename": metadata.get("filename", ""),
        "namespace": metadata.get("namespace", ""),
        "class": metadata.get("class", ""),
        "class_kind": metadata.get("class_kind", ""),
        "method": metadata.get("method", ""),
        "type": metadata.get("type", ""),
        "start_line": metadata.get("start_line"),
        "end_line": metadata.get("end_line"),
        "content": document,
        # One-line description written at index time (tools/kaggle/summaries_finetune.py), "" when none
        "summary": metadata.get("summary", "") or "",
    }

    result.update(score_candidate(question_words, document, metadata, distance, identifiers))

    return result


def hybrid_rank(results):

    return sorted(results, key=lambda r: (-r["score"], r["distance"]))


def apply_llm_order(results, order):
    """
    Reorder results by a list of 1-based positions returned by the
    LLM reranker. Positions the LLM forgot keep their hybrid order
    at the end, so a sloppy LLM answer can never drop results.
    """

    seen = []

    for position in order:

        if 1 <= position <= len(results) and position not in seen:

            seen.append(position)

    remaining = [
        position
        for position in range(1, len(results) + 1)
        if position not in seen
    ]

    return [results[position - 1] for position in seen + remaining]


def build_where(filename=None, repo=None, include_docs=True):
    """
    Chroma where-clause for the optional filters, or None when there is
    none. Several conditions are combined with {"$and": [...]} (Chroma
    rejects two top-level keys). repo=None means every repository;
    include_docs=False drops markdown chunks via {"type": {"$ne": "doc"}}.
    """

    clauses = []

    if filename:

        clauses.append({"filename": filename})

    if repo:

        clauses.append({"repo": repo})

    if not include_docs:

        clauses.append({"type": {"$ne": "doc"}})

    if not clauses:

        return None

    return clauses[0] if len(clauses) == 1 else {"$and": clauses}


EMPTY_SCORES = {
    "score": 0.0,
    "similarity": 0.0,
    "distance": 0.0,
    "exact_identifier_score": 0,
    "identifier_matches": [],
    "code_matches": [],
    "structural_matches": [],
    "implementation_score": 0,
}


def result_from_row(chunk_id, document, metadata):
    """A result dict for a chunk fetched by id (no question, so every score is 0/empty)."""

    result = build_result(document, metadata, 0.0, 0, set())

    result.update({key: (list(value) if isinstance(value, list) else value) for key, value in EMPTY_SCORES.items()})

    result["id"] = chunk_id

    return result



# ============================================================
# 2b. Lexical index (BM25): candidates the vector search misses
# ============================================================
#
# Vector search alone misses some questions entirely: "Where is the
# permission to create a post checked?" never surfaces PostPolicy or
# PostAuthorizer among the 30 nearest chunks. A small in-memory BM25
# index over the same chunk texts adds the best keyword matches as
# extra candidates. Each extra gets its real cosine distance to the
# question and goes through the same hybrid scoring, so nothing is
# ever ranked by keywords alone.

# Measured 2026-10-07 on the 33-question benchmark with these values:
# 15 BM25 candidates per question moved hybrid MRR@10 from 0.614 to 0.605
# (q24 9 -> missing, q27 3 -> 4, q29 3 -> 4; reports/eval/recall-after-
# lexical-run.log, reports/status-2026-10-07.md), so the live path keeps
# the index off (config.LEXICAL_CANDIDATES = 0). k1 = 1.2 and b = 0.75
# are the standard Okapi BM25 defaults, not tuned here.
LEXICAL_CANDIDATES = 15   # default k for LexicalIndex.search; the live path uses config.LEXICAL_CANDIDATES

BM25_K1 = 1.2

BM25_B = 0.75


def stem(word):
    """
    Crude but consistent stemmer, applied to documents and questions
    alike: permissions/permission -> permission, created/creates/
    creating/create -> creat, checked/checks -> check.
    """

    for suffix in ("ing", "ed", "es", "s"):

        if word.endswith(suffix) and len(word) - len(suffix) >= 3:

            word = word[: -len(suffix)]

            break

    if word.endswith("e") and len(word) > 4:

        word = word[:-1]

    return word


def tokenize(text):
    """
    Lowercased, stemmed word tokens of code or prose. Identifiers are
    split into their words first (PostAuthorizer -> post, authorizer),
    stopwords and very short tokens are dropped.
    """

    text = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", text or "")

    text = re.sub(r"([A-Z]+)([A-Z][a-z])", r"\1 \2", text)

    return [
        stem(word)
        for word in re.findall(r"[a-z][a-z0-9]*", text.lower())
        if len(word) >= 3 and word not in STOPWORDS
    ]


def cosine_distance(a, b):

    dot = sum(x * y for x, y in zip(a, b, strict=True))

    norm_a = math.sqrt(sum(x * x for x in a))

    norm_b = math.sqrt(sum(y * y for y in b))

    return 1.0 - dot / (norm_a * norm_b) if norm_a and norm_b else 1.0


class LexicalIndex:
    """BM25 over chunk texts, built once in memory from the collection."""

    def __init__(self, ids, documents):

        self.ids = list(ids)

        self.lengths = []

        self.postings = {}

        for index, text in enumerate(documents):

            counts = {}

            for token in tokenize(text):

                counts[token] = counts.get(token, 0) + 1

            self.lengths.append(sum(counts.values()))

            for term, frequency in counts.items():

                self.postings.setdefault(term, []).append((index, frequency))

        self.avg_length = (sum(self.lengths) / len(self.lengths)) if self.lengths else 1.0

    def search(self, text, k=LEXICAL_CANDIDATES):
        """Top-k (chunk id, BM25 score) pairs for a question."""

        scores = {}

        total = len(self.ids)

        for term in set(tokenize(text)):

            posting = self.postings.get(term)

            if not posting:

                continue

            idf = math.log(1 + (total - len(posting) + 0.5) / (len(posting) + 0.5))

            for index, frequency in posting:

                norm = BM25_K1 * (1 - BM25_B + BM25_B * self.lengths[index] / self.avg_length)

                scores[index] = scores.get(index, 0.0) + idf * frequency * (BM25_K1 + 1) / (frequency + norm)

        best = sorted(scores.items(), key=lambda item: (-item[1], item[0]))[:k]

        return [(self.ids[index], score) for index, score in best]


# ============================================================
# 3. Retriever (ChromaDB + embedding model)
# ============================================================

class DatabaseNotReadyError(RuntimeError):
    pass


def repo_stats(metadatas):
    """
    Per-repository counts from one metadata pass. Legacy rows without
    a "repo" key count towards config.LEGACY_REPO (they are Ushahidi
    chunks built before the key existed - not DEFAULT_REPO, which an
    environment variable can point elsewhere). url / languages come from
    config.REPOS; the commit is what the chunks actually carry. The
    checkout path is left out on purpose: /api/stats is public and a
    server filesystem path is nothing a visitor needs (2026-10-22).
    """

    repos = {}

    for item in metadatas:

        name = (item or {}).get("repo") or config.LEGACY_REPO

        entry = repos.setdefault(name, {"chunks": 0, "commit": ""})

        entry["chunks"] += 1

        if not entry["commit"] and (item or {}).get("commit"):

            entry["commit"] = item["commit"]

    for name, entry in repos.items():

        configured = config.REPOS.get(name, {})

        entry["url"] = configured.get("url", "")

        entry["languages"] = list(configured.get("languages", []))

        # what the web UI's repository picker shows (label) and leaves out (hidden: this project's own code)
        entry["label"] = str(configured.get("label") or name)

        entry["hidden"] = bool(configured.get("hidden", False))

        if not entry["commit"]:

            entry["commit"] = str(configured.get("commit", ""))

    return repos


class Retriever:

    def __init__(self):

        import chromadb
        from sentence_transformers import SentenceTransformer

        self.client = chromadb.PersistentClient(path=str(config.CHROMA_PATH))

        self.store = None

        self.vector_store = "chroma"

        self._faiss = None

        self.connect()

        # The model that built this collection (its metadata), so query and
        # stored vectors always come from the same model
        self.embedding_model = (self.collection.metadata or {}).get("embedding_model") or config.EMBEDDING_MODEL

        self.model = SentenceTransformer(config.embedding_model_path(self.embedding_model))

        self.use_store(config.VECTOR_STORE)

    def use_store(self, name):
        """
        Select the vector store that answers nearest-neighbour queries:
        "chroma" (the collection's HNSW index) or "faiss" (vectorstore.
        FaissStore built once from the stored embeddings and cached).
        Metadata lookups (get_chunk, stats) always go to the collection.
        """

        name = (name or "chroma").lower()

        if name == "chroma":

            self.store = None

        elif name == "faiss":

            if self._faiss is None:

                from vectorstore import FaissStore

                self._faiss = FaissStore(self.collection, progress=print)

            self.store = self._faiss

        else:

            raise ValueError(f"Unknown vector store {name!r} (use 'chroma' or 'faiss')")

        self.vector_store = name

        self._stats = None

        return self

    def connect(self):
        """
        Open the collection (again after a rebuild): DatabaseNotReadyError
        when it is missing or empty, legacy rows tagged, cached stats and
        a FAISS index of the previous handle dropped / rebuilt.
        """

        try:

            self.collection = self.client.get_collection(name=config.COLLECTION_NAME)

        except Exception as error:

            raise DatabaseNotReadyError(
                f"Vector database '{config.COLLECTION_NAME}' not found at "
                f"{config.CHROMA_PATH}. Build it with: python ingestion.py"
            ) from error

        if self.collection.count() == 0:

            raise DatabaseNotReadyError(
                "Vector database is empty. Build it with: python ingestion.py"
            )

        self.tag_legacy_rows()

        # A FAISS index built from the old collection is stale after a reconnect
        self._faiss = None

        self._stats = None

        if getattr(self, "vector_store", "chroma") == "faiss":

            self.use_store("faiss")

        # Optional keyword index (config.LEXICAL_CANDIDATES > 0); the
        # retriever works without it
        self.lexical = None

        if config.LEXICAL_CANDIDATES > 0:

            try:

                rows = self.collection.get(include=["documents"])

                self.lexical = LexicalIndex(rows["ids"], rows["documents"])

            except Exception as error:

                print(f"Lexical index unavailable ({error}); using vector search only.")

    def tag_legacy_rows(self):
        """
        Give chunks without a "repo" key (a collection built before
        2026-10-21) the key they would have today, config.LEGACY_REPO
        (done here since 2026-10-22). Chroma's where-filter never matches
        a missing key, so on such a database every default search
        (repo=config.DEFAULT_REPO) found nothing. Metadata only
        (tools/tag_repo.py: collection.update in batches, seconds for ~6K
        rows) and a no-op on a tagged collection, so it runs on every
        (re)connect. A failure (read-only volume, ...) is logged instead
        of raised: the retriever still answers unfiltered searches and
        build_result reports such rows as LEGACY_REPO. Returns the
        number of rows tagged.
        """

        from tools.tag_repo import tag_legacy_rows

        started = time.perf_counter()

        try:

            result = tag_legacy_rows(self.collection, progress=lambda *_: None)

        except Exception as error:

            print(f"Could not tag legacy chunks with repo={config.LEGACY_REPO!r} ({error}); repository filters will miss them.")

            return 0

        if result["updated"]:

            print(
                f"Tagged {result['updated']} legacy chunk(s) without a 'repo' key as repo={config.LEGACY_REPO!r} "
                f"(metadata only, {round((time.perf_counter() - started) * 1000)} ms)."
            )

        return result["updated"]

    def query(self, **kwargs):
        """
        Query the collection. ingestion.py rebuilds the collection, which
        invalidates the handle a running server holds - reconnect once
        instead of failing every request until a restart.
        """

        store = getattr(self, "store", None)

        if store is not None:

            return store.query(**kwargs)

        try:

            return self.collection.query(**kwargs)

        except Exception as error:

            if "does not exist" not in str(error):

                raise

            self.connect()

            store = getattr(self, "store", None)

            return (store or self.collection).query(**kwargs)

    def stats(self):
        """Counts of what is indexed, computed once and cached."""

        if getattr(self, "_stats", None) is None:

            metadata = self.collection.get(include=["metadatas"])["metadatas"]

            by_type = {}

            for item in metadata:

                by_type[item.get("type", "?")] = by_type.get(item.get("type", "?"), 0) + 1

            self._stats = {
                "chunks": len(metadata),
                "by_type": by_type,
                "files": len({item.get("source") for item in metadata}),
                "embedding_model": getattr(self, "embedding_model", config.EMBEDDING_MODEL),
                "ushahidi_commit": (self.collection.metadata or {}).get("ushahidi_commit", config.USHAHIDI_COMMIT),
                "repos": repo_stats(metadata),
                "vector_store": getattr(self, "vector_store", "chroma"),
                "weights": dict(WEIGHTS),
                "default_repo": config.DEFAULT_REPO,
            }

        return self._stats

    def get_chunk(self, chunk_id):
        """One chunk by id as a result dict (scores 0/empty), or None when unknown."""

        if chunk_id is None:

            return None

        rows = self.collection.get(ids=[str(chunk_id)], include=["documents", "metadatas"])

        if not rows["ids"]:

            return None

        return result_from_row(rows["ids"][0], rows["documents"][0], rows["metadatas"][0])

    def chunk_metadata(self, repo=None, types=("method",)):
        """
        Metadata of every chunk of `repo` (None = all) whose type is in
        `types`, without documents or embeddings: the class / method /
        line-range map that the API catalog and impact analysis navigate.
        """

        clauses = [{"type": {"$in": list(types)}}]

        if repo:

            clauses.append({"repo": repo})

        where = clauses[0] if len(clauses) == 1 else {"$and": clauses}

        return list(self.collection.get(where=where, include=["metadatas"])["metadatas"] or [])

    def find_chunk(self, repo, file, start_line):
        """
        The chunk of `file` (repo-relative source path, or a bare file
        name) that covers `start_line`: the narrowest covering chunk, or
        the one starting closest to the line when none covers it.
        Returns a result dict or None. repo=None searches every repo.
        """

        if not file:

            return None

        def where_for(key):

            clause = {key: file}

            return {"$and": [clause, {"repo": repo}]} if repo else clause

        rows = self.collection.get(where=where_for("source"), include=["documents", "metadatas"])

        if not rows["ids"]:

            rows = self.collection.get(where=where_for("filename"), include=["documents", "metadatas"])

        if not rows["ids"]:

            return None

        line = int(start_line or 1)

        def key(row):

            _, _, metadata = row

            first, last = int(metadata.get("start_line") or 0), int(metadata.get("end_line") or 0)

            covers = first <= line <= last

            return (0 if covers else 1, (last - first) if covers else abs(first - line), first)

        chunk_id, document, metadata = min(zip(rows["ids"], rows["documents"], rows["metadatas"], strict=True), key=key)

        return result_from_row(chunk_id, document, metadata)

    def embed_question(self, question, use_query_instruction=None):
        """
        Query vector. BGE was trained with an instruction prefix on the
        query side only; use_query_instruction=False drops it (ablation).
        """

        if use_query_instruction is None:

            use_query_instruction = True

        text = (config.QUERY_INSTRUCTION + question) if use_query_instruction else question

        return self.model.encode(text, normalize_embeddings=True).tolist()

    def semantic_search(self, question, n_results=None, embedding=None, repo=None, include_docs=True):
        """
        Pure vector search, ordered by cosine distance.
        A filename mentioned in the question restricts the search
        to that file (falling back to the whole repo if no match).
        repo limits the search to one repository (None = all);
        include_docs=False leaves markdown chunks out.
        """

        if n_results is None:

            n_results = CANDIDATES

        question_words = extract_question_words(question)

        identifiers = question_identifiers(question)

        if embedding is None:

            embedding = self.embed_question(question)

        filename = detect_filename(question)

        raw = None

        if filename:

            raw = self.query(
                query_embeddings=[embedding],
                n_results=n_results,
                where=build_where(filename=filename, repo=repo, include_docs=include_docs),
            )

            if not raw["documents"][0]:

                raw = None

        if raw is None:

            where = build_where(repo=repo, include_docs=include_docs)

            kwargs = {"query_embeddings": [embedding], "n_results": n_results}

            if where is not None:

                kwargs["where"] = where

            raw = self.query(**kwargs)

        results = []

        for rank, (chunk_id, document, metadata, distance) in enumerate(
            zip(raw["ids"][0], raw["documents"][0], raw["metadatas"][0], raw["distances"][0], strict=True),
            1,
        ):

            result = build_result(document, metadata, distance, rank, question_words, identifiers)

            result["id"] = chunk_id

            results.append(result)

        return results

    def identifier_candidates(self, question, embedding, exclude_ids, repo=None, include_docs=True, k=None, offset=None):
        """
        Chunks whose text contains an identifier of the question verbatim
        and that the vector search did not return: at most `k` nearest
        per identifier (where_document $contains, same repo/doc filters),
        with their real cosine distance so the hybrid scoring treats them
        like every other candidate. Their semantic_rank continues after
        `offset`. Why: a module-level constant such as RERANK_TOP_K lives
        in a settings block whose embedding is far from a short question
        about it, so it never reached the 30 vector candidates.
        """

        if k is None:

            k = config.IDENTIFIER_CANDIDATES

        identifiers = question_identifiers(question) if k > 0 else []

        if not identifiers:

            return []

        if offset is None:

            offset = CANDIDATES

        where = build_where(repo=repo, include_docs=include_docs)

        question_words = extract_question_words(question)

        seen = set(exclude_ids)

        results = []

        for identifier in identifiers:

            kwargs = {"query_embeddings": [embedding], "n_results": k, "where_document": {"$contains": identifier}}

            if where is not None:

                kwargs["where"] = where

            raw = self.query(**kwargs)

            for chunk_id, document, metadata, distance in zip(
                raw["ids"][0], raw["documents"][0], raw["metadatas"][0], raw["distances"][0], strict=True,
            ):

                if chunk_id in seen:

                    continue

                seen.add(chunk_id)

                result = build_result(document, metadata, distance, offset + len(results) + 1, question_words, identifiers)

                result["id"] = chunk_id

                result["identifier_hit"] = identifier

                results.append(result)

        return results

    def lexical_candidates(self, question, embedding, exclude_ids, k=LEXICAL_CANDIDATES, candidates=None):
        """
        Best BM25 keyword matches that the vector search did not return,
        as full results with their real cosine distance to the question.
        Their semantic_rank continues after the vector candidates.
        """

        if candidates is None:

            candidates = CANDIDATES

        index = getattr(self, "lexical", None)

        if index is None:

            return []

        hits = [chunk_id for chunk_id, _ in index.search(question, k + len(exclude_ids)) if chunk_id not in exclude_ids][:k]

        if not hits:

            return []

        rows = self.collection.get(ids=hits, include=["documents", "metadatas", "embeddings"])

        question_words = extract_question_words(question)

        identifiers = question_identifiers(question)

        results = []

        for position, (chunk_id, document, metadata, vector) in enumerate(
            zip(rows["ids"], rows["documents"], rows["metadatas"], rows["embeddings"], strict=True),
            1,
        ):

            distance = cosine_distance(embedding, [float(x) for x in vector])

            result = build_result(document, metadata, distance, candidates + position, question_words, identifiers)

            result["id"] = chunk_id

            result["lexical"] = True

            results.append(result)

        return results

    def search(self, question, use_llm=True, repo=None, model=None, candidates=None, rerank_top_k=None,
               use_query_instruction=None, include_docs=True, context=None, intent=None, skip_rerank_below=None):
        """
        Full pipeline. Returns all three orderings so the evaluation
        can compare them:
          semantic - vector search only
          hybrid   - vector + lexical/structural scoring
          final    - hybrid top-k reordered by the LLM (if available)

        repo         - only chunks of this repository (None = all repos)
        model        - LLM model id forwarded to the reranker
        candidates   - vector candidates (default CANDIDATES)
        rerank_top_k - how many hybrid results the LLM sees (default config.RERANK_TOP_K)
        use_query_instruction - BGE query prefix on/off (default on)
        include_docs - False leaves markdown chunks out
        context      - conversation context of a follow-up question (e.g. the
                       previous turn): ONLY the question embedding uses
                       question + " " + context, so "and where is it called?"
                       lands near the earlier topic. Identifier/word
                       extraction, filename detection and the keyword index
                       keep the question as asked, so words of an earlier
                       turn never earn identifier bonuses or pin the search
                       to a file named in that turn. The LLM reranker sees
                       the question plus a labelled "(Follow-up to: ...)"
                       line, because it picks the chunks the answer uses.
        intent       - question type from intent.detect_intent ("permission",
                       "api", ...): chunks where that type is answered get
                       intent.INTENT_BONUS on their hybrid score (None = off)
        skip_rerank_below - no LLM rerank when the best hybrid score is
                       below this (the caller will not answer from such weak
                       evidence, so the reranker call would be wasted)
        """

        started = time.perf_counter()

        if candidates is None:

            candidates = CANDIDATES

        if rerank_top_k is None:

            rerank_top_k = config.RERANK_TOP_K

        context = str(context or "").strip()

        embed_text = f"{question} {context}" if context else question

        # The kwarg is only passed when set, so tests' one-argument fakes keep working
        if use_query_instruction is None:

            embedding = self.embed_question(embed_text)

        else:

            embedding = self.embed_question(embed_text, use_query_instruction=use_query_instruction)

        embed_ms = round((time.perf_counter() - started) * 1000)

        query_started = time.perf_counter()

        semantic = self.semantic_search(question, n_results=candidates, embedding=embedding, repo=repo, include_docs=include_docs)

        query_ms = round((time.perf_counter() - query_started) * 1000)

        # Optional keyword matches the vector search missed, scored the same way
        extras = []

        if config.LEXICAL_CANDIDATES > 0:

            extras = self.lexical_candidates(
                question, embedding, {r.get("id") for r in semantic}, k=config.LEXICAL_CANDIDATES, candidates=candidates,
            )

            if repo:

                extras = [r for r in extras if r.get("repo") == repo]

            if not include_docs:

                extras = [r for r in extras if r.get("type") != "doc"]

        # Chunks that name an identifier of the question verbatim but sit
        # outside the vector neighbourhood (see identifier_candidates)
        extras += self.identifier_candidates(
            question, embedding, {r.get("id") for r in semantic} | {r.get("id") for r in extras},
            repo=repo, include_docs=include_docs, offset=candidates + len(extras),
        )

        pool = semantic + extras

        # Question-type routing: a small bonus for chunks where questions of
        # this type are answered (intent.py), applied before the hybrid sort
        if intent:

            for r in pool:

                bonus = intent_routing.intent_bonus(intent, r)

                if bonus:

                    r["score"] += bonus

                    r["intent_bonus"] = bonus

        hybrid = hybrid_rank(pool)

        retrieval_ms = round((time.perf_counter() - started) * 1000)

        final = hybrid

        llm_used = False

        llm_model = None

        rerank_ms = 0

        weak = skip_rerank_below is not None and (not hybrid or float(hybrid[0].get("score") or 0) < skip_rerank_below)

        if use_llm and not weak:

            import llm

            top = hybrid[:rerank_top_k]

            rerank_started = time.perf_counter()

            # The reranker chooses the chunks the answer sees, so a follow-up
            # ("where is it validated?") shows it the previous turn as well -
            # as a labelled line, never mixed into the question itself, and
            # still kept out of the identifier and filename matching above
            rerank_question = f"{question}\n(Follow-up to: {context})" if context else question

            order = llm.rerank(rerank_question, top, model=model) if model is not None else llm.rerank(rerank_question, top)

            rerank_ms = round((time.perf_counter() - rerank_started) * 1000)

            if order is not None:

                final = apply_llm_order(top, order) + hybrid[rerank_top_k:]

                llm_used = True

                last_model = getattr(llm, "last_model", None)

                llm_model = last_model() if callable(last_model) else (model or config.GROQ_MODEL)

        return {
            "semantic": semantic,
            "hybrid": hybrid,
            "final": final,
            "llm_used": llm_used,
            "llm_model": llm_model,
            "intent": intent,
            "timings": {
                "retrieval_ms": retrieval_ms,
                "rerank_ms": rerank_ms,
                "embed_ms": embed_ms,
                "query_ms": query_ms,
            },
        }


_retriever = None

_retriever_lock = threading.Lock()


def get_retriever():
    """
    Load the database and model once and reuse them. The lock makes
    concurrent first requests (and the start-up warm-up) wait for one
    load instead of each building their own retriever.
    """

    global _retriever

    if _retriever is None:

        with _retriever_lock:

            if _retriever is None:

                _retriever = Retriever()

    return _retriever
