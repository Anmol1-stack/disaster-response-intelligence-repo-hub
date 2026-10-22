"""
End-to-end test: build a real ChromaDB from the two fixture repositories
(PHP sample_repo as "ushahidi", Python sample_py_repo as "self") with the
real embedding model, then query it: per-repo counts, repo filter,
re-ingesting one repo without touching the other, FAISS parity.

Needs chromadb + sentence-transformers + the BGE model, so it is
skipped by default and runs inside the Docker image in CI:
    pytest -m integration
"""

import pytest

import config


pytestmark = pytest.mark.integration


QUESTIONS = [
    ("Where is the EntityExists contract defined?", "src/Ushahidi/Contracts/EntityExists.php"),
    ("Where is an incoming SMS from Twilio handled?", "src/Ushahidi/DataSource/Twilio/TwilioController.php"),
    ("Which API route updates a post?", "routes/api.php"),
    ("What exception is thrown when an entity cannot be found?",
     "src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php"),
]


@pytest.fixture(scope="module")
def retriever(tmp_path_factory, request):
    pytest.importorskip("chromadb")
    pytest.importorskip("sentence_transformers")

    import ingestion
    import retrieval

    fixtures = request.config.rootpath / "tests" / "fixtures"

    patch = pytest.MonkeyPatch()
    patch.setattr(config, "REPO_PATH", fixtures / "sample_repo")
    patch.setattr(config, "CHROMA_PATH", tmp_path_factory.mktemp("chroma"))
    patch.setattr(config, "VECTOR_STORE", "chroma")
    patch.setattr(config, "REPOS", {
        "ushahidi": {**config.REPOS["ushahidi"], "path": fixtures / "sample_repo", "include_dirs": {"src", "routes"}, "doc_dirs": {"src"}},
        "self": {**config.REPOS["self"], "path": fixtures / "sample_py_repo", "include_dirs": {"pkg"}, "doc_dirs": {"docs", "."},
                 "exclude_dirs": {"tests/generated"}},
    })
    for name in ("GROQ_API_KEY", "GROQ_API_KEYS", "OLLAMA_MODEL"):
        patch.delenv(name, raising=False)
    patch.setattr(retrieval, "_retriever", None)

    ingestion.main([])                        # default: every configured repo that exists

    yield retrieval.get_retriever()

    patch.undo()


def counts_by_repo(collection):
    metadata = collection.get(include=["metadatas"])["metadatas"]
    counts = {}
    for item in metadata:
        counts[item.get("repo")] = counts.get(item.get("repo"), 0) + 1
    return counts


def test_database_contains_both_repositories(retriever):
    metadata = retriever.collection.get(include=["metadatas"])["metadatas"]
    types = {m["type"] for m in metadata}

    assert {"method", "file", "doc", "function"} <= types
    assert retriever.collection.metadata["hnsw:space"] == "cosine"

    counts = counts_by_repo(retriever.collection)
    assert set(counts) == {"ushahidi", "self"}
    assert counts["ushahidi"] > 0 and counts["self"] > 0
    assert all(m["commit"] for m in metadata)                         # pinned SHA / git short SHA / "unknown"
    assert all(m["language"] in ("php", "markdown") for m in metadata if m["repo"] == "ushahidi")
    assert all(m["language"] in ("python", "markdown") for m in metadata if m["repo"] == "self")
    assert not any("generated" in m["source"] for m in metadata)
    assert "README.md" in {m["source"] for m in metadata if m["repo"] == "self"}

    ids = retriever.collection.get(include=[])["ids"]
    assert all(":" in chunk_id for chunk_id in ids)
    assert len(ids) == len(set(ids)) == sum(counts.values())

    # Python code outside functions is indexed too (2026-10-22): module-level
    # statements and class bodies, next to methods, whole files and docs
    assert {"module", "class", "method", "function", "file", "doc"} <= {m["type"] for m in metadata if m["repo"] == "self"}


