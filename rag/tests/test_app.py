import sys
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


def test_page_has_the_repo_model_and_sourcegraph_controls(client):
    page = client.get("/").text

    for element_id in ("askRepo", "askModel", "codeSearchRepo", "sourcegraphPanel", "sourcegraphToggle", "statStore"):
        assert f'id="{element_id}"' in page, element_id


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
        "timings": {"retrieval_ms": 12},
    }
    # the default repository is filled in and the LLM reranker stays off
    assert why_pipeline.calls == [
        ("retriever_search", "map pin", {"use_llm": False, "repo": "ushahidi"}),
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
