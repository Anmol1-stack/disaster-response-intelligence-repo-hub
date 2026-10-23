"""
FaissStore: a FAISS IndexFlatIP built from the vectors a (fake) Chroma
collection holds, answering query/get/count in Chroma's result shape.

The where-filter tests are pure Python and run everywhere. The FAISS
tests need faiss-cpu + numpy, which requirements-dev.txt leaves out:
they skip in the fast CI job and run in the Docker job (the image has
the full stack), so only they are gated - not the whole module.
"""

import math

import pytest

from tests.fakes import FakeCollection, make_rows
from vectorstore import matches_where


def unit(vector):
    norm = math.sqrt(sum(x * x for x in vector))
    return [x / norm for x in vector]


@pytest.fixture
def FaissStore():
    """vectorstore.FaissStore, or a skip when faiss is not installed."""
    pytest.importorskip("faiss")
    from vectorstore import FaissStore
    return FaissStore


@pytest.fixture
def store(FaissStore):
    rows = make_rows()
    for row in rows:
        row["embedding"] = unit(row["embedding"])
    return FaissStore(FakeCollection(rows, metadata={"hnsw:space": "cosine", "embedding_model": "bge"}))


# ---- where evaluation (no faiss needed) ------------------------------------

def test_matches_where_covers_the_shapes_retrieval_builds():
    meta = {"repo": "self", "type": "doc", "filename": "README.md", "start_line": 5}

    assert matches_where(meta, None) and matches_where(meta, {})
    assert matches_where(meta, {"repo": "self"})
    assert not matches_where(meta, {"repo": "ushahidi"})
    assert not matches_where({}, {"repo": "ushahidi"})                        # missing key never matches equality
    assert matches_where({}, {"repo": {"$ne": "ushahidi"}})                   # ...but passes $ne (like Chroma)
    assert not matches_where(meta, {"type": {"$ne": "doc"}})
    assert matches_where(meta, {"$and": [{"repo": "self"}, {"type": {"$ne": "method"}}, {"filename": "README.md"}]})
    assert not matches_where(meta, {"$and": [{"repo": "self"}, {"type": {"$ne": "doc"}}]})
    assert matches_where(meta, {"$or": [{"repo": "x"}, {"repo": "self"}]})
    assert matches_where(meta, {"start_line": {"$gte": 5, "$lt": 6}})
    assert not matches_where(meta, {"start_line": {"$gt": 5}})
    assert matches_where(meta, {"repo": {"$in": ["self", "other"]}})
    assert not matches_where(meta, {"repo": {"$nin": ["self"]}})
    assert not matches_where({}, {"start_line": {"$gte": 1}})


def test_matches_where_never_matches_a_missing_key_on_equality():
    """The Chroma rule behind the legacy-row bug: rows without "repo" are invisible to a repo filter."""
    legacy = {"source": "src/A.php", "type": "method"}

    assert not matches_where(legacy, {"repo": "ushahidi"})
    assert not matches_where(legacy, {"repo": {"$eq": "ushahidi"}})
    assert not matches_where(legacy, {"$and": [{"repo": "ushahidi"}, {"type": {"$ne": "doc"}}]})
    assert matches_where(legacy, {"type": {"$ne": "doc"}})
    assert matches_where({**legacy, "repo": "ushahidi"}, {"repo": "ushahidi"})
    assert matches_where(None, None) and not matches_where(None, {"repo": "x"})


# ---- index construction ----------------------------------------------------

def test_store_is_built_from_the_collection_vectors(store):
    assert store.count() == 6
    assert store.dimension == 3
    assert store.index.ntotal == 6
    assert store.metadata["embedding_model"] == "bge"
    assert store.build_ms >= 0
    assert store.name == "faiss"


def test_empty_collection_builds_an_empty_store(FaissStore):
    empty = FaissStore(FakeCollection([]))
    assert empty.count() == 0
    assert empty.query([[1.0, 0.0]], n_results=3) == {"ids": [[]], "documents": [[]], "metadatas": [[]], "distances": [[]]}
    assert empty.get() == {"ids": [], "documents": [], "metadatas": []}


# ---- query -----------------------------------------------------------------

def test_query_returns_chroma_shape_with_cosine_distances(store):
    result = store.query(query_embeddings=[[1.0, 0.0, 0.0]], n_results=3)

    assert set(result) == {"ids", "documents", "metadatas", "distances"}
    assert result["ids"] == [["0", "1", "2"]]
    assert result["distances"][0][0] == pytest.approx(0.0, abs=1e-6)
    assert result["distances"][0][1] == pytest.approx(1 - 0.9 / math.sqrt(0.82), abs=1e-5)       # 1 - cosine similarity
    assert result["distances"][0] == sorted(result["distances"][0])
    assert result["metadatas"][0][0]["source"] == "src/PostRepository.php"
    assert result["documents"][0][2].startswith("class PostRepository { function store")


