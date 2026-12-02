import re
import sys
import threading
import types

import pytest
from fastapi.testclient import TestClient

import app as app_module
import config


# ============================================================
# 1. Fakes: the typed errors each layer raises
# ============================================================

class DatabaseNotReadyError(RuntimeError):
    pass


class GenerationError(RuntimeError):
    pass


class SourcegraphError(RuntimeError):
    pass


class LLMRequestError(RuntimeError):
    pass


class UnknownModelError(LLMRequestError, ValueError):
    pass


class ChunkNotFoundError(LookupError):
    pass


@pytest.fixture
def client():
    return TestClient(app_module.app)


@pytest.fixture(autouse=True)
def fresh_guard():
    """
    Every test starts from the zero-configuration guard (no token,
    20/minute, 4 slots) with empty counters, whatever the developer's .env
    says; the module's own settings are restored afterwards.
    """

    app_module.configure_guard(token="", scope="llm", rate_limit=app_module.DEFAULT_LLM_RATE_LIMIT,
                               max_concurrent=app_module.DEFAULT_LLM_MAX_CONCURRENT)
    yield app_module.guard
    app_module.configure_guard()


@pytest.fixture
def fake_pipeline(monkeypatch):
    """
    Replace the heavy modules (chromadb + torch + network) that the API
    imports lazily, so the API contract can be tested quickly. The stubs
    carry the error classes app.run_pipeline maps to status codes.
    """

    rag_api = types.ModuleType("rag_api")
    rag_api.ChunkNotFoundError = ChunkNotFoundError

    retrieval = types.ModuleType("retrieval")
    retrieval.DatabaseNotReadyError = DatabaseNotReadyError

    generator = types.ModuleType("generator")
    generator.GenerationError = GenerationError

    sourcegraph = types.ModuleType("sourcegraph")
    sourcegraph.SourcegraphError = SourcegraphError

    llm = types.ModuleType("llm")
    llm.LLMRequestError = LLMRequestError
    llm.UnknownModelError = UnknownModelError

    for name, module in {
        "rag_api": rag_api, "retrieval": retrieval, "generator": generator, "sourcegraph": sourcegraph, "llm": llm,
    }.items():
        monkeypatch.setitem(sys.modules, name, module)

    # the stubs are bundled so a test can reach e.g. fake_pipeline.sourcegraph
    rag_api.sourcegraph = sourcegraph

    return rag_api


def raising(error):
    """A pipeline function that raises `error` whatever it is called with."""

    def call(*args, **kwargs):
        raise error

    return call


# ============================================================
# 2. Page and static assets
# ============================================================

def test_home_page_renders(client):
    response = client.get("/")
    assert response.status_code == 200
    assert "Disaster Response" in response.text


def test_static_files_are_served(client):
    assert client.get("/static/js/script.js").status_code == 200


def test_browsers_never_run_a_stale_script(client):
    # The script URL carries a version that changes with the file, and the
    # page + static files must be re-checked on every load
    page = client.get("/")
    version = app_module.asset_version()

    assert f"/static/js/script.js?v={version}" in page.text
    assert f"/static/css/style.css?v={version}" in page.text
    assert page.headers["cache-control"] == "no-cache"
    assert client.get("/static/js/script.js").headers["cache-control"] == "no-cache"


def test_page_has_the_model_and_sourcegraph_controls_and_no_repo_picker(client):
    page = client.get("/").text

    for element_id in ("askModel", "sourcegraphPanel", "sourcegraphToggle", "conceptMap", "catalogList"):
        assert f'id="{element_id}"' in page, element_id
    # since 2026-10-25 the web UI searches Ushahidi only (the API keeps ?repo=); since 2026-10-27 the
    # sidebar status box, the local-index column, the Learning Path and Insights tabs are gone too
    for element_id in ("askRepo", "codeSearchRepo", "statRepos", "statusPanel", "statStore", "localSearchColumn", "codeSearchResults",
                       "pathInput", "insightsBody"):
        assert f'id="{element_id}"' not in page, element_id
    assert 'data-tab="insights"' not in page and 'data-tab="path"' not in page


def test_page_copy_matches_the_contract(client):
    """UI review 2026-10-23: tooltips must not promise what the backend does not do."""
    page = client.get("/").text
    script = (app_module.FRONTEND_DIR / "static" / "js" / "script.js").read_text(encoding="utf-8")

    assert "return defaultRepo();" in script                          # no repo picker: always the default repository
    assert "the local model writes a short answer without reranking" in page   # askModel (3b)
    assert "Ctrl/⌘ K" not in page and 'class="input-hint"' not in page   # the hints under the Ask bar left the page (2026-10-27)
    # prompt names come from /api/stats prompt_versions, never from a hardcoded tooltip (9)
    assert "(prompt explain@v1)" not in script and "(prompt refactor@v1)" not in script
    assert "promptVersion('explain', 'explain@v1')" in script
    # the evidence header and history entries are keyboard-operable (5)
    assert 'data-action="toggle-sources" role="button" tabindex="0"' in script
    assert 'data-action="toggle-history" role="button" tabindex="0"' in script
    # model Markdown: no style attributes or form controls survive sanitising (security review)
    assert "FORBID_ATTR: ['style']" in script


def test_healthz(client):
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json()["status"] == "ok"


# ============================================================
# 3. /api/ask
# ============================================================

def test_ask_returns_pipeline_result(client, fake_pipeline):
    calls = []

    def get_rag_answer(question, history=None, repo=None, model=None):
        calls.append({"question": question, "history": history, "repo": repo, "model": model})
        return {"answer": {"simple": f"echo: {question}"}, "sources": [], "llm_used": True, "warning": None}

    fake_pipeline.get_rag_answer = get_rag_answer

    response = client.post("/api/ask", json={"question": "where is SMS parsed"})

    assert response.status_code == 200
    assert response.json()["answer"]["simple"] == "echo: where is SMS parsed"
    # omitted fields reach rag_api as None (it applies the measured repo default itself)
    assert calls == [{"question": "where is SMS parsed", "history": None, "repo": None, "model": None}]


def test_ask_forwards_history_repo_and_model(client, fake_pipeline):
    calls = []

    def get_rag_answer(question, history=None, repo=None, model=None):
        calls.append({"history": history, "repo": repo, "model": model})
        return {"answer": None, "sources": [], "llm_used": False, "warning": "x"}

    fake_pipeline.get_rag_answer = get_rag_answer

    body = {
        "question": "where is it validated?",
        "history": [{"role": "user", "content": "How does UpdateUsecase work?"},
                    {"role": "assistant", "content": "It loads the entity, then..."}],
        "repo": "all",
        "model": "openai/gpt-oss-20b",
    }

    assert client.post("/api/ask", json=body).status_code == 200
    assert calls == [{
        "history": [{"role": "user", "content": "How does UpdateUsecase work?"},
                    {"role": "assistant", "content": "It loads the entity, then..."}],
        "repo": "all",
        "model": "openai/gpt-oss-20b",
    }]


