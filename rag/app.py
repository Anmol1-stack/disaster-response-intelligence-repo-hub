import hmac
import json
import math
import os
import re
import secrets
import threading
import time
from collections import OrderedDict, deque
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
# 1b. Guarding the endpoints that spend LLM tokens
# ============================================================
# POST /api/ask, /api/explain and /api/refactor call Groq with the
# operator's keys, and each holds a worker thread for the whole LLM call.
# Three in-memory guards (per process), checked before any work is done:
#
#   HUB_ACCESS_TOKEN    optional shared token. Unset (the default, local
#                       use): nothing changes. Set: those endpoints answer
#                       401 unless the request carries the header
#                       "X-Hub-Token: <token>" (constant-time compare).
#                       Use an ASCII value, e.g. `openssl rand -hex 32`.
#   HUB_ACCESS_SCOPE    "llm" (default): the token guards the three LLM
#                       endpoints; "api": every /api/* endpoint. The page,
#                       /static and /healthz never need it.
#   LLM_RATE_LIMIT      LLM requests per client IP in a sliding window:
#                       "20/minute" by default; "5/second", "100/hour",
#                       "30/10m" also work; "0" or "off" = no limit.
#                       Over the limit -> 429 with Retry-After.
#   LLM_MAX_CONCURRENT  LLM requests running at once over all clients:
#                       4 by default, "0" = no cap. A fifth -> 429 with
#                       Retry-After, so slow LLM calls can never take every
#                       worker thread from search and stats.
#
# Search, Sourcegraph, stats and /healthz are never rate limited. The
# client is request.client.host: behind a reverse proxy that is the
# proxy, unless uvicorn trusts it (FORWARDED_ALLOW_IPS=<proxy ip>), which
# makes uvicorn take the client from X-Forwarded-For (deploy/README.md).
# The settings are read from config.py when it defines them, else from
# the environment (config.py has already loaded the project's .env).

LLM_PATHS = frozenset({"/api/ask", "/api/explain", "/api/refactor", "/api/investigate"})

TOKEN_HEADER = "X-Hub-Token"

DEFAULT_LLM_RATE_LIMIT = "20/minute"

DEFAULT_LLM_MAX_CONCURRENT = 4

# Retry-After when every LLM slot is busy (an answer takes a few seconds)
BUSY_RETRY_AFTER_SECONDS = 5

# Distinct client addresses remembered by the rate limiter; the least
# recently seen is forgotten first, so memory stays bounded
RATE_LIMIT_MAX_CLIENTS = 10_000

RATE_UNITS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
}

RATE_PATTERN = re.compile(r"^(\d+)\s*(?:/|per)\s*(\d*)\s*([a-z]+)$")

RATE_OFF = {"0", "off", "none", "no", "false", "unlimited"}


def setting(name, default=""):
    """A setting from config.py when it defines `name`, else from the environment; blank = `default`."""

    value = getattr(config, name, None)

    if value is None:

        value = os.environ.get(name, "")

    return str(value).strip() or default


def parse_rate_limit(text):
    """
    "20/minute" -> (20, 60.0), "30/10m" -> (30, 600.0); "0" / "off" -> None
    (no limit). Anything else raises ValueError.
    """

    value = str(text).strip().lower()

    if value in RATE_OFF:

        return None

    match = RATE_PATTERN.match(value)

    if not match or match.group(3) not in RATE_UNITS or int(match.group(1)) < 1:

        raise ValueError(f"LLM_RATE_LIMIT must look like '20/minute', '5/second' or 'off' (got {text!r})")

    window = int(match.group(2) or "1") * RATE_UNITS[match.group(3)]

    if window < 1:

        raise ValueError(f"LLM_RATE_LIMIT needs a window of at least one second (got {text!r})")

    return int(match.group(1)), float(window)


