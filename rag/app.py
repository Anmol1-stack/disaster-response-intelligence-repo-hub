import threading
from contextlib import asynccontextmanager
from typing import Literal, Optional

from fastapi import FastAPI, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, Field, model_validator
import uvicorn

import config


FRONTEND_DIR = config.RAG_DIR / "frontend"

# Every repository name a request may ask for: the configured ones plus
# this literal, which rag_api turns into "no filter" (search everything)
ALL_REPOS = "all"

# Bounds for the request bodies. History: generator.HISTORY_TURNS is 6
# turns x 1,500 chars; the API accepts 2,000 chars per turn so a long
# assistant summary is cut by the generator, not rejected here.
HISTORY_MAX_TURNS = 6

HISTORY_TURN_CHARS = 2000

# Chunk ids are "0".."5697" (legacy Ushahidi rows) or "<repo>:<n>"
CHUNK_ID_CHARS = 100

# Search results per request (rag_api.SEARCH_MAX_K)
SEARCH_MAX_K = 30


# ============================================================
# 1. Start-up
# ============================================================

def warm_up():
    """
    Load the embedding model and open the vector DB in the background
    right after start, so the first user does not wait ~15 s for it.
    Silently skipped when the DB has not been built yet.
    """
    try:
        from retrieval import get_retriever
        get_retriever()
        print("Retriever warmed up: first request will be fast.")
    except Exception as error:
        print(f"Warm-up skipped: {error}")


@asynccontextmanager
async def lifespan(app):
    threading.Thread(target=warm_up, name="warm-up", daemon=True).start()
    yield


app = FastAPI(title="Disaster Response Intelligence Repo Hub", lifespan=lifespan)

# Mount static files (CSS, JS, Images)
app.mount("/static", StaticFiles(directory=FRONTEND_DIR / "static"), name="static")

# Setup templates
templates = Jinja2Templates(directory=FRONTEND_DIR / "templates")


# ============================================================
# 2. Request bodies (pydantic validates bounds -> 422)
# ============================================================

class HistoryTurn(BaseModel):
    """One earlier turn of the conversation, newest last in the list."""

    role: Literal["user", "assistant"]

    content: str = Field(min_length=1, max_length=HISTORY_TURN_CHARS)


class QuestionRequest(BaseModel):
    """
    POST /api/ask. `history` lets the model resolve "it"/"that" in a
    follow-up (answer@v2 prompt); `repo` limits retrieval to one indexed
    repository ("all" = every repository, omitted = config.DEFAULT_REPO,
    which measured better for Ushahidi questions); `model` picks one id
    from config.LLM_MODELS (omitted = the server default).
    """

    question: str = Field(min_length=1, max_length=1000)

    history: Optional[list[HistoryTurn]] = Field(default=None, max_length=HISTORY_MAX_TURNS)

    repo: Optional[str] = Field(default=None, max_length=100)

    model: Optional[str] = Field(default=None, max_length=100)


class ChunkRequest(BaseModel):
    """
    A chunk named by its index id, or by file + start_line (+ end_line)
    when the chunk came from somewhere else (a Sourcegraph hit, a
    selection). One of the two forms is required.
    """

    chunk_id: Optional[str] = Field(default=None, max_length=CHUNK_ID_CHARS)

    file: Optional[str] = Field(default=None, max_length=500)

    start_line: Optional[int] = Field(default=None, ge=1, le=10_000_000)

    end_line: Optional[int] = Field(default=None, ge=1, le=10_000_000)

    repo: Optional[str] = Field(default=None, max_length=100)

    model: Optional[str] = Field(default=None, max_length=100)

    @model_validator(mode="after")
    def chunk_id_or_file_and_line(self):

        if self.chunk_id not in (None, ""):

            return self

        if not self.file or self.start_line is None:

            raise ValueError("Give a chunk_id, or a file and start_line.")

        if self.end_line is not None and self.end_line < self.start_line:

            raise ValueError("end_line must not be before start_line.")

        return self

    def chunk_kwargs(self):
        """Keyword arguments for rag_api.explain_source / refactor_source."""

        return {
            "chunk_id": self.chunk_id or None,
            "file": self.file,
            "start_line": self.start_line,
            "end_line": self.end_line,
            "repo": self.repo,
            "model": self.model or None,
        }