@pytest.mark.parametrize("body", [
    {"question": ""},
    {"question": "x" * 1001},
    {"question": "ok", "history": [{"role": "system", "content": "hi"}]},
    {"question": "ok", "history": [{"role": "user", "content": ""}]},
    {"question": "ok", "history": [{"role": "user", "content": "x" * 2001}]},
    {"question": "ok", "history": [{"role": "user", "content": "turn"}] * 7},
    {"question": "ok", "repo": "r" * 101},
    {"question": "ok", "model": "m" * 101},
    {"question": "ok", "history": "not a list"},
])
def test_ask_rejects_bad_bodies_with_422(client, fake_pipeline, body):
    fake_pipeline.get_rag_answer = raising(AssertionError("pipeline must not run"))

    assert client.post("/api/ask", json=body).status_code == 422


def test_ask_rejects_an_unknown_repo_before_retrieval(client, fake_pipeline):
    fake_pipeline.get_rag_answer = raising(AssertionError("pipeline must not run"))

    response = client.post("/api/ask", json={"question": "ok", "repo": "nope"})

    assert response.status_code == 422
    assert "nope" in response.json()["error"]
    for name in list(config.REPOS) + ["all"]:
        assert name in response.json()["error"]


def test_ask_reports_missing_database_as_503(client, fake_pipeline):
    fake_pipeline.get_rag_answer = raising(
        DatabaseNotReadyError("Vector database not found. Build it with: python ingestion.py"))

    response = client.post("/api/ask", json={"question": "anything"})

    assert response.status_code == 503
    assert "ingestion.py" in response.json()["error"]


def test_ask_reports_unknown_model_as_422(client, fake_pipeline):
    fake_pipeline.get_rag_answer = raising(UnknownModelError("Unknown model 'gpt-9'. Choose one of: a, b"))

    response = client.post("/api/ask", json={"question": "anything", "model": "gpt-9"})

    assert response.status_code == 422
    assert "gpt-9" in response.json()["error"]


def test_ask_reports_unexpected_errors_as_500(client, fake_pipeline):
    fake_pipeline.get_rag_answer = raising(ValueError("boom"))

    response = client.post("/api/ask", json={"question": "anything"})

    assert response.status_code == 500
    assert "boom" in response.json()["error"]


# ============================================================
# 4. /api/search
# ============================================================

def test_search_returns_instant_results(client, fake_pipeline):
    calls = []

    def search_code(query, k, repo=None):
        calls.append((query, k, repo))
        return {"query": query, "results": [{"file": "a.php"}], "timings": {"retrieval_ms": 40}}

    fake_pipeline.search_code = search_code

    response = client.get("/api/search", params={"q": "incoming sms", "k": 5})

    assert response.status_code == 200
    assert response.json()["results"][0]["file"] == "a.php"
    assert calls == [("incoming sms", 5, None)]


def test_search_forwards_repo(client, fake_pipeline):
    calls = []

    def search_code(query, k, repo=None):
        calls.append(repo)
        return {"query": query, "results": [], "timings": {}}

    fake_pipeline.search_code = search_code

    assert client.get("/api/search", params={"q": "x", "repo": "self"}).status_code == 200
    assert client.get("/api/search", params={"q": "x", "repo": "all"}).status_code == 200
    assert calls == ["self", "all"]


def test_search_validates_parameters(client, fake_pipeline):
    fake_pipeline.search_code = raising(AssertionError("pipeline must not run"))

    assert client.get("/api/search", params={"q": ""}).status_code == 422
    assert client.get("/api/search", params={"q": "x", "k": 999}).status_code == 422
    assert client.get("/api/search", params={"q": "x", "repo": "unknown-repo"}).status_code == 422


def test_search_reports_missing_database_as_503(client, fake_pipeline):
    fake_pipeline.search_code = raising(DatabaseNotReadyError("no db"))

    assert client.get("/api/search", params={"q": "x"}).status_code == 503


@pytest.fixture
def why_pipeline(fake_pipeline):
    """
    The rag_api pieces /api/search?why=true is built from. retriever_search
    returns one canned retrieval; sources_with_why records what it was given.
    """

    retrieval = {
        "semantic": [{"source": "b.php"}, {"source": "a.php"}],
        "hybrid": [{"source": "a.php"}, {"source": "b.php"}],
        "final": [{"source": "a.php"}, {"source": "b.php"}],
        "llm_used": False,
        "timings": {"retrieval_ms": 12},
    }

    fake_pipeline.calls = []

    def retriever_search(query, **options):
        fake_pipeline.calls.append(("retriever_search", query, options))
        return retrieval

    def sources_with_why(result, k):
        fake_pipeline.calls.append(("sources_with_why", result is retrieval, k))
        return [{"file": r["source"], "why": {"semantic_rank": 2, "hybrid_rank": 1, "final_rank": 1,
                                             "reranked_by_llm": False}} for r in result["final"][:k]]

    fake_pipeline.SEARCH_MAX_K = 30
    fake_pipeline.ALL_REPOS = "all"
    fake_pipeline.effective_repo = lambda repo: None if repo == "all" else (repo or "ushahidi")
    fake_pipeline.retriever_search = retriever_search
    fake_pipeline.sources_with_why = sources_with_why
    fake_pipeline.assess_evidence = lambda result: {"level": "strong", "checked": result is retrieval}
    fake_pipeline.search_code = raising(AssertionError("why=true must not go through search_code"))

    return fake_pipeline


def test_search_with_why_adds_the_score_breakdown_without_the_llm(client, why_pipeline):
    response = client.get("/api/search", params={"q": "map pin", "k": 1, "why": "true"})

    assert response.status_code == 200
    body = response.json()
    assert body == {
        "query": "map pin",
        "repo": "ushahidi",
        "results": [{"file": "a.php", "why": {"semantic_rank": 2, "hybrid_rank": 1, "final_rank": 1,
                                              "reranked_by_llm": False}}],
        "intent": {"intent": "explain", "label": "Explain", "description": "How something works", "matched": ""},
        "evidence": {"level": "strong", "checked": True},
        "timings": {"retrieval_ms": 12},
    }
    # the default repository is filled in, the LLM reranker stays off, the question type is routed
    assert why_pipeline.calls == [
        ("retriever_search", "map pin", {"use_llm": False, "repo": "ushahidi", "intent": "explain"}),
        ("sources_with_why", True, 1),
    ]


def test_search_with_why_forwards_repo_and_reports_all(client, why_pipeline):
    assert client.get("/api/search", params={"q": "x", "why": "true", "repo": "self"}).json()["repo"] == "self"
    assert client.get("/api/search", params={"q": "x", "why": "true", "repo": "all"}).json()["repo"] == "all"

    repos = [options["repo"] for name, _, options in why_pipeline.calls if name == "retriever_search"]
    assert repos == ["self", None]