class SlidingWindowLimiter:
    """
    At most `limit` hits per key in any `window` seconds. Every hit time is
    kept (at most `limit` per key), so there is no burst at a window edge.
    Thread-safe; remembers at most `max_keys` keys (least recently seen
    forgotten first).
    """

    def __init__(self, limit, window, max_keys=RATE_LIMIT_MAX_CLIENTS, clock=time.monotonic):

        self.limit = limit

        self.window = window

        self.max_keys = max_keys

        self.clock = clock

        self._hits = OrderedDict()

        self._lock = threading.Lock()

    def hit(self, key):
        """Count one request for `key`: 0 when allowed, else the whole seconds until one would be."""

        now = self.clock()

        with self._lock:

            hits = self._hits.get(key)

            if hits is None:

                hits = self._hits[key] = deque()

            else:

                self._hits.move_to_end(key)

            while hits and hits[0] <= now - self.window:

                hits.popleft()

            if len(hits) >= self.limit:

                return max(1, math.ceil(hits[0] + self.window - now))

            hits.append(now)

            while len(self._hits) > self.max_keys:

                self._hits.popitem(last=False)

            return 0

    def __len__(self):

        with self._lock:

            return len(self._hits)


class ConcurrencyCap:
    """At most `limit` holders at a time (0 = unlimited). Thread-safe, never blocks."""

    def __init__(self, limit):

        self.limit = limit

        self.active = 0

        self._lock = threading.Lock()

    def try_acquire(self):

        with self._lock:

            if self.limit and self.active >= self.limit:

                return False

            self.active += 1

            return True

    def release(self):

        with self._lock:

            self.active = max(0, self.active - 1)


class Guard:
    """The access token, rate limiter and concurrency cap in force (built by configure_guard)."""

    def __init__(self, token, scope, rate_text, limiter, slots):

        self.token = token

        self.scope = scope

        self.rate_text = rate_text

        self.limiter = limiter

        self.slots = slots

    def needs_token(self, path):

        if not self.token:

            return False

        return path in LLM_PATHS or (self.scope == "api" and path.startswith("/api/"))

    def token_ok(self, provided):

        if not self.token:

            return True

        if not provided:

            return False

        return hmac.compare_digest(provided.encode("utf-8"), self.token.encode("utf-8"))


guard = None


def configure_guard(token=None, scope=None, rate_limit=None, max_concurrent=None):
    """
    (Re)build the module's guard. Each argument left as None is read from
    config.py / the environment (see the table above). A malformed value is
    reported and replaced by its default, so a typo never stops the server.
    Also resets the limiter and the slot count (tests use that).
    """

    global guard

    token = setting("HUB_ACCESS_TOKEN") if token is None else str(token).strip()

    scope = (setting("HUB_ACCESS_SCOPE", "llm") if scope is None else str(scope)).strip().lower()

    if scope not in ("llm", "api"):

        print(f"HUB_ACCESS_SCOPE must be 'llm' or 'api' (got {scope!r}); using 'llm'.")

        scope = "llm"

    rate_text = setting("LLM_RATE_LIMIT", DEFAULT_LLM_RATE_LIMIT) if rate_limit is None else str(rate_limit).strip()

    try:

        rate = parse_rate_limit(rate_text)

    except ValueError as error:

        print(f"{error}; using {DEFAULT_LLM_RATE_LIMIT}.")

        rate_text = DEFAULT_LLM_RATE_LIMIT

        rate = parse_rate_limit(rate_text)

    if max_concurrent is None:

        max_concurrent = setting("LLM_MAX_CONCURRENT", str(DEFAULT_LLM_MAX_CONCURRENT))

    try:

        slots = int(str(max_concurrent).strip())

        if slots < 0:

            raise ValueError

    except ValueError:

        print(f"LLM_MAX_CONCURRENT must be a whole number >= 0 (got {max_concurrent!r}); using {DEFAULT_LLM_MAX_CONCURRENT}.")

        slots = DEFAULT_LLM_MAX_CONCURRENT

    guard = Guard(
        token=token,
        scope=scope,
        rate_text=rate_text if rate else "off",
        limiter=SlidingWindowLimiter(*rate) if rate else None,
        slots=ConcurrencyCap(slots),
    )

    return guard