class ExplainRequest(ChunkRequest):

    question: Optional[str] = Field(default=None, max_length=1000)


class RefactorRequest(ChunkRequest):

    goal: Optional[str] = Field(default=None, max_length=1000)


# ============================================================
# 3. Page and static assets
# ============================================================

def asset_version():
    """
    Changes whenever script.js or style.css changes. Used as ?v=... on
    their URLs so browsers never keep running an old cached copy.
    """
    static = FRONTEND_DIR / "static"
    return str(int(max(
        (static / "js" / "script.js").stat().st_mtime,
        (static / "css" / "style.css").stat().st_mtime,
    )))


# Make browsers re-check the page and static files on every load
@app.middleware("http")
async def no_stale_frontend(request: Request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={"asset_version": asset_version()},
    )


@app.get("/healthz")
def health():
    """Liveness check used by Docker. Reports whether the DB exists."""
    return {
        "status": "ok",
        "database_ready": (config.CHROMA_PATH / "chroma.sqlite3").exists(),
    }


# ============================================================
# 4. Error mapping (one place for every pipeline endpoint)
# ============================================================
# Each layer raises its own typed error; the API turns them into status
# codes the page can act on:
#   retrieval.DatabaseNotReadyError          -> 503 (build the DB first)
#   generator.GenerationError                -> 502 (LLM down / rate limited / no LLM configured)
#   sourcegraph.SourcegraphError             -> 502 (sourcegraph.com throttled or offline)
#   llm.UnknownModelError                    -> 422 (model id not in config.LLM_MODELS)
#   rag_api.ChunkNotFoundError               -> 404 (explain/refactor named an unknown chunk)
#   anything else                            -> 500
# The modules are imported lazily so the web UI starts before the model
# and database assets exist, and so unit tests can stub them.

def _error_class(module_name, class_name):
    """The error class of a pipeline module, or a never-raised placeholder when the module is missing."""

    try:

        module = __import__(module_name)

        return getattr(module, class_name)

    except Exception:

        return type(f"Missing{class_name}", (BaseException,), {})


def error_json(status_code, message):

    return JSONResponse(status_code=status_code, content={"error": str(message)})


def run_pipeline(call):
    """
    Run one pipeline function and turn its failures into HTTP errors.
    The pipeline modules are imported lazily so the web UI can start
    before the model and database assets have been provisioned.
    """

    DatabaseNotReadyError = _error_class("retrieval", "DatabaseNotReadyError")
    GenerationError = _error_class("generator", "GenerationError")
    SourcegraphError = _error_class("sourcegraph", "SourcegraphError")
    UnknownModelError = _error_class("llm", "UnknownModelError")
    ChunkNotFoundError = _error_class("rag_api", "ChunkNotFoundError")

    try:
        return call()

    except DatabaseNotReadyError as error:
        return error_json(503, error)

    except UnknownModelError as error:
        return error_json(422, error)

    except ChunkNotFoundError as error:
        return error_json(404, error)

    except (GenerationError, SourcegraphError) as error:
        return error_json(502, error)

    except Exception as error:
        print(f"Error running RAG pipeline: {error!r}")
        return error_json(500, f"Error running RAG pipeline: {error}")


def repo_choices():
    """Repository names a request may pass: the configured ones and "all"."""

    return list(getattr(config, "REPOS", {}).keys()) + [ALL_REPOS]


def invalid_repo(repo):
    """A 422 response when `repo` names nothing configured, else None."""

    if repo in (None, "") or repo in repo_choices():

        return None

    return error_json(422, f"Unknown repository {repo!r}. Choose one of: {', '.join(repo_choices())}.")


# ============================================================
# 5. API
# ============================================================
# Plain "def" (not "async def") endpoints run in a worker thread, so the
# slow embedding + LLM work does not freeze the server for other users.

@app.post("/api/ask")
def ask_question(req: QuestionRequest):
    """
    RAG answer with evidence. Response keys: answer (simple, technical,
    diagram_code, citations), sources (with id, repo, why), llm_used,
    llm_model, prompt_version, retrieval_query, warning, timings.
    """
    from rag_api import get_rag_answer

    bad_repo = invalid_repo(req.repo)

    if bad_repo is not None:

        return bad_repo

    history = [turn.model_dump() for turn in req.history] if req.history else None

    return run_pipeline(lambda: get_rag_answer(
        req.question, history=history, repo=req.repo or None, model=req.model or None,
    ))