def test_search_without_why_keeps_the_plain_contract(client, why_pipeline):
    calls = []

    def search_code(query, k, repo=None):
        calls.append((query, k, repo))
        return {"query": query, "results": [{"file": "a.php"}], "timings": {}}

    why_pipeline.search_code = search_code

    for params in ({"q": "x"}, {"q": "x", "why": "false"}):
        response = client.get("/api/search", params=params)
        assert response.status_code == 200
        assert "why" not in response.json()["results"][0]

    assert calls == [("x", 10, None), ("x", 10, None)]
    assert not why_pipeline.calls


def test_search_with_why_against_the_real_rag_api(client, monkeypatch):
    # Contract check: search_with_why only uses names rag_api really has,
    # and its output is what the page's "Why this result" panel reads
    import rag_api

    def hit(source, start, similarity, semantic_rank):
        return {
            "id": f"{source}:{start}", "repo": "self", "source": source, "start_line": start, "end_line": start + 4,
            "class": "", "method": "f", "type": "function", "content": "code", "score": similarity + 0.05,
            "similarity": similarity, "distance": 1 - similarity, "exact_identifier_score": 0,
            "identifier_matches": ["f"], "code_matches": ["code"], "structural_matches": [],
            "implementation_score": 1, "semantic_rank": semantic_rank,
        }

    first, second = hit("a.py", 1, 0.7, 2), hit("b.py", 9, 0.72, 1)
    searches = []

    class Retriever:
        def search(self, question, use_llm=True, repo=None, model=None, **kwargs):
            searches.append((question, use_llm, repo))
            return {"semantic": [second, first], "hybrid": [first, second], "final": [first, second],
                    "llm_used": False, "timings": {"retrieval_ms": 3}}

    monkeypatch.setattr(rag_api, "get_retriever", lambda: Retriever())

    response = client.get("/api/search", params={"q": "f", "k": 1, "why": "true", "repo": "self"})

    assert response.status_code == 200
    body = response.json()
    assert searches == [("f", False, "self")]
    assert [r["file"] for r in body["results"]] == ["a.py"]
    why = body["results"][0]["why"]
    assert (why["semantic_rank"], why["hybrid_rank"], why["final_rank"]) == (2, 1, 1)
    assert why["reranked_by_llm"] is False
    assert why["similarity"] == 0.7 and why["implementation_score"] == 1


def test_search_with_why_validates_and_maps_errors(client, why_pipeline):
    assert client.get("/api/search", params={"q": "x", "why": "maybe"}).status_code == 422
    assert client.get("/api/search", params={"q": "x", "why": "true", "repo": "unknown-repo"}).status_code == 422
    assert not why_pipeline.calls

    why_pipeline.retriever_search = raising(DatabaseNotReadyError("no db"))

    assert client.get("/api/search", params={"q": "x", "why": "true"}).status_code == 503


# ============================================================
# 5. /api/sourcegraph
# ============================================================

def test_sourcegraph_returns_formulation_and_results(client, fake_pipeline):
    calls = []

    def search_question(question, k):
        calls.append((question, k))
        return {
            "question": question,
            "formulation": {"intent": "definition", "queries": ["repo:^github.com/ushahidi/platform$ type:symbol x"]},
            "attempts": [{"query": "q1", "match_count": 2}],
            "query": "q1",
            "results": [{"file": "src/A.php", "start_line": 3, "end_line": 3, "type": "symbol:method",
                         "url": "https://sourcegraph.com/x"}],
            "match_count": 2, "duration_ms": 120, "limit_hit": False, "url": "https://sourcegraph.com/search?q=q1",
            "warning": None,
        }

    fake_pipeline.sourcegraph.search_question = search_question

    response = client.get("/api/sourcegraph", params={"q": "where is verifyEntityLoaded", "k": 5})

    assert response.status_code == 200
    assert response.json()["results"][0]["file"] == "src/A.php"
    assert response.json()["formulation"]["intent"] == "definition"
    assert calls == [("where is verifyEntityLoaded", 5)]


def test_sourcegraph_defaults_k_to_10(client, fake_pipeline):
    calls = []

    def search_question(question, k):
        calls.append(k)
        return {"results": []}

    fake_pipeline.sourcegraph.search_question = search_question

    assert client.get("/api/sourcegraph", params={"q": "x"}).status_code == 200
    assert calls == [10]


def test_sourcegraph_validates_parameters(client, fake_pipeline):
    fake_pipeline.sourcegraph.search_question = raising(AssertionError("must not run"))

    assert client.get("/api/sourcegraph", params={"q": ""}).status_code == 422
    assert client.get("/api/sourcegraph", params={"q": "x", "k": 0}).status_code == 422
    assert client.get("/api/sourcegraph", params={"q": "x", "k": 31}).status_code == 422


def test_sourcegraph_throttled_instance_is_502_with_the_reason(client, fake_pipeline):
    fake_pipeline.sourcegraph.search_question = raising(
        SourcegraphError("https://sourcegraph.com is rate limiting anonymous searches (HTTP 429); wait a minute"))

    response = client.get("/api/sourcegraph", params={"q": "x"})

    assert response.status_code == 502
    assert "HTTP 429" in response.json()["error"]


def test_sourcegraph_unexpected_error_is_500(client, fake_pipeline):
    fake_pipeline.sourcegraph.search_question = raising(KeyError("matchCount"))

    assert client.get("/api/sourcegraph", params={"q": "x"}).status_code == 500


# ============================================================
# 6. /api/explain and /api/refactor
# ============================================================

CHUNK = {"id": "12", "repo": "ushahidi", "file": "src/A.php", "start_line": 3, "end_line": 9,
         "class": "A", "method": "run", "type": "method", "score": 0, "content": "code"}


def test_explain_by_chunk_id(client, fake_pipeline):
    calls = []

    def explain_source(chunk_id=None, question=None, model=None, file=None, start_line=None, end_line=None, repo=None):
        calls.append(dict(chunk_id=chunk_id, question=question, model=model, file=file, start_line=start_line,
                          end_line=end_line, repo=repo))
        return {"chunk": CHUNK, "explanation": "# Purpose\nIt runs.", "prompt_version": "explain@v1",
                "llm_model": "qwen/qwen3.8-27b", "timings": {"generation_ms": 900}}

    fake_pipeline.explain_source = explain_source

    response = client.post("/api/explain", json={"chunk_id": "12", "question": "what does it throw?"})

    assert response.status_code == 200
    assert response.json()["explanation"].startswith("# Purpose")
    assert response.json()["prompt_version"] == "explain@v1"
    assert calls == [dict(chunk_id="12", question="what does it throw?", model=None, file=None, start_line=None,
                          end_line=None, repo=None)]