configure_guard()


def client_address(request):
    """The rate-limit key: the client's IP as uvicorn reports it."""

    return request.client.host if request.client else "unknown"


def route_path(request):
    """
    The path the router matches: scope["path"] without the root_path that a
    proxy prefix adds (uvicorn --root-path /hub), by the same rule as
    Starlette's router. Matching request.url.path instead would let
    /hub/api/ask reach the endpoint unguarded. Call it before call_next:
    routing into a Mount changes the scope's root_path in place.
    """

    path = request.scope.get("path", "")

    root = request.scope.get("root_path") or ""

    if root and path.startswith(root) and (len(path) == len(root) or path[len(root)] == "/"):

        return path[len(root):] or "/"

    return path


@app.middleware("http")
async def guard_llm_endpoints(request: Request, call_next):
    """
    401 / 429 before any work starts. Runs in the event loop, so a
    rejected request never takes a worker thread; an accepted LLM request
    holds one of the LLM_MAX_CONCURRENT slots until its response is ready.
    """

    path = route_path(request)

    if guard.needs_token(path) and not guard.token_ok(request.headers.get(TOKEN_HEADER)):

        what = "its API" if guard.scope == "api" else "the LLM features"

        problem = "was not accepted" if request.headers.get(TOKEN_HEADER) else "is required"

        return error_json(
            401,
            f"An access token {problem}: this hub protects {what} with HUB_ACCESS_TOKEN. "
            f"Send the token in the {TOKEN_HEADER} header (the web page asks for it once).",
            headers={"WWW-Authenticate": f'{TOKEN_HEADER} realm="drih"'},
        )

    if path not in LLM_PATHS or request.method != "POST":

        return await call_next(request)

    # The slot first: a request refused as "busy" never ran, so it must not
    # use up the client's per-minute budget (review of 2026-10-22)
    if not guard.slots.try_acquire():

        return error_json(
            429,
            f"The server is already running {guard.slots.limit} LLM request{'' if guard.slots.limit == 1 else 's'} "
            "(LLM_MAX_CONCURRENT). "
            f"Try again in {BUSY_RETRY_AFTER_SECONDS} s.",
            headers={"Retry-After": str(BUSY_RETRY_AFTER_SECONDS)},
        )

    if guard.limiter is not None:

        retry_after = guard.limiter.hit(client_address(request))

        if retry_after:

            guard.slots.release()

            return error_json(
                429,
                f"Too many LLM requests from this address: the limit is {guard.rate_text} per client "
                f"(LLM_RATE_LIMIT). Try again in {retry_after} s.",
                headers={"Retry-After": str(retry_after)},
            )

    try:

        return await call_next(request)

    finally:

        guard.slots.release()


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
    follow-up (the conversation block of the answer@v3 prompt); `repo`
    limits retrieval to one indexed repository ("all" = every repository,
    omitted = config.DEFAULT_REPO, which measured better for Ushahidi
    questions); `model` picks one id from config.LLM_MODELS (omitted = the
    server default).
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
    # before call_next: a Mount (/static) rewrites the scope's root_path in place
    path = route_path(request)
    response = await call_next(request)
    if path == "/" or path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-cache"
    return response


# The page's third-party files, pinned to exact versions. index.html loads
# each with Subresource Integrity (integrity="sha384-..." computed from
# the file's bytes), and the Content-Security-Policy below allows exactly
# these URLs: a source with a path matches that file only, so a script
# from any other package on the same CDN is refused even if one were
# injected. tests/test_app.py fails when the page and these lists differ.
CDN_SCRIPTS = (
    "https://cdn.jsdelivr.net/npm/marked@15.0.12/marked.min.js",
    "https://cdn.jsdelivr.net/npm/dompurify@3.4.17/dist/purify.min.js",
    "https://cdn.jsdelivr.net/npm/mermaid@11.17.2/dist/mermaid.min.js",
    "https://cdnjs.cloudflare.com/ajax/libs/highlight.js/11.11.1/highlight.min.js",
)