def test_chunks_end_on_the_last_line_of_their_file(retriever):
    """A final newline is no extra line (2026-10-22): 3-line, 7-line and 13-line fixture files."""
    init = retriever.find_chunk("self", "pkg/__init__.py", 1)
    assert (init["type"], init["start_line"], init["end_line"]) == ("file", 1, 3)

    routes = retriever.find_chunk("ushahidi", "routes/api.php", 1)
    assert (routes["type"], routes["end_line"]) == ("file", 7)

    last_section = retriever.find_chunk("ushahidi", "src/Ushahidi/DataSource/data-flows.md", 13)
    assert (last_section["start_line"], last_section["end_line"]) == (11, 13)

    module = retriever.find_chunk("self", "pkg/dispatcher.py", 1)
    assert (module["type"], module["start_line"], module["end_line"]) == ("module", 1, 3)


def test_stats_report_both_repos(retriever):
    stats = retriever.stats()
    counts = counts_by_repo(retriever.collection)

    assert {name: info["chunks"] for name, info in stats["repos"].items()} == counts
    assert stats["repos"]["ushahidi"]["commit"] == config.USHAHIDI_COMMIT
    assert stats["repos"]["self"]["languages"] == ["python", "markdown"]
    assert stats["vector_store"] == "chroma"
    assert stats["default_repo"] == config.DEFAULT_REPO
    assert stats["weights"]["exact_identifier"] > 0
    assert all("path" not in info for info in stats["repos"].values())       # /api/stats is public


def test_repo_filter_limits_results_to_one_repository(retriever):
    for repo in ("ushahidi", "self"):
        result = retriever.search("how is a message sent", use_llm=False, repo=repo)
        assert result["semantic"] and {r["repo"] for r in result["semantic"]} == {repo}

    everything = retriever.search("how is a message sent", use_llm=False)
    assert {r["repo"] for r in everything["semantic"]} == {"ushahidi", "self"}

    python_only = retriever.search("which class dispatches an alert to a responder", use_llm=False, repo="self", include_docs=False)
    assert python_only["final"][0]["source"] == "pkg/dispatcher.py"
    assert all(r["type"] != "doc" for r in python_only["semantic"])


def test_get_chunk_and_find_chunk_on_the_real_database(retriever):
    hit = retriever.search("Where is an incoming SMS from Twilio handled?", use_llm=False)["final"][0]

    assert retriever.get_chunk(hit["id"])["content"] == hit["content"]
    assert retriever.get_chunk("ushahidi:999999") is None

    found = retriever.find_chunk("ushahidi", hit["source"], hit["start_line"])
    assert found["source"] == hit["source"] and found["start_line"] <= hit["start_line"] <= found["end_line"]
    assert retriever.find_chunk("self", "pkg/channels.py", 12)["method"] == "send"


def test_reingesting_one_repo_leaves_the_other_untouched(retriever):
    import ingestion

    before = counts_by_repo(retriever.collection)
    ushahidi_ids = set(retriever.collection.get(where={"repo": "ushahidi"}, include=[])["ids"])

    summary = ingestion.ingest_repo("self", progress=lambda *_: None)

    after = counts_by_repo(retriever.collection)
    assert summary["replaced"] == before["self"]
    assert after == before                                              # idempotent per repo
    assert set(retriever.collection.get(where={"repo": "ushahidi"}, include=[])["ids"]) == ushahidi_ids

    # The already-running retriever keeps answering
    results = retriever.search("EntityExists contract", use_llm=False)
    assert results["final"]


def test_rebuild_does_not_break_running_server(retriever):
    import ingestion

    before = retriever.collection.count()
    ingestion.main(["--rebuild"])

    # The running retriever must reconnect to the recreated collection
    # instead of failing every request until a restart
    results = retriever.search("EntityExists contract", use_llm=False)

    assert results["final"]
    assert retriever.collection.count() == before


def build_legacy_collection(path, model, fixtures):
    """A collection as built before 2026-10-21: ids "0".."n-1", no "repo" / "commit" metadata."""
    import chromadb

    import chunking
    import ingestion

    client = chromadb.PersistentClient(path=str(path))
    collection = client.create_collection(name=config.COLLECTION_NAME, metadata=ingestion.collection_metadata())
    _, _, chunks = chunking.collect_chunks(fixtures / "sample_repo", {"src", "routes"}, {"src"})
    embeddings = ingestion.embed_chunks(model, chunks, show_progress_bar=False)
    collection.add(
        ids=[str(i) for i in range(len(chunks))],
        embeddings=[list(map(float, vector)) for vector in embeddings],
        documents=[chunk["content"] for chunk in chunks],
        metadatas=[{k: v for k, v in chunking.build_metadata(chunk).items() if k not in ("repo", "commit")} for chunk in chunks],
    )
    return client, collection, len(chunks)