def test_explain_by_file_and_lines(client, fake_pipeline):
    calls = []

    def explain_source(**kwargs):
        calls.append(kwargs)
        return {"chunk": CHUNK, "explanation": "x", "prompt_version": "explain@v1", "llm_model": "m",
                "timings": {"generation_ms": 1}}

    fake_pipeline.explain_source = explain_source

    body = {"file": "src/A.php", "start_line": 3, "end_line": 9, "repo": "ushahidi", "model": "openai/gpt-oss-20b"}

    assert client.post("/api/explain", json=body).status_code == 200
    assert calls[0]["chunk_id"] is None
    assert (calls[0]["file"], calls[0]["start_line"], calls[0]["end_line"]) == ("src/A.php", 3, 9)
    assert calls[0]["repo"] == "ushahidi" and calls[0]["model"] == "openai/gpt-oss-20b"


def test_refactor_by_chunk_id_with_goal(client, fake_pipeline):
    calls = []

    def refactor_source(chunk_id=None, goal=None, model=None, file=None, start_line=None, end_line=None, repo=None):
        calls.append((chunk_id, goal, model))
        return {"chunk": CHUNK, "diff": "--- a/src/A.php\n+++ b/src/A.php\n@@ -3,1 +3,1 @@\n-a\n+b\n",
                "rationale": "shorter", "prompt_version": "refactor@v1", "llm_model": "m",
                "timings": {"generation_ms": 1}}

    fake_pipeline.refactor_source = refactor_source

    response = client.post("/api/refactor", json={"chunk_id": "self:4", "goal": "use array_map"})

    assert response.status_code == 200
    assert response.json()["diff"].startswith("--- a/src/A.php")
    assert response.json()["rationale"] == "shorter"
    assert calls == [("self:4", "use array_map", None)]


@pytest.mark.parametrize("endpoint", ["/api/explain", "/api/refactor"])
@pytest.mark.parametrize("body", [
    {},                                                   # neither chunk_id nor file
    {"file": "src/A.php"},                                # file without start_line
    {"start_line": 3},                                    # line without file
    {"file": "src/A.php", "start_line": 0},               # lines are 1-based
    {"file": "src/A.php", "start_line": 9, "end_line": 3},  # end before start
    {"chunk_id": "x" * 101},
    {"chunk_id": "1", "model": "m" * 101},
    {"chunk_id": "1", "question": "q" * 1001, "goal": "g" * 1001},
])
def test_tools_reject_bad_bodies_with_422(client, fake_pipeline, endpoint, body):
    fake_pipeline.explain_source = raising(AssertionError("must not run"))
    fake_pipeline.refactor_source = raising(AssertionError("must not run"))

    assert client.post(endpoint, json=body).status_code == 422


@pytest.mark.parametrize("endpoint,function", [("/api/explain", "explain_source"), ("/api/refactor", "refactor_source")])
def test_tools_map_each_layer_error_to_its_status(client, fake_pipeline, endpoint, function):
    cases = [
        (ChunkNotFoundError("No indexed chunk with id '999'."), 404),
        (GenerationError("No LLM configured (GROQ_API_KEY ...)"), 502),
        (GenerationError("The model did not return a unified diff for src/A.php"), 502),
        (UnknownModelError("Unknown model 'x'"), 422),
        (DatabaseNotReadyError("no db"), 503),
        (RuntimeError("boom"), 500),
    ]

    for error, status in cases:
        setattr(fake_pipeline, function, raising(error))

        response = client.post(endpoint, json={"chunk_id": "999"})

        assert response.status_code == status, (error, response.json())
        assert str(error) in response.json()["error"]


def test_tools_reject_an_unknown_repo(client, fake_pipeline):
    fake_pipeline.explain_source = raising(AssertionError("must not run"))

    response = client.post("/api/explain", json={"chunk_id": "1", "repo": "mystery"})

    assert response.status_code == 422
    assert "mystery" in response.json()["error"]


# ============================================================
# 7. /api/stats
# ============================================================

def test_stats_endpoint_adds_ui_settings(client, fake_pipeline):
    fake_pipeline.get_stats = lambda: {
        "chunks": 6361, "llm_configured": True,
        "repos": {"ushahidi": {"chunks": 5698}, "self": {"chunks": 663}},
        "vector_store": "chroma", "models": ["qwen/qwen3.8-27b"],
    }

    response = client.get("/api/stats")

    assert response.status_code == 200
    data = response.json()
    assert data["chunks"] == 6361
    assert data["repos"]["self"]["chunks"] == 663
    # the adapter adds what the page needs for its labels and the Sourcegraph caption
    assert data["rerank_top_k"] == config.RERANK_TOP_K
    assert data["sourcegraph"] == {
        "url": config.SOURCEGRAPH_URL, "repo": config.SOURCEGRAPH_REPO, "rev": config.SOURCEGRAPH_REV,
    }


def test_stats_reports_missing_database_as_503(client, fake_pipeline):
    fake_pipeline.get_stats = raising(DatabaseNotReadyError("no db"))

    assert client.get("/api/stats").status_code == 503


def test_run_pipeline_works_without_the_optional_modules(monkeypatch):
    # A stripped image without sourcegraph.py must still map the other errors
    for name in ("sourcegraph", "generator", "llm"):
        monkeypatch.setitem(sys.modules, name, None)

    retrieval = types.ModuleType("retrieval")
    retrieval.DatabaseNotReadyError = DatabaseNotReadyError
    monkeypatch.setitem(sys.modules, "retrieval", retrieval)
    monkeypatch.setitem(sys.modules, "rag_api", types.ModuleType("rag_api"))

    assert app_module.run_pipeline(lambda: {"ok": True}) == {"ok": True}
    assert app_module.run_pipeline(raising(DatabaseNotReadyError("x"))).status_code == 503
    assert app_module.run_pipeline(raising(RuntimeError("x"))).status_code == 500


# ============================================================
# 8. Guarding the LLM endpoints: access token, rate limit, concurrency cap
# ============================================================

TOKEN = "correct-horse-battery-staple"

GUARD_SETTINGS = ("HUB_ACCESS_TOKEN", "HUB_ACCESS_SCOPE", "LLM_RATE_LIMIT", "LLM_MAX_CONCURRENT")


@pytest.fixture
def llm_calls(fake_pipeline):
    """Every endpoint answers 200; the list records each call that reached an LLM endpoint's pipeline."""

    calls = []

    def answer(*args, **kwargs):
        calls.append(args or kwargs)
        return {"answer": None, "sources": [], "llm_used": False, "warning": None}

    fake_pipeline.get_rag_answer = answer
    fake_pipeline.explain_source = answer
    fake_pipeline.refactor_source = answer
    fake_pipeline.search_code = lambda query, k, repo=None: {"query": query, "results": [], "timings": {}}
    fake_pipeline.get_stats = lambda: {"chunks": 1}
    fake_pipeline.sourcegraph.search_question = lambda question, k: {"results": []}

    return calls


def ask(client, **headers):
    return client.post("/api/ask", json={"question": "x"}, headers=headers)