CDN_STYLES = (
    "https://cdn.jsdelivr.net/npm/@phosphor-icons/web@2.1.2/src/regular/style.css",
    "https://cdn.jsdelivr.net/npm/@phosphor-icons/web@2.1.2/src/fill/style.css",
    # Google Fonts answers each browser with different CSS, so this one
    # stylesheet cannot carry an integrity hash (CSS cannot run scripts)
    "https://fonts.googleapis.com/css2",
)

CDN_FONTS = (
    # the Phosphor stylesheets load their font files from their own folder
    "https://cdn.jsdelivr.net/npm/@phosphor-icons/web@2.1.2/src/regular/",
    "https://cdn.jsdelivr.net/npm/@phosphor-icons/web@2.1.2/src/fill/",
    "https://fonts.gstatic.com",
)


def content_security_policy(nonce):
    """
    CSP of the page. Scripts: this server, the pinned CDN files and the one
    inline script carrying this response's nonce (the theme switch that
    must run before the first paint); inline event handlers (onclick=...)
    are blocked, script.js attaches every handler itself. Styles keep
    'unsafe-inline': the page and Mermaid's SVG diagrams use style
    attributes and <style> elements, which cannot run code. Data goes only
    to this server (connect-src). frame-ancestors is 'self', not 'none':
    no other site may frame the page (clickjacking), but
    scripts/ui_check.py frames it at 390 px from a page of this server,
    because headless Firefox will not open a window narrower than 500 px.
    """

    return "; ".join([
        "default-src 'self'",
        " ".join(["script-src 'self'", f"'nonce-{nonce}'", *CDN_SCRIPTS]),
        " ".join(["style-src 'self' 'unsafe-inline'", *CDN_STYLES]),
        " ".join(["font-src 'self'", *CDN_FONTS]),
        "img-src 'self' data:",
        "connect-src 'self'",
        "object-src 'none'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'self'",
    ])


@app.middleware("http")
async def security_headers(request: Request, call_next):
    """
    Every response: no MIME sniffing, no Referer to other sites (the GitHub
    and Sourcegraph links, the CDNs). The page also gets its CSP, with a
    fresh nonce per response that read_root puts on the inline script.
    """

    page = route_path(request) == "/"

    if page:

        request.state.csp_nonce = secrets.token_urlsafe(16)

    response = await call_next(request)

    response.headers["X-Content-Type-Options"] = "nosniff"

    response.headers["Referrer-Policy"] = "no-referrer"

    if page:

        response.headers["Content-Security-Policy"] = content_security_policy(request.state.csp_nonce)

        response.headers["X-Frame-Options"] = "SAMEORIGIN"   # frame-ancestors for old browsers

    return response


