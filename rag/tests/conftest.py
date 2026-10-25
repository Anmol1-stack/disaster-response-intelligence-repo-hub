from pathlib import Path

import pytest


FIXTURES = Path(__file__).parent / "fixtures"

SAMPLE_REPO = FIXTURES / "sample_repo"

SAMPLE_PY_REPO = FIXTURES / "sample_py_repo"

from tests.fakes import FakeCollection, make_rows  # noqa: E402


@pytest.fixture
def sample_repo():
    return SAMPLE_REPO


@pytest.fixture
def read_fixture():

    def read(relative_path):
        return (SAMPLE_REPO / relative_path).read_text(encoding="utf-8")

    return read


@pytest.fixture
def sample_py_repo():
    """A tiny Python project (pkg/, docs/, README.md, an excluded tests/generated)."""
    return SAMPLE_PY_REPO


@pytest.fixture
def fake_collection_class():
    return FakeCollection


@pytest.fixture
def fake_collection():
    return FakeCollection(make_rows())


@pytest.fixture
def fake_retriever(fake_collection):
    """A Retriever over the fake collection with a fixed 3-d question embedding (no model, no Chroma)."""
    import retrieval

    retriever = retrieval.Retriever.__new__(retrieval.Retriever)
    retriever.collection = fake_collection
    retriever.lexical = None
    retriever.store = None
    retriever.vector_store = "chroma"
    retriever._faiss = None
    retriever._stats = None
    retriever.embeddings = []
    retriever.embed_question = lambda question, use_query_instruction=None: (
        retriever.embeddings.append((question, use_query_instruction)) or [1.0, 0.0, 0.0]
    )
    return retriever


@pytest.fixture(autouse=True)
def no_answer_cache_and_private_hub_data(monkeypatch, tmp_path):
    """
    Every test starts with an empty, switched-off answer cache (tests that
    reuse a question must not get an earlier test's answer) and writes
    Insights / feedback events to its own temporary folder, never into rag/.
    The cache tests switch it on themselves.
    """
    import config
    import insights
    import rag_api

    monkeypatch.setattr(config, "ANSWER_CACHE_TTL", 0)
    monkeypatch.setattr(config, "HUB_DATA_DIR", tmp_path / "hub-data")
    rag_api.clear_answer_cache()
    monkeypatch.setattr(insights, "_EVENTS", insights.deque(maxlen=insights.MAX_EVENTS))
    monkeypatch.setattr(insights, "_FEEDBACK", insights.deque(maxlen=insights.MAX_EVENTS))
    monkeypatch.setattr(insights, "_LOADED", False)