def test_llm_rate_limit_answers_429_with_retry_after(client, llm_calls):
    app_module.configure_guard(token="", rate_limit="3/minute", max_concurrent=4)

    statuses = [ask(client).status_code for _ in range(3)]
    over = ask(client)

    assert statuses == [200, 200, 200]
    assert over.status_code == 429
    assert 1 <= int(over.headers["retry-after"]) <= 60
    assert "3/minute" in over.json()["error"] and "Try again in" in over.json()["error"]
    assert len(llm_calls) == 3                       # the fourth never reached the pipeline
    # explain and refactor draw on the same per-client budget
    assert client.post("/api/explain", json={"chunk_id": "1"}).status_code == 429
    assert client.post("/api/refactor", json={"chunk_id": "1"}).status_code == 429
    assert len(llm_calls) == 3


def test_twenty_llm_requests_per_minute_per_client_by_default(client, llm_calls):
    assert [ask(client).status_code for _ in range(21)] == [200] * 20 + [429]


def test_search_stats_sourcegraph_page_and_healthz_are_never_rate_limited(client, llm_calls):
    app_module.configure_guard(token="", rate_limit="1/minute", max_concurrent=1)

    assert ask(client).status_code == 200
    assert ask(client).status_code == 429

    for _ in range(5):
        assert client.get("/api/search", params={"q": "x"}).status_code == 200
        assert client.get("/api/stats").status_code == 200
        assert client.get("/api/sourcegraph", params={"q": "x"}).status_code == 200
        assert client.get("/healthz").status_code == 200
        assert client.get("/").status_code == 200


def test_rate_limit_is_per_client_address(fake_pipeline, llm_calls):
    app_module.configure_guard(token="", rate_limit="1/minute", max_concurrent=4)
    first = TestClient(app_module.app, client=("203.0.113.1", 50000))
    second = TestClient(app_module.app, client=("203.0.113.2", 50000))

    assert ask(first).status_code == 200
    assert ask(first).status_code == 429
    assert ask(second).status_code == 200


def test_zero_configuration_defaults(monkeypatch):
    for name in GUARD_SETTINGS:
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delattr(config, name, raising=False)

    guard = app_module.configure_guard()

    assert guard.token == "" and guard.scope == "llm"
    assert (guard.limiter.limit, guard.limiter.window) == (20, 60.0)
    assert guard.slots.limit == 4
    assert not guard.needs_token("/api/ask")


def test_settings_come_from_the_environment(monkeypatch):
    for name in GUARD_SETTINGS:
        monkeypatch.delattr(config, name, raising=False)
    monkeypatch.setenv("HUB_ACCESS_TOKEN", f"  {TOKEN}  ")
    monkeypatch.setenv("HUB_ACCESS_SCOPE", "API")
    monkeypatch.setenv("LLM_RATE_LIMIT", "5/second")
    monkeypatch.setenv("LLM_MAX_CONCURRENT", "2")

    guard = app_module.configure_guard()

    assert guard.token == TOKEN and guard.scope == "api"
    assert (guard.limiter.limit, guard.limiter.window) == (5, 1.0)
    assert guard.slots.limit == 2


def test_blank_settings_mean_the_defaults(monkeypatch):
    # docker-compose passes unset variables through as empty strings
    for name in GUARD_SETTINGS:
        monkeypatch.delattr(config, name, raising=False)
        monkeypatch.setenv(name, "")

    guard = app_module.configure_guard()

    assert guard.token == "" and guard.scope == "llm"
    assert (guard.limiter.limit, guard.limiter.window, guard.slots.limit) == (20, 60.0, 4)


@pytest.mark.parametrize("text, expected", [
    ("20/minute", (20, 60.0)),
    ("5/second", (5, 1.0)),
    ("100/hour", (100, 3600.0)),
    ("1000/day", (1000, 86400.0)),
    ("30/10m", (30, 600.0)),
    ("2 per min", (2, 60.0)),
    (" 7 / MINUTES ", (7, 60.0)),
    ("0", None),
    ("off", None),
    ("unlimited", None),
])
def test_parse_rate_limit(text, expected):
    assert app_module.parse_rate_limit(text) == expected


@pytest.mark.parametrize("text", ["", "20", "minute", "20/fortnight", "0/minute", "-1/minute", "20/0s", "lots"])
def test_parse_rate_limit_rejects_malformed_values(text):
    with pytest.raises(ValueError):
        app_module.parse_rate_limit(text)


def test_malformed_settings_fall_back_to_the_defaults(capsys):
    guard = app_module.configure_guard(token="", scope="everything", rate_limit="lots", max_concurrent="many")

    assert guard.scope == "llm"
    assert (guard.limiter.limit, guard.limiter.window, guard.slots.limit) == (20, 60.0, 4)
    printed = capsys.readouterr().out
    assert "HUB_ACCESS_SCOPE" in printed and "LLM_RATE_LIMIT" in printed and "LLM_MAX_CONCURRENT" in printed


def test_rate_limit_off_and_no_concurrency_cap(client, llm_calls):
    guard = app_module.configure_guard(token="", rate_limit="off", max_concurrent=0)

    assert guard.limiter is None and guard.rate_text == "off"
    assert all(ask(client).status_code == 200 for _ in range(30))


def test_concurrency_cap_answers_429_when_every_slot_is_busy(client, llm_calls):
    guard = app_module.configure_guard(token="", rate_limit="off", max_concurrent=1)
    assert guard.slots.try_acquire()                 # one LLM request already running

    busy = ask(client)

    assert busy.status_code == 429
    assert busy.headers["retry-after"] == str(app_module.BUSY_RETRY_AFTER_SECONDS)
    assert "LLM_MAX_CONCURRENT" in busy.json()["error"]
    assert llm_calls == []

    guard.slots.release()

    assert ask(client).status_code == 200
    assert guard.slots.active == 0                   # the slot is given back after the answer


def test_a_slot_is_given_back_when_the_pipeline_fails(client, fake_pipeline):
    guard = app_module.configure_guard(token="", rate_limit="off", max_concurrent=1)
    fake_pipeline.get_rag_answer = raising(RuntimeError("boom"))

    assert ask(client).status_code == 500
    assert ask(client).status_code == 500            # not 429: the first request released its slot
    assert guard.slots.active == 0


def test_a_slow_llm_request_holds_its_slot_while_search_keeps_working(fake_pipeline):
    guard = app_module.configure_guard(token="", rate_limit="off", max_concurrent=1)
    started, release = threading.Event(), threading.Event()

    def slow_answer(question, **kwargs):
        started.set()
        release.wait(10)
        return {"answer": None, "sources": [], "llm_used": False, "warning": None}

    fake_pipeline.get_rag_answer = slow_answer
    fake_pipeline.search_code = lambda query, k, repo=None: {"query": query, "results": [], "timings": {}}
    statuses = {}
    first = threading.Thread(target=lambda: statuses.setdefault("first", ask(TestClient(app_module.app)).status_code))
    first.start()

    try:
        assert started.wait(10)
        other = TestClient(app_module.app)
        assert ask(other).status_code == 429
        assert other.get("/api/search", params={"q": "x"}).status_code == 200
    finally:
        release.set()
        first.join(10)

    assert statuses["first"] == 200
    assert guard.slots.active == 0