@app.get("/", response_class=HTMLResponse)
async def read_root(request: Request):
    return templates.TemplateResponse(
        request=request,
        name="index.html",
        context={
            "asset_version": asset_version(),
            # set by security_headers, which sends the matching CSP header
            "csp_nonce": getattr(request.state, "csp_nonce", ""),
            # <body data-hidden="..."> hides those features with CSS before any script runs (config.UI_HIDDEN_FEATURES)
            "hidden_features": " ".join(config.UI_HIDDEN_FEATURES),
        },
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
#   llm.UnknownModelError                    -> 422 (model id not in config.LLM_MODELS; also its
#                                                subclass llm.ModelNotAllowedError: a configured model
#                                                this call cannot use, e.g. the local model for refactor)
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


def error_json(status_code, message, headers=None):

    return JSONResponse(status_code=status_code, content={"error": str(message)}, headers=headers)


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
# The three LLM endpoints are capped by guard_llm_endpoints (section 1b):
# at most LLM_MAX_CONCURRENT of those threads at a time.

@app.post("/api/ask")
def ask_question(req: QuestionRequest):
    """
    RAG answer with evidence. Response keys: answer (simple, technical,
    diagram_code, citations), sources (with id, repo, why and in_prompt:
    the model read that chunk as SOURCE n), llm_used, llm_provider,
    llm_model, prompt_version, retrieval_query (the question itself),
    retrieval_context (the previous question added to a follow-up's search
    embedding, or null), warning, repo, timings.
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

    import intent as intent_routing

    detected = intent_routing.detect_intent(query)

    retrieval = rag_api.retriever_search(query, use_llm=False, repo=repo, intent=detected["intent"])

    return {
        "query": query,
        "repo": repo or rag_api.ALL_REPOS,
        "results": rag_api.sources_with_why(retrieval, k),
        "intent": detected,
        "evidence": rag_api.assess_evidence(retrieval),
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


def sourcegraph_target(repo):
    """
    (repository name, revision) Sourcegraph searches for `repo`: the
    configured SOURCEGRAPH_REPO / SOURCEGRAPH_REV for the default repository
    (None too), else the repository's GitHub name ("github.com/hotosm/
    tasking-manager") at its pinned commit.
    """

    repo = (repo or "").strip()

    if repo in ("", config.DEFAULT_REPO, ALL_REPOS):

        return None, None

    info = config.REPOS.get(repo) or {}

    name = re.sub(r"^https?://", "", str(info.get("url") or "")).rstrip("/").removesuffix(".git")

    commit = str(info.get("commit") or "")

    return (name or None), (commit if commit and commit != "HEAD" else None)


@app.get("/api/sourcegraph")
def sourcegraph_search(
    q: str = Query(min_length=1, max_length=500),
    k: int = Query(default=10, ge=1, le=SEARCH_MAX_K),
    repo: Optional[str] = Query(default=None, max_length=100),
):
    """
    Exact keyword / symbol / path search on the configured Sourcegraph
    instance (sourcegraph.com by default, pinned to the indexed commit).
    Needs no vector database: the question is turned into Sourcegraph
    queries by sourcegraph.formulate_query and the first query with hits
    wins. A throttled or offline instance answers 502 with the reason.
    `repo` picks another indexed repository (its GitHub name at its pinned
    commit); omitted = the default repository.
    """
    from sourcegraph import search_question

    bad_repo = invalid_repo(repo)

    if bad_repo is not None:

        return bad_repo

    name, rev = sourcegraph_target(repo)

    def run():

        # the default repository keeps the plain call (the configured SOURCEGRAPH_REPO / SOURCEGRAPH_REV apply)
        result = search_question(q, k, repo=name, rev=rev) if name else search_question(q, k)

        if result.get("results") or not (result.get("unknown_repo") or result.get("timed_out")):

            return result

        # sourcegraph.com does not index this repository (Drone / Field TM, this private one) or timed out:
        # the same exact-text search over the hub's own indexed chunks
        from local_search import search_index

        fallback = search_index(q, (repo or "").strip() or config.DEFAULT_REPO, k)

        if result.get("unknown_repo"):

            fallback["warning"] = (f"sourcegraph.com does not index {name or 'this repository'}, so this exact-text "
                                   "search ran over the hub's own index of it (the same files Ask searches).")

        else:

            fallback["warning"] = ("sourcegraph.com timed out on this search, so it ran over the hub's own index "
                                   "instead (the same files Ask searches).")

        return fallback

    return run_pipeline(run)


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

    # the page shows the repository picker only when the switch is on and there is a choice
    stats.setdefault("repo_picker", bool(config.UI_REPO_PICKER) and len(config.visible_repos()) > 1)

    # features the page hides (the browser check reads this to skip them)
    stats.setdefault("hidden_features", list(config.UI_HIDDEN_FEATURES))

    stats.setdefault("sourcegraph", {
        "url": config.SOURCEGRAPH_URL,
        "repo": config.SOURCEGRAPH_REPO,
        "rev": config.SOURCEGRAPH_REV,
    })

    return stats


@app.get("/api/catalog")
def catalog(repo: Optional[str] = Query(default=None, max_length=100)):
    """
    The API catalog: every HTTP endpoint the indexed code base declares
    (method, path, middleware) -> controller -> method -> handler lines,
    read from its route files (api_catalog.py). No LLM; built once.
    """
    import rag_api

    return run_pipeline(lambda: rag_api.api_catalog(repo))


@app.get("/api/impact")
def impact(
    file: str = Query(min_length=1, max_length=500),
    start_line: int = Query(default=1, ge=1),
    repo: Optional[str] = Query(default=None, max_length=100),
):
    """
    Impact analysis of the indexed chunk at file:start_line: callers (certain /
    likely / possible), API endpoints that reach it, test files that name it,
    the file's git history and a rule-of-thumb risk level. No LLM.
    """
    import rag_api

    return run_pipeline(lambda: rag_api.impact_of(file, start_line, repo))


@app.get("/api/history")
def history(file: str = Query(min_length=1, max_length=500), repo: Optional[str] = Query(default=None, max_length=100)):
    """Commit count, first / last change, top contributors and recent commits of one indexed file."""
    import rag_api

    return run_pipeline(lambda: {"file": file, "history": rag_api.file_history(file, repo)})


# Feedback is not an LLM call, but it writes to the server's disk: its own limit per client
FEEDBACK_LIMITER = SlidingWindowLimiter(30, 60)


class FeedbackRequest(BaseModel):
    """A thumbs up / down on one answer, with what the page knew about it."""

    question: str = Field(min_length=1, max_length=1000)
    rating: Literal["up", "down"]
    intent: Optional[str] = Field(default=None, max_length=40)
    evidence: Optional[str] = Field(default=None, max_length=40)
    model: Optional[str] = Field(default=None, max_length=100)
    prompt_version: Optional[str] = Field(default=None, max_length=40)
    cached: Optional[bool] = None
    comment: Optional[str] = Field(default=None, max_length=500)


@app.post("/api/feedback")
def feedback(req: FeedbackRequest, request: Request):
    """Record a thumbs up / down on an answer (Insights page; no IP address is stored)."""
    import insights

    retry_after = FEEDBACK_LIMITER.hit(client_address(request))

    if retry_after:

        return error_json(429, f"Too much feedback from this address; try again in {retry_after} s.",
                          headers={"Retry-After": str(retry_after)})

    entry = insights.record_feedback(req.model_dump())

    totals = insights.summary()["feedback"]

    return {"recorded": True, "at": entry["at"], "up": totals["up"], "down": totals["down"]}


@app.get("/api/insights")
def insights_summary():
    """Built-in observability: questions, refusals, cache hits, latency per stage, tokens per model, feedback."""
    import insights

    return insights.summary()


@app.get("/api/path")
def path(topic: str = Query(min_length=2, max_length=300), repo: Optional[str] = Query(default=None, max_length=100)):
    """Learning path: an ordered reading list of files for a topic (overview -> entry points -> logic -> data). No LLM."""
    import rag_api

    return run_pipeline(lambda: rag_api.learning_path(topic, repo))


class IncidentRequest(BaseModel):
    """An incident described in plain words for the Investigate tab."""

    incident: str = Field(min_length=10, max_length=1500)
    use_ai: bool = True
    model: Optional[str] = Field(default=None, max_length=100)
    repo: Optional[str] = Field(default=None, max_length=100)


@app.post("/api/investigate")
def investigate(req: IncidentRequest):
    """
    Incident investigation: a rule-based trace (always) and, with use_ai, a
    crew of four AI agents (finder, tracer, checker, writer) over the hub's
    tools. Returns the report, per-agent steps, evidence cards, endpoints,
    token usage and timings. Guarded like the other LLM endpoints. `repo`
    as for /api/ask (the agents' tools then search that repository).
    """
    import investigate as investigation

    bad_repo = invalid_repo(req.repo)

    if bad_repo is not None:

        return bad_repo

    options = {"model": req.model or None, "use_ai": req.use_ai}

    if req.repo:   # omitted = the default repository, exactly as before the picker existed

        options["repo"] = req.repo

    return run_pipeline(lambda: investigation.run_investigation(req.incident, **options))


@app.get("/api/concepts")
def concepts_outline(repo: Optional[str] = Query(default=None, max_length=100)):
    """The concept map: concepts, sub-concepts, taglines and counts, joined with the index. No LLM."""
    import rag_api

    return run_pipeline(lambda: rag_api.concept_outline(repo))


@app.get("/api/concepts/{concept_id}")
def concept(concept_id: str, repo: Optional[str] = Query(default=None, max_length=100)):
    """One concept: its briefing (written once, served from a file), key code, docs and sub-concepts. No LLM."""
    import rag_api

    if not re.fullmatch(r"[a-z0-9-]{1,40}", concept_id):

        return error_json(404, f"No concept {concept_id!r}.")

    return run_pipeline(lambda: rag_api.concept_detail(concept_id, repo))


@app.get("/api/scenarios")
def scenarios_outline(repo: Optional[str] = Query(default=None, max_length=100)):
    """The scenario walkthroughs: real disaster-response stories followed through the code. No LLM."""
    import rag_api

    return run_pipeline(lambda: rag_api.scenario_outline(repo))


@app.get("/api/scenarios/{scenario_id}")
def scenario(scenario_id: str, repo: Optional[str] = Query(default=None, max_length=100)):
    """One scenario, every step with its exact lines, route declaration and (V3 vs V5) comparison. No LLM."""
    import rag_api

    if not re.fullmatch(r"[a-z0-9-]{1,60}", scenario_id):

        return error_json(404, f"No scenario {scenario_id!r}.")

    return run_pipeline(lambda: rag_api.scenario_detail(scenario_id, repo))


@app.get("/api/codemap")
def codemap(repo: Optional[str] = Query(default=None, max_length=100)):
    """Code map, first view: the concepts and how many file dependencies run between them. No LLM."""
    import rag_api

    return run_pipeline(lambda: rag_api.code_map(repo))


@app.get("/api/codemap/concept/{concept_id}")
def codemap_concept(concept_id: str, repo: Optional[str] = Query(default=None, max_length=100)):
    """One concept's most connected classes, by role, and the links among them. No LLM."""
    import rag_api

    if not re.fullmatch(r"[a-z0-9-]{1,40}", concept_id):

        return error_json(404, f"No concept {concept_id!r}.")

    return run_pipeline(lambda: rag_api.code_map_concept(concept_id, repo))


@app.get("/api/codemap/file")
def codemap_file(path: str = Query(min_length=1, max_length=500), repo: Optional[str] = Query(default=None, max_length=100)):
    """One PHP file: who uses it, what it uses, and the blast radius of changing it. No LLM."""
    import rag_api

    return run_pipeline(lambda: rag_api.code_map_file(path, repo))


@app.get("/api/codemap/search")
def codemap_search(q: str = Query(min_length=2, max_length=100), repo: Optional[str] = Query(default=None, max_length=100)):
    """Classes and files whose name or path contains q, for the code map's search box. No LLM."""
    import rag_api

    return run_pipeline(lambda: rag_api.code_map_search(q, repo))


@app.get("/api/catalog/example")
def catalog_example(
    method: Literal["GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS", "ANY"],
    path: str = Query(min_length=1, max_length=300),
    repo: Optional[str] = Query(default=None, max_length=100),
):
    """
    Example request for one catalog endpoint: its form request's rules, a body
    from Ushahidi's own tests (or generated from the rules), cURL, and the
    status codes the tests expect. No LLM.
    """
    import rag_api

    return run_pipeline(lambda: rag_api.catalog_example(method, path, repo))


@app.get("/api/stats")
def stats():
    """Index size per repository, pinned commits, models, prompt versions, whether the LLM is configured."""
    from rag_api import get_stats

    return run_pipeline(lambda: with_ui_settings(get_stats()))


@app.get("/api/repos")
def repos():
    """
    The indexed repositories for the page's repository picker and Repository
    tab: name, label, URL, pinned commit, languages, chunk count, hidden
    flag and the hand-written "about" data (data/about_<repo>.json). No LLM.
    """
    from rag_api import repositories

    return run_pipeline(repositories)


@app.get("/api/assistants")
def ai_assistants():
    """
    The AI Assistants page: the hub's MCP server (hub_mcp.py), its tools and
    the project config for Claude Code, Cursor and Gemini CLI. Static, no
    database or LLM, so it answers even before the index is loaded.
    """
    import assistants

    return assistants.describe()


class AssistantTryRequest(BaseModel):
    """POST /api/assistants/try: one MCP tool and its arguments, as an assistant would send them."""

    tool: str = Field(min_length=1, max_length=40)

    arguments: dict = Field(default_factory=dict)


@app.post("/api/assistants/try")
def ai_assistants_try(payload: AssistantTryRequest, request: Request):
    """
    The AI Assistants page's "Try it live" box: runs the MCP server's own
    code (hub_mcp.handle) for the handshake and one tools/call, so the page
    shows the exact messages Claude Code, Cursor or Gemini CLI exchange
    with the hub. hub_ask reaches /api/ask, so it needs the access code
    where the LLM features are protected; asking for it here (401) lets the
    page prompt once instead of showing the tool's error text.
    """
    import assistants
    import hub_mcp

    if payload.tool not in {t["name"] for t in hub_mcp.TOOLS}:
        return error_json(400, f"Unknown tool: {payload.tool}")
    token = request.headers.get(TOKEN_HEADER) or ""
    if payload.tool == "hub_ask" and guard.needs_token("/api/ask") and not guard.token_ok(token):
        return error_json(401, "hub_ask writes an AI answer: enter the hub's access code first.",
                          headers={"WWW-Authenticate": f'{TOKEN_HEADER} realm="drih"'})
    if len(json.dumps(payload.arguments)) > 4000:
        return error_json(400, "The arguments are too long.")
    return assistants.try_tool(payload.tool, payload.arguments, token=token)


@app.get("/api/questions")
def questions(repo: Optional[str] = Query(default=None, max_length=100)):
    """
    The retrieval benchmark of one repository (eval/questions.json for
    Ushahidi, eval/questions_<repo>.json otherwise) grouped by category, for
    the Test Dataset tab. 404 when the repository has no benchmark.
    """
    import evaluate
    from rag_api import effective_repo

    bad_repo = invalid_repo(repo)

    if bad_repo is not None:

        return bad_repo

    name = effective_repo(repo) or config.DEFAULT_REPO

    path = evaluate.questions_file(name)

    if not path.is_file():

        return error_json(404, f"No benchmark for repository {name!r}.")

    def load():

        data = json.loads(path.read_text(encoding="utf-8"))

        groups = {}

        for q in data.get("questions", []):

            groups.setdefault(q.get("category") or "Other", []).append({"question": q["question"], "relevant": q.get("relevant", [])})

        return {"repo": name, "file": f"eval/{path.name}", "commit": data.get("commit") or data.get("ushahidi_commit") or "",
                "note": data.get("note", ""), "count": sum(len(v) for v in groups.values()),
                "categories": [{"name": k, "questions": v} for k, v in groups.items()]}

    return run_pipeline(load)


def default_host():
    """
    Where `python app.py` listens unless APP_HOST says otherwise. Inside a
    container it must be 0.0.0.0, or Docker's published port cannot reach
    it (the -p / ports: mapping then decides who may connect). Directly on
    a machine it is 127.0.0.1: this browser and SSH / VS Code port
    forwards only. APP_HOST=0.0.0.0 exposes it to the network: set
    HUB_ACCESS_TOKEN first (deploy/README.md).
    """

    in_container = os.path.exists("/.dockerenv") or os.path.exists("/run/.containerenv")

    return "0.0.0.0" if in_container else "127.0.0.1"


if __name__ == "__main__":
    host = setting("APP_HOST", default_host())
    print(f"Starting server on http://{'localhost' if host in ('127.0.0.1', '0.0.0.0') else host}:8000 (listening on {host})")
    uvicorn.run(app, host=host, port=8000)