def test_legacy_collection_is_tagged_on_connect_and_found_by_the_default_search(retriever, tmp_path, request, capsys):
    import retrieval

    fixtures = request.config.rootpath / "tests" / "fixtures"
    client, collection, total = build_legacy_collection(tmp_path / "legacy", retriever.model, fixtures)

    # Real Chroma: a where-filter never matches the missing key (the reported bug)
    assert collection.get(where={"repo": config.LEGACY_REPO}, include=[])["ids"] == []

    legacy = retrieval.Retriever.__new__(retrieval.Retriever)
    legacy.client, legacy.model, legacy.store, legacy.vector_store, legacy._faiss = client, retriever.model, None, "chroma", None
    legacy.connect()

    assert f"Tagged {total} legacy chunk(s)" in capsys.readouterr().out
    assert len(collection.get(where={"repo": config.LEGACY_REPO}, include=[])["ids"]) == total
    result = legacy.search("Where is the EntityExists contract defined?", use_llm=False, repo=config.LEGACY_REPO)
    assert result["final"][0]["source"] == "src/Ushahidi/Contracts/EntityExists.php"


def test_reingesting_a_legacy_collection_replaces_instead_of_duplicating(retriever, tmp_path, request):
    import ingestion

    fixtures = request.config.rootpath / "tests" / "fixtures"
    client, collection, total = build_legacy_collection(tmp_path / "legacy-ingest", retriever.model, fixtures)

    summary = ingestion.ingest_repo("ushahidi", client=client, model=retriever.model, progress=lambda *_: None)

    assert summary["legacy_tagged"] == total and summary["replaced"] == total
    assert collection.count() == summary["chunks"] == summary["total"]
    assert all(chunk_id.startswith("ushahidi:") for chunk_id in collection.get(include=[])["ids"])


@pytest.mark.parametrize("question, expected_source", QUESTIONS)
def test_questions_retrieve_the_right_file(retriever, question, expected_source):
    result = retriever.search(question, use_llm=False, repo="ushahidi")

    top_sources = [r["source"] for r in result["final"][:2]]

    assert expected_source in top_sources
    assert result["llm_used"] is False
    assert result["llm_model"] is None


@pytest.mark.parametrize("question, expected_source", QUESTIONS)
def test_faiss_store_agrees_with_chroma(retriever, question, expected_source):
    pytest.importorskip("faiss")

    chroma = retriever.search(question, use_llm=False)

    retriever.use_store("faiss")
    try:
        faiss_result = retriever.search(question, use_llm=False)
        assert retriever.stats()["vector_store"] == "faiss"
    finally:
        retriever.use_store("chroma")

    assert faiss_result["semantic"][0]["source"] == chroma["semantic"][0]["source"]
    assert [r["id"] for r in faiss_result["semantic"][:5]] == [r["id"] for r in chroma["semantic"][:5]]
    assert faiss_result["semantic"][0]["distance"] == pytest.approx(chroma["semantic"][0]["distance"], abs=1e-4)
    assert expected_source in [r["source"] for r in faiss_result["final"][:2]]


def test_instant_code_search_and_stats(retriever):
    from rag_api import get_stats, search_code

    result = search_code("twilio sms webhook", k=3)

    assert len(result["results"]) == 3
    # Both the controller and the doc section describing the webhook are
    # correct hits; the controller must be near the top either way.
    files = [r["file"] for r in result["results"]]
    assert "src/Ushahidi/DataSource/Twilio/TwilioController.php" in files
    assert result["timings"]["rerank_ms"] == 0          # no LLM involved
    assert result["timings"]["retrieval_ms"] < 5000

    stats = get_stats()
    assert stats["chunks"] == retriever.collection.count()
    assert {"method", "file", "doc"} <= set(stats["by_type"])
    assert stats["llm_configured"] is False


def test_rag_answer_without_llm_returns_real_sources(retriever):
    from rag_api import get_rag_answer

    response = get_rag_answer("Where is the EntityExists contract defined?")

    assert response["answer"] is None
    assert response["llm_used"] is False
    assert "GROQ_API_KEY" in response["warning"]
    assert response["sources"][0]["file"] == "src/Ushahidi/Contracts/EntityExists.php"
    assert response["sources"][0]["start_line"] >= 1