def test_token_guards_the_llm_endpoints_when_configured(client, llm_calls):
    app_module.configure_guard(token=TOKEN, scope="llm", rate_limit="off", max_concurrent=4)

    missing = ask(client)
    wrong = ask(client, **{"X-Hub-Token": "guess"})
    right = ask(client, **{"X-Hub-Token": TOKEN})

    assert missing.status_code == 401 and wrong.status_code == 401
    assert "X-Hub-Token" in missing.json()["error"] and "required" in missing.json()["error"]
    assert "not accepted" in wrong.json()["error"]
    assert missing.headers["www-authenticate"].startswith("X-Hub-Token")
    assert TOKEN not in missing.text + wrong.text
    assert right.status_code == 200
    assert len(llm_calls) == 1

    for endpoint in ("/api/explain", "/api/refactor"):
        assert client.post(endpoint, json={"chunk_id": "1"}).status_code == 401
        assert client.post(endpoint, json={"chunk_id": "1"}, headers={"X-Hub-Token": TOKEN}).status_code == 200


def test_token_scope_llm_leaves_search_stats_page_and_healthz_open(client, llm_calls):
    app_module.configure_guard(token=TOKEN, scope="llm")

    for path, params in (("/api/search", {"q": "x"}), ("/api/stats", None), ("/api/sourcegraph", {"q": "x"}),
                         ("/healthz", None), ("/", None), ("/static/js/script.js", None)):
        assert client.get(path, params=params).status_code == 200, path


def test_token_scope_api_guards_every_api_endpoint_but_not_the_page(client, llm_calls):
    app_module.configure_guard(token=TOKEN, scope="api")

    for path, params in (("/api/search", {"q": "x"}), ("/api/stats", None), ("/api/sourcegraph", {"q": "x"})):
        assert client.get(path, params=params).status_code == 401, path
        assert client.get(path, params=params, headers={"X-Hub-Token": TOKEN}).status_code == 200, path

    for path in ("/", "/healthz", "/static/js/script.js"):
        assert client.get(path).status_code == 200, path


def test_without_a_configured_token_a_stale_browser_token_is_ignored(client, llm_calls):
    assert ask(client, **{"X-Hub-Token": "left-over-in-localStorage"}).status_code == 200


def test_refused_tokens_do_not_use_up_the_rate_limit(client, llm_calls):
    app_module.configure_guard(token=TOKEN, rate_limit="1/minute")

    assert [ask(client).status_code for _ in range(3)] == [401, 401, 401]
    assert ask(client, **{"X-Hub-Token": TOKEN}).status_code == 200
    assert ask(client, **{"X-Hub-Token": TOKEN}).status_code == 429


def test_guard_holds_behind_a_proxy_prefix(fake_pipeline, llm_calls):
    # uvicorn --root-path /hub: the router strips the prefix, so must the guard
    app_module.configure_guard(token=TOKEN, rate_limit="1/minute")
    prefixed = TestClient(app_module.app, root_path="/hub")

    assert prefixed.post("/hub/api/ask", json={"question": "x"}).status_code == 401
    assert prefixed.post("/hub/api/ask", json={"question": "x"}, headers={"X-Hub-Token": TOKEN}).status_code == 200
    assert prefixed.post("/hub/api/ask", json={"question": "x"}, headers={"X-Hub-Token": TOKEN}).status_code == 429
    page = prefixed.get("/hub/")
    assert page.status_code == 200 and "content-security-policy" in page.headers
    assert len(llm_calls) == 1


def test_token_is_compared_in_constant_time(client, llm_calls, monkeypatch):
    seen = []
    real = app_module.hmac.compare_digest

    def spy(a, b):
        seen.append((a, b))
        return real(a, b)

    monkeypatch.setattr(app_module.hmac, "compare_digest", spy)
    app_module.configure_guard(token=TOKEN)

    assert ask(client, **{"X-Hub-Token": "guess"}).status_code == 401
    assert seen == [(b"guess", TOKEN.encode())]


class FakeClock:

    def __init__(self):
        self.now = 1000.0

    def __call__(self):
        return self.now


def test_sliding_window_limiter_counts_per_key_and_slides():
    clock = FakeClock()
    limiter = app_module.SlidingWindowLimiter(2, 60, clock=clock)

    assert limiter.hit("a") == 0
    clock.now += 10
    assert limiter.hit("a") == 0
    clock.now += 10
    assert limiter.hit("a") == 40                    # the hit at t=1000 leaves the window at t=1060
    assert limiter.hit("b") == 0                     # other clients are unaffected
    clock.now = 1060.0
    assert limiter.hit("a") == 0                     # the oldest hit expired
    assert limiter.hit("a") == 10                    # now t=1010 is the oldest: 1070 - 1060


def test_sliding_window_limiter_forgets_the_least_recently_seen_clients():
    limiter = app_module.SlidingWindowLimiter(1, 60, max_keys=3)

    for key in ("a", "b", "c", "d"):
        assert limiter.hit(key) == 0

    assert len(limiter) == 3
    assert limiter.hit("a") == 0                     # forgotten, so allowed again
    assert limiter.hit("d") > 0                      # still remembered