def test_query_matches_the_chroma_fake_exactly(store):
    """Same vectors, same ordering, same distances as the brute-force cosine fake."""
    rows = make_rows()
    for row in rows:
        row["embedding"] = unit(row["embedding"])
    chroma = FakeCollection(rows)

    for vector in ([1.0, 0.0, 0.0], [0.3, 0.9, 0.1], [0.2, 0.3, 0.9]):      # tie-free against make_rows()
        a = store.query(query_embeddings=[unit(vector)], n_results=6)
        b = chroma.query(query_embeddings=[unit(vector)], n_results=6)
        assert a["ids"] == b["ids"]
        assert a["distances"][0] == pytest.approx(b["distances"][0], abs=1e-5)


def test_query_filters_by_repo_type_and_filename(store):
    vector = [[1.0, 0.0, 0.0]]

    assert store.query(query_embeddings=vector, n_results=10, where={"repo": "self"})["ids"] == [["self:0", "self:1", "self:2"]]
    assert store.query(query_embeddings=vector, n_results=10, where={"type": {"$ne": "doc"}})["ids"] == [["0", "2", "self:0", "self:2"]]
    combined = store.query(query_embeddings=vector, n_results=10, where={"$and": [{"repo": "self"}, {"type": {"$ne": "doc"}}]})
    assert combined["ids"] == [["self:0", "self:2"]]
    assert store.query(query_embeddings=vector, n_results=2, where={"filename": "retrieval.py"})["ids"] == [["self:0", "self:2"]]
    assert store.query(query_embeddings=vector, n_results=2, where={"repo": "nowhere"})["ids"] == [[]]


def test_filtered_query_falls_back_to_brute_force_when_overfetch_is_too_small(FaissStore, monkeypatch):
    """A narrow filter must still return n results even when the k*8 nearest neighbours miss them."""
    import vectorstore

    rows = []
    for i in range(40):
        angle = i * 0.03
        rows.append({"id": f"a{i}", "document": "a", "embedding": [math.cos(angle), math.sin(angle), 0.0], "metadata": {"repo": "a"}})
    # The two "b" rows are the farthest vectors from the query
    rows.append({"id": "b0", "document": "b", "embedding": [-1.0, 0.0, 0.0], "metadata": {"repo": "b"}})
    rows.append({"id": "b1", "document": "b", "embedding": [-0.9, 0.0, 0.1], "metadata": {"repo": "b"}})
    monkeypatch.setattr(vectorstore, "FILTER_OVERFETCH", 2)

    result = FaissStore(FakeCollection(rows)).query(query_embeddings=[[1.0, 0.0, 0.0]], n_results=2, where={"repo": "b"})

    assert result["ids"] == [["b1", "b0"]]
    assert result["distances"][0][0] < result["distances"][0][1]


def test_n_results_larger_than_the_store_is_clamped(store):
    assert len(store.query(query_embeddings=[[0.0, 1.0, 0.0]], n_results=50)["ids"][0]) == 6


# ---- get -------------------------------------------------------------------

def test_get_by_ids_where_and_include(store):
    rows = store.get(ids=["self:1", "missing", "0"])
    assert rows["ids"] == ["0", "self:1"]                                   # stored order, unknown ids skipped
    assert set(rows) == {"ids", "documents", "metadatas"}

    assert store.get(where={"repo": "ushahidi"}, include=[]) == {"ids": ["1", "2"]}
    embeddings = store.get(ids=["self:2"], include=["embeddings"])["embeddings"]
    assert embeddings[0] == pytest.approx(unit([0.0, 0.1, 1.0]), abs=1e-6)
    assert store.get(limit=2, include=[])["ids"] == ["0", "1"]
    assert store.get(limit=2, offset=1, include=[])["ids"] == ["1", "2"]



def test_matches_document_operators():
    from vectorstore import matches_document

    assert matches_document("RERANK_TOP_K = 25", {"$contains": "RERANK_TOP_K"})
    assert not matches_document("rerank_top_k = 25", {"$contains": "RERANK_TOP_K"})       # case-sensitive like Chroma
    assert matches_document("abc", {"$not_contains": "x"}) and not matches_document("abc", {"$not_contains": "b"})
    assert matches_document("ab", {"$and": [{"$contains": "a"}, {"$contains": "b"}]})
    assert matches_document("ab", {"$or": [{"$contains": "z"}, {"$contains": "b"}]})
    assert matches_document(None, None) and matches_document("", {})
    with pytest.raises(ValueError):
        matches_document("ab", {"$regex": "a"})