def search_with_why(query, k, repo):
    """
    rag_api.search_code, with every hit carrying the "why this result"
    breakdown that /api/ask puts on its evidence (rag_api.sources_with_why:
    score terms + semantic / hybrid / final rank). No LLM runs here, so
    final == hybrid and reranked_by_llm is False.
    """

    import rag_api

    k = max(1, min(int(k), rag_api.SEARCH_MAX_K))

    repo = rag_api.effective_repo(repo)

    retrieval = rag_api.retriever_search(query, use_llm=False, repo=repo)

    return {
        "query": query,
        "repo": repo or rag_api.ALL_REPOS,
        "results": rag_api.sources_with_why(retrieval, k),
        "timings": retrieval["timings"],
    }


@app.get("/api/search")
def search(
    q: str = Query(min_length=1, max_length=500),
    k: int = Query(default=10, ge=1, le=SEARCH_MAX_K),
    repo: Optional[str] = Query(default=None, max_length=100),
    why: bool = Query(default=False),
):
    """
    Instant code search: hybrid retrieval only, no LLM. `repo` as for
    /api/ask. `why=true` adds the score breakdown and ranks to each result
    (the Code Search tab's "Why this result" panel).
    """
    import rag_api

    bad_repo = invalid_repo(repo)

    if bad_repo is not None:

        return bad_repo

    if why:

        return run_pipeline(lambda: search_with_why(q, k, repo or None))

    return run_pipeline(lambda: rag_api.search_code(q, k, repo=repo or None))


@app.get("/api/sourcegraph")
def sourcegraph_search(
    q: str = Query(min_length=1, max_length=500),
    k: int = Query(default=10, ge=1, le=SEARCH_MAX_K),
):
    """
    Exact keyword / symbol / path search on the configured Sourcegraph
    instance (sourcegraph.com by default, pinned to the indexed commit).
    Needs no vector database: the question is turned into Sourcegraph
    queries by sourcegraph.formulate_query and the first query with hits
    wins. A throttled or offline instance answers 502 with the reason.
    """
    from sourcegraph import search_question

    return run_pipeline(lambda: search_question(q, k))


@app.post("/api/explain")
def explain(req: ExplainRequest):
    """
    LLM explanation of one chunk (by chunk_id, or file + start_line).
    Returns chunk, explanation (Markdown), prompt_version, llm_model, timings.
    """
    from rag_api import explain_source

    bad_repo = invalid_repo(req.repo)

    if bad_repo is not None:

        return bad_repo

    return run_pipeline(lambda: explain_source(question=req.question or None, **req.chunk_kwargs()))


@app.post("/api/refactor")
def refactor(req: RefactorRequest):
    """
    One small refactor proposal for a chunk as a unified diff.
    Returns chunk, diff, rationale, prompt_version, llm_model, timings.
    """
    from rag_api import refactor_source

    bad_repo = invalid_repo(req.repo)

    if bad_repo is not None:

        return bad_repo

    return run_pipeline(lambda: refactor_source(goal=req.goal or None, **req.chunk_kwargs()))


def with_ui_settings(stats):
    """
    Thin adapter over rag_api.get_stats: the page also needs the reranker
    window (so its labels say "top 25", not a hardcoded number) and which
    Sourcegraph instance / repository the Code Search panel talks to.
    """

    if not isinstance(stats, dict):

        return stats

    stats.setdefault("rerank_top_k", config.RERANK_TOP_K)

    stats.setdefault("sourcegraph", {
        "url": config.SOURCEGRAPH_URL,
        "repo": config.SOURCEGRAPH_REPO,
        "rev": config.SOURCEGRAPH_REV,
    })

    return stats


@app.get("/api/stats")
def stats():
    """Index size per repository, pinned commits, models, prompt versions, whether the LLM is configured."""
    from rag_api import get_stats

    return run_pipeline(lambda: with_ui_settings(get_stats()))


if __name__ == "__main__":
    print("Starting server on http://localhost:8000")
    uvicorn.run(app, host="0.0.0.0", port=8000)