def test_sliding_window_limiter_is_thread_safe():
    limiter = app_module.SlidingWindowLimiter(50, 60)
    allowed = []
    barrier = threading.Barrier(10)

    def worker():
        barrier.wait()
        allowed.extend(limiter.hit("one client") == 0 for _ in range(20))

    threads = [threading.Thread(target=worker) for _ in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert len(allowed) == 200 and sum(allowed) == 50


def test_concurrency_cap_is_thread_safe():
    cap = app_module.ConcurrencyCap(5)
    got = []
    barrier = threading.Barrier(20)

    def worker():
        barrier.wait()
        got.append(cap.try_acquire())

    threads = [threading.Thread(target=worker) for _ in range(20)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert sum(got) == 5 and cap.active == 5


def test_python_app_py_listens_on_localhost_unless_in_a_container(monkeypatch):
    monkeypatch.setattr(app_module.os.path, "exists", lambda path: False)
    assert app_module.default_host() == "127.0.0.1"

    monkeypatch.setattr(app_module.os.path, "exists", lambda path: path == "/.dockerenv")
    assert app_module.default_host() == "0.0.0.0"


# ============================================================
# 9. Security headers, CSP and the pinned CDN files
# ============================================================

def page_and_csp(client):
    response = client.get("/")
    directives = {}
    for part in response.headers["content-security-policy"].split(";"):
        name, *sources = part.split()
        directives[name] = sources
    return response, directives


def test_page_sends_a_csp_with_a_fresh_nonce_for_its_one_inline_script(client):
    first, directives = page_and_csp(client)
    second, _ = page_and_csp(client)

    nonces = [s for s in directives["script-src"] if s.startswith("'nonce-")]
    assert len(nonces) == 1
    nonce = nonces[0][len("'nonce-"):-1]
    assert len(nonce) >= 16
    inline_scripts = re.findall(r"<script(?![^>]*\bsrc=)([^>]*)>", first.text)
    assert inline_scripts == [f' nonce="{nonce}"']
    assert nonce not in second.text                  # a new nonce per response

    assert "'unsafe-inline'" not in directives["script-src"] and "'unsafe-eval'" not in directives["script-src"]
    assert directives["default-src"] == ["'self'"]
    assert directives["connect-src"] == ["'self'"]
    assert directives["img-src"] == ["'self'", "data:"]
    assert directives["object-src"] == ["'none'"]
    assert directives["base-uri"] == ["'none'"]
    assert directives["frame-ancestors"] == ["'self'"]
    assert first.headers["x-frame-options"] == "SAMEORIGIN"


def test_every_response_gets_nosniff_and_no_referrer(client, llm_calls):
    app_module.configure_guard(token=TOKEN)

    for response in (client.get("/"), client.get("/healthz"), client.get("/static/js/script.js"),
                     client.get("/api/stats"), ask(client)):
        assert response.headers["x-content-type-options"] == "nosniff", response.url
        assert response.headers["referrer-policy"] == "no-referrer", response.url

    assert "content-security-policy" not in client.get("/healthz").headers


def external_assets(page):
    """(tag, url, attributes) of every <script src="https://..."> and stylesheet <link href="https://...">."""

    assets = []

    for tag, attributes in re.findall(r"<(script|link)\b([^>]*)>", page):
        url = re.search(r'\b(?:src|href)="(https://[^"]+)"', attributes)
        if url and (tag == "script" or 'rel="stylesheet"' in attributes):
            assets.append((tag, url.group(1), attributes))

    return assets


def test_cdn_files_are_pinned_and_checked_with_subresource_integrity(client):
    assets = external_assets(client.get("/").text)

    assert [url for tag, url, _ in assets if tag == "script"] == list(app_module.CDN_SCRIPTS)
    assert sorted(url.split("?")[0] for tag, url, _ in assets if tag == "link") == sorted(app_module.CDN_STYLES)

    for _, url, attributes in assets:
        if url.startswith("https://fonts.googleapis.com/"):
            continue                                 # per-browser CSS: no fixed bytes to hash
        assert re.search(r'\bintegrity="sha384-[A-Za-z0-9+/]{64}"', attributes), url
        assert 'crossorigin="anonymous"' in attributes, url
        assert re.search(r"(@|/)\d+\.\d+\.\d+/", url), f"not pinned to an exact version: {url}"


def test_csp_allows_exactly_the_pinned_cdn_files(client):
    _, directives = page_and_csp(client)

    assert [s for s in directives["script-src"] if s.startswith("https://")] == list(app_module.CDN_SCRIPTS)
    assert [s for s in directives["style-src"] if s.startswith("https://")] == list(app_module.CDN_STYLES)
    assert [s for s in directives["font-src"] if s.startswith("https://")] == list(app_module.CDN_FONTS)
    # a bare CDN host would allow every package on that CDN
    for source in directives["script-src"] + directives["style-src"]:
        if source.startswith("https://"):
            assert len(source.split("/")) > 3 and source.split("/")[3], source


def test_page_and_script_have_no_inline_event_handlers(client):
    # The CSP blocks onclick="..." attributes, so nothing may rely on them
    page = client.get("/").text
    script = (app_module.FRONTEND_DIR / "static" / "js" / "script.js").read_text(encoding="utf-8")

    assert not re.search(r"<[^>]*\son[a-z]+\s*=", page)
    assert not re.search(r"\son[a-z]+=[\"']", script)



def test_busy_refusals_do_not_consume_the_rate_limit_budget(client):
    """A request refused for lack of a slot never ran: it must not count (review of 2026-10-22)."""
    app_module.configure_guard(token="", rate_limit="2/minute", max_concurrent=1)
    guard = app_module.guard

    assert guard.slots.try_acquire()        # a long LLM request holds the only slot
    try:
        for _ in range(3):
            response = client.post("/api/explain", json={"chunk_id": "does-not-exist"})
            assert response.status_code == 429 and "LLM_MAX_CONCURRENT" in response.json()["error"]
    finally:
        guard.slots.release()

    # the budget of 2 per minute is untouched: two requests get through, the third is rate-limited
    codes = [client.post("/api/explain", json={"chunk_id": "does-not-exist"}).status_code for _ in range(3)]
    assert codes[:2] != [429, 429] and codes[2] == 429


# ---- feedback, insights, learning path, catalog, impact (2026-10-25) --------------

def test_feedback_is_recorded_validated_and_rate_limited(client, monkeypatch):
    monkeypatch.setattr(app_module, "FEEDBACK_LIMITER", app_module.SlidingWindowLimiter(2, 60))
    body = {"question": "Where is X?", "rating": "up", "intent": "locate", "evidence": "strong"}

    first = client.post("/api/feedback", json=body)
    assert first.status_code == 200 and first.json()["recorded"] is True and first.json()["up"] == 1

    assert client.post("/api/feedback", json={**body, "rating": "meh"}).status_code == 422
    assert client.post("/api/feedback", json={**body, "question": "x" * 1001}).status_code == 422
    assert client.post("/api/feedback", json=body).status_code == 200
    limited = client.post("/api/feedback", json=body)
    assert limited.status_code == 429 and "Retry-After" in limited.headers

    summary = client.get("/api/insights").json()
    assert summary["feedback"]["up"] == 2 and "latency" in summary and "tokens" in summary


def test_path_catalog_and_impact_go_through_rag_api(client, fake_pipeline):
    fake_pipeline.learning_path = lambda topic, repo: {"topic": topic, "steps": [], "repo": repo}
    fake_pipeline.api_catalog = lambda repo: {"count": 1, "endpoints": [{"method": "GET", "path": "/v5/posts"}]}
    fake_pipeline.impact_of = lambda file, start_line, repo: {"target": {"source": file, "start_line": start_line}, "risk": "low"}

    assert client.get("/api/path", params={"topic": "sms"}).json() == {"topic": "sms", "steps": [], "repo": None}
    assert client.get("/api/path", params={"topic": "x"}).status_code == 422          # too short
    assert client.get("/api/catalog").json()["count"] == 1
    impact = client.get("/api/impact", params={"file": "src/A.php", "start_line": 7}).json()
    assert impact == {"target": {"source": "src/A.php", "start_line": 7}, "risk": "low"}
    assert client.get("/api/impact", params={"file": "src/A.php", "start_line": 0}).status_code == 422


def test_impact_of_an_unknown_chunk_is_404(client, fake_pipeline):
    fake_pipeline.impact_of = raising(fake_pipeline.ChunkNotFoundError("No indexed chunk at x:1."))
    response = client.get("/api/impact", params={"file": "x", "start_line": 1})
    assert response.status_code == 404 and "No indexed chunk" in response.json()["error"]


def test_concept_endpoints_go_through_rag_api_and_validate_the_id(client, fake_pipeline):
    fake_pipeline.concept_outline = lambda repo: {"repo": "ushahidi", "concepts": [{"id": "reports"}], "briefings": 0}
    seen = []

    def concept_detail(concept_id, repo):
        seen.append(concept_id)
        if concept_id != "reports":
            raise fake_pipeline.ChunkNotFoundError(f"No concept {concept_id!r}.")
        return {"id": "reports", "briefing": None}

    fake_pipeline.concept_detail = concept_detail

    assert client.get("/api/concepts").json()["concepts"] == [{"id": "reports"}]
    assert client.get("/api/concepts/reports").json() == {"id": "reports", "briefing": None}
    assert client.get("/api/concepts/nope").status_code == 404
    assert client.get("/api/concepts/..%2Fetc").status_code == 404 and seen == ["reports", "nope"]


def test_scenario_endpoints_go_through_rag_api_and_validate_the_id(client, fake_pipeline):
    fake_pipeline.scenario_outline = lambda repo: {"repo": "ushahidi", "scenarios": [{"id": "web-report"}]}
    seen = []

    def scenario_detail(scenario_id, repo):
        seen.append(scenario_id)
        if scenario_id != "web-report":
            raise fake_pipeline.ChunkNotFoundError(f"No scenario {scenario_id!r}.")
        return {"id": "web-report", "versions": []}

    fake_pipeline.scenario_detail = scenario_detail

    assert client.get("/api/scenarios").json()["scenarios"] == [{"id": "web-report"}]
    assert client.get("/api/scenarios/web-report").json() == {"id": "web-report", "versions": []}
    assert client.get("/api/scenarios/nope").status_code == 404
    assert client.get("/api/scenarios/Bad_Id").status_code == 404 and seen == ["web-report", "nope"]


def test_code_map_and_example_endpoints_forward_and_validate(client, fake_pipeline):
    calls = []
    fake_pipeline.code_map = lambda repo: {"nodes": [], "edges": []}
    fake_pipeline.code_map_concept = lambda concept_id, repo: calls.append(("concept", concept_id)) or {"concept": concept_id}
    fake_pipeline.code_map_file = lambda path, repo: calls.append(("file", path)) or {"node": {"file": path}}
    fake_pipeline.code_map_search = lambda q, repo: {"results": [q]}
    fake_pipeline.catalog_example = lambda method, path, repo: calls.append(("example", method, path)) or {"curl": "curl"}

    assert client.get("/api/codemap").json() == {"nodes": [], "edges": []}
    assert client.get("/api/codemap/concept/reports").json() == {"concept": "reports"}
    assert client.get("/api/codemap/concept/Bad_Id").status_code == 404
    assert client.get("/api/codemap/file", params={"path": "src/A.php"}).json()["node"]["file"] == "src/A.php"
    assert client.get("/api/codemap/search", params={"q": "p"}).status_code == 422   # at least 2 characters
    assert client.get("/api/codemap/search", params={"q": "post"}).json() == {"results": ["post"]}
    assert client.get("/api/catalog/example", params={"method": "POST", "path": "/v5/posts"}).json() == {"curl": "curl"}
    assert client.get("/api/catalog/example", params={"method": "TRACE", "path": "/v5/posts"}).status_code == 422
    assert client.get("/api/catalog/example", params={"method": "ANY", "path": "/x"}).status_code == 200   # the catalog has ANY routes
    assert calls == [("concept", "reports"), ("file", "src/A.php"), ("example", "POST", "/v5/posts"), ("example", "ANY", "/x")]


def test_investigate_endpoint_validates_and_forwards(client, fake_pipeline, monkeypatch):
    import types
    seen = []
    fake = types.ModuleType("investigate")
    fake.run_investigation = lambda incident, model=None, use_ai=True: seen.append((incident, model, use_ai)) or {"mode": "rules", "report": "r"}
    monkeypatch.setitem(sys.modules, "investigate", fake)

    assert client.post("/api/investigate", json={"incident": "short"}).status_code == 422
    out = client.post("/api/investigate", json={"incident": "SMS reports from Twilio are arriving empty", "use_ai": False})
    assert out.status_code == 200 and out.json() == {"mode": "rules", "report": "r"}
    assert seen == [("SMS reports from Twilio are arriving empty", None, False)]
    # guarded like the other LLM endpoints
    assert "/api/investigate" in app_module.LLM_PATHS


def test_sourcegraph_falls_back_to_the_index_for_a_repository_it_lacks(client, fake_pipeline, monkeypatch):
    fake_pipeline.sourcegraph.search_question = lambda question, k, repo=None, rev=None: {
        "results": [], "unknown_repo": True, "query": "repo:^github\\.com/hotosm/drone\\-tm$ login", "warning": "x"}
    calls = []

    def search_index(question, repo, k):
        calls.append((question, repo, k))
        return {"results": [{"file": "src/backend/app/users/auth.py", "start_line": 47}], "engine": "index",
                "warning": None}

    monkeypatch.setitem(sys.modules, "local_search", types.SimpleNamespace(search_index=search_index))

    data = client.get("/api/sourcegraph", params={"q": "login", "k": 5, "repo": "drone_tm"}).json()

    assert calls == [("login", "drone_tm", 5)]
    assert data["engine"] == "index"
    assert data["results"][0]["file"] == "src/backend/app/users/auth.py"
    assert "does not index github.com/hotosm/drone-tm" in data["warning"]


def test_sourcegraph_results_or_other_misses_do_not_fall_back(client, fake_pipeline, monkeypatch):
    monkeypatch.setitem(sys.modules, "local_search",
                        types.SimpleNamespace(search_index=raising(AssertionError("must not run"))))

    fake_pipeline.sourcegraph.search_question = lambda question, k: {"results": [], "unknown_repo": False}
    assert client.get("/api/sourcegraph", params={"q": "nothing"}).json()["results"] == []

    fake_pipeline.sourcegraph.search_question = lambda question, k: {"results": [{"file": "a"}], "unknown_repo": True}
    assert client.get("/api/sourcegraph", params={"q": "x"}).json()["results"] == [{"file": "a"}]


def test_sourcegraph_timeout_with_nothing_found_falls_back_to_the_index(client, fake_pipeline, monkeypatch):
    fake_pipeline.sourcegraph.search_question = lambda question, k: {"results": [], "timed_out": True}
    monkeypatch.setitem(sys.modules, "local_search", types.SimpleNamespace(
        search_index=lambda question, repo, k: {"results": [{"file": "src/A.php"}], "engine": "index"}))

    data = client.get("/api/sourcegraph", params={"q": "login"}).json()

    assert data["engine"] == "index" and data["results"] == [{"file": "src/A.php"}]
    assert "timed out" in data["warning"]
