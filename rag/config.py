import os
from pathlib import Path


# ============================================================
# Central configuration
# ============================================================
# Every path is resolved relative to this file, so scripts work
# no matter which directory they are started from. Paths, endpoints,
# limits and tuning knobs can be overridden with an environment
# variable (used by Docker/CI). What defines the existing index is
# fixed here on purpose - the embedding model and the indexed
# directories (INCLUDE_DIRS, DOC_DIRS, each repository's dirs in
# REPOS): changing one means re-ingesting (35 min for Ushahidi), and a
# query embedded with another model silently matches nothing useful.

RAG_DIR = Path(__file__).resolve().parent

PROJECT_DIR = RAG_DIR.parent


# Load secrets such as GROQ_API_KEY from the project's .env file
# (gitignored). Variables already set in the environment win.
def load_env_file(path):

    if not path.is_file():

        return

    for line in path.read_text(encoding="utf-8").splitlines():

        line = line.strip()

        if not line or line.startswith("#") or "=" not in line:

            continue

        key, value = line.split("=", 1)

        os.environ.setdefault(key.strip(), value.strip().strip("'\""))


load_env_file(PROJECT_DIR / ".env")


# Ushahidi source code that gets indexed
REPO_PATH = Path(
    os.environ.get("USHAHIDI_PATH", PROJECT_DIR / "ushahidi")
)

# Pinned upstream commit, so ingestion and evaluation are reproducible
USHAHIDI_REPO_URL = "https://github.com/ushahidi/platform.git"

USHAHIDI_COMMIT = "78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382"


# Vector database
CHROMA_PATH = Path(
    os.environ.get("CHROMA_PATH", RAG_DIR / "chroma_db")
)

# The name predates the second repository: since 2026-10-21 this one
# collection holds every indexed repository (a "repo" key on each chunk,
# see REPOS below). Renaming it would orphan the existing index, so the
# name stays; COLLECTION_NAME=<other> builds or queries a scratch
# collection next to it (e.g. to try an ingestion change).
COLLECTION_NAME = os.environ.get("COLLECTION_NAME", "ushahidi_code")


# Embedding model (BGE expects this instruction in front of queries,
# but NOT in front of the documents being indexed). Fixed: queries must
# be embedded with the model that built the collection (its metadata
# records it), so a change means rebuilding the collection.
EMBEDDING_MODEL = "BAAI/bge-base-en-v1.5"

def embedding_model_path(name=None):
    """
    Where to load an embedding model from. Every collection records the model
    that built it ("embedding_model" in its metadata) and the retriever and
    ingestion load exactly that model, so queries and stored vectors always
    match. A Hugging Face id ("BAAI/bge-base-en-v1.5") is used as it is; a
    name under "models/" (the fine-tuned "models/bge-ushahidi-ft") is a
    folder next to the vector database (CHROMA_PATH's parent: /data/models in
    Docker, rag/models on a host), so the model travels with the data built
    from it.
    """

    name = str(name or EMBEDDING_MODEL)

    if name.startswith("models/"):

        return str(Path(CHROMA_PATH).parent / name)

    return name


QUERY_INSTRUCTION = (
    "Represent this sentence for searching relevant passages: "
)


# LLM (Groq). Preview models can be removed by Groq without notice,
# so the model is configurable instead of hardcoded.
GROQ_MODEL = os.environ.get("GROQ_MODEL", "qwen/qwen3.8-27b")


# Directories of the Ushahidi repository that contain PHP code (fixed:
# the 33-question benchmark and the Sourcegraph scope filter are defined
# on exactly this corpus)
INCLUDE_DIRS = {
    "src",
    "app",
    "config",
    "routes",
    "bootstrap",
}

# Directories that contain documentation worth indexing
DOC_DIRS = {
    "docs",
    "src",
}


# Extra keyword (BM25) candidates merged into the hybrid ranking. Measured
# on the 33-question benchmark on 2026-10-07: no gain (the vector search
# already holds the relevant chunks), so it is off by default. Set e.g.
# LEXICAL_CANDIDATES=15 to experiment.
LEXICAL_CANDIDATES = int(os.environ.get("LEXICAL_CANDIDATES", "0"))


# How many hybrid candidates the LLM reranker sees, and how much code of
# each one. Measured 2026-10-07: 25 x 320 chars (~3K tokens per request)
# lifted three permission questions from "missing" into the top 10 with
# no change on the control questions; 10 x 600 was the old setting.
# Groq's free tier allows ~8K input tokens per minute.
RERANK_TOP_K = int(os.environ.get("RERANK_TOP_K", "25"))

# Extra candidates for identifiers named in the question: chunks that
# contain the identifier verbatim (ChromaDB where_document $contains), at
# most this many per identifier, scored like every other candidate. Needed
# for this project's module-level constants: a settings block embeds too
# vaguely to be a vector neighbour of "RERANK_TOP_K default" (found by the
# runtime verification of 2026-10-22). 0 disables. Measured 2026-10-23 on
# the 33-question Ushahidi benchmark without the LLM: see the commit.
IDENTIFIER_CANDIDATES = int(os.environ.get("IDENTIFIER_CANDIDATES", "15"))

RERANK_PREVIEW_CHARS = int(os.environ.get("RERANK_PREVIEW_CHARS", "320"))


# ------------------------------------------------------------
# LLM providers
# ------------------------------------------------------------
# Groq keys are tried strictly in order for every request: key 1, and on
# a rate limit key 2, 3, ... When all are exhausted the local Ollama
# model (OLLAMA_MODEL, e.g. "llama3.2:3b") writes the answer. Read at call
# time so tests and tools can change the environment.

def groq_api_keys():
    """Ordered list of Groq API keys from GROQ_API_KEYS (comma-separated) or GROQ_API_KEY."""

    raw = os.environ.get("GROQ_API_KEYS") or os.environ.get("GROQ_API_KEY", "")

    return [key.strip() for key in raw.split(",") if key.strip()]


def ollama_model():
    """Name of the local Ollama fallback model, or "" when disabled."""

    return os.environ.get("OLLAMA_MODEL", "").strip()


OLLAMA_HOST = os.environ.get("OLLAMA_HOST", "http://localhost:11434")

# Groq's free tier gives every key GROQ_TPM_BUDGET tokens per minute per
# model, and one request counts its prompt PLUS the reply room it reserves
# (max_tokens). Without an explicit max_tokens Groq reserves a large
# default, so a ~3,700-token rerank prompt was refused on every key as
# "Request too large ... Limit 8000, Requested 8xxx" (found on the live
# site 2026-10-25). Every Groq request therefore carries an explicit reply
# cap: the room the budget leaves after the prompt (llm.reply_cap), or
# GROQ_REPLY_TOKENS when that is set and smaller (0 = as much as fits:
# the reasoning models think before they answer, so a fixed small cap
# could cut answers short). Tools pass their own smaller caps.
GROQ_TPM_BUDGET = int(os.environ.get("GROQ_TPM_BUDGET", "8000"))

# ... and a separate OUTPUT budget per minute per key (OTPM): 1,000 tokens
# for qwen/qwen3.8-27b on the free tier. A request whose max_tokens exceeds
# it is refused outright ("Request too large ... output tokens per minute
# (OTPM): Limit 1000, Requested 6000"), so the reply cap never asks for
# more; a request that fits but finds the key's minute partly used is an
# ordinary rate limit and moves on to the next key.
GROQ_OUTPUT_TPM = int(os.environ.get("GROQ_OUTPUT_TPM", "1000"))

GROQ_REPLY_TOKENS = int(os.environ.get("GROQ_REPLY_TOKENS", "0"))

# CPU inference of a 3B model is slow (measured on the dev VM: ~30 s to
# read a 1.2K-token prompt, then 0.6-1.5 tokens/s), so the local model
# writes only a short plain-text summary and gets several minutes for it
OLLAMA_TIMEOUT = int(os.environ.get("OLLAMA_TIMEOUT", "420"))

OLLAMA_MAX_TOKENS = int(os.environ.get("OLLAMA_MAX_TOKENS", "160"))

# Context window requested from Ollama (KV cache memory grows with it)
OLLAMA_NUM_CTX = int(os.environ.get("OLLAMA_NUM_CTX", "4096"))


# ------------------------------------------------------------
# Sourcegraph (code navigation + query formulation)
# ------------------------------------------------------------
# The public instance indexes github.com/ushahidi/platform and answers the
# search API without an account. Point SOURCEGRAPH_URL at a self-hosted
# instance (deploy/sourcegraph.md) or set SOURCEGRAPH_TOKEN for higher
# rate limits. SOURCEGRAPH_REV pins searches to the indexed commit so the
# results line up with the vector database.

SOURCEGRAPH_URL = os.environ.get("SOURCEGRAPH_URL", "https://sourcegraph.com").rstrip("/")

SOURCEGRAPH_TOKEN = os.environ.get("SOURCEGRAPH_TOKEN", "").strip()

SOURCEGRAPH_REPO = os.environ.get("SOURCEGRAPH_REPO", "github.com/ushahidi/platform")

SOURCEGRAPH_REV = os.environ.get("SOURCEGRAPH_REV", USHAHIDI_COMMIT)

SOURCEGRAPH_TIMEOUT = int(os.environ.get("SOURCEGRAPH_TIMEOUT", "20"))

# Matches (lines, for a content search) Sourcegraph may collect (`count:`)
# and stream back (the stream API's `display`): both limits count matching
# LINES, not files. The page asks for k FILES; until 2026-10-27 k was used
# for both, so "10 results" stopped after 10 matching lines, often 1 or 2
# files. Now both are this many lines and the page shows the top k files.
# Measured 2026-10-27 on sourcegraph.com: "post" 64 files, "post permission
# check" 14, "twilio" 12 at 500 (200 still gave 1-2 files for "post").
SOURCEGRAPH_MATCH_COUNT = int(os.environ.get("SOURCEGRAPH_MATCH_COUNT", "500"))


# ------------------------------------------------------------
# LLM models available for comparison / per-request selection
# ------------------------------------------------------------
# (maintained by the LLM layer: llm.py / generator.py / rag_api.py)
# Model ids a request may pick (POST /api/ask {"model": ...}, explain,
# refactor, tools/compare_models.py). The default list holds the Groq
# free-tier models that answered with the project's keys on 2026-10-21;
# override with LLM_MODELS=a,b,c. GROQ_MODEL is always selectable, and
# "ollama:<name>" is appended when OLLAMA_MODEL is set so the local model
# can be compared too (it is never chosen implicitly for interactive
# explain / refactor / rerank: ~85 s per reply on this CPU).

_DEFAULT_LLM_MODELS = ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "openai/gpt-oss-120b"]


def _llm_models():

    raw = os.environ.get("LLM_MODELS", "")

    models = [m.strip() for m in raw.split(",") if m.strip()] or list(_DEFAULT_LLM_MODELS)

    if GROQ_MODEL not in models:

        models.insert(0, GROQ_MODEL)

    local = ollama_model()

    if local and f"ollama:{local}" not in models:

        models.append(f"ollama:{local}")

    return models


LLM_MODELS = _llm_models()

DEFAULT_LLM_MODEL = GROQ_MODEL


# ------------------------------------------------------------
# Repositories indexed in the vector database + vector store choice
# ------------------------------------------------------------
# (maintained by the retrieval/data layer: retrieval.py / chunking.py / ingestion.py)
#
# Every chunk carries the name of the repository it came from ("repo"
# metadata) so one collection can hold several code bases and a search
# can be limited to one of them. Legacy rows (built before 2026-10-21,
# ids "0".."5697") have no key; Retriever.connect() and ingestion tag
# them with LEGACY_REPO (tools/tag_repo.py does the same by hand).
# "commit" is the pinned SHA, or "HEAD" to be resolved with git at
# ingestion time.
# include_dirs: top-level folders with code; doc_dirs: top-level folders
# with markdown ("." = markdown files in the repository root);
# exclude_dirs: skipped when they appear anywhere in a file's path.
# label: the name the web UI shows in its repository picker; hidden: not
# offered there (the API and CLI still take the name); framework: how the
# API catalog reads the routes ("laravel" or "fastapi").

SELF_REPO_PATH = Path(
    os.environ.get("SELF_REPO_PATH", PROJECT_DIR)
)

# This project's own repository (Anmol's GitHub; the team repository under
# manyaagarwal23 is read-only for this work since 2026-10-21)
SELF_REPO_URL = os.environ.get("SELF_REPO_URL", "https://github.com/Anmol1-stack/disaster-response-intelligence-repo-hub")


def checkout_path(env_name, folder):
    """
    Where a repository checkout lives: $env_name when set; else the folder
    next to the vector database (/data/<folder> in Docker, where
    docker-entrypoint.sh clones it) when that exists; else <project>/<folder>
    (the dev VM: cloned by hand next to ushahidi/).
    """

    override = os.environ.get(env_name)

    if override:

        return Path(override)

    beside_data = Path(CHROMA_PATH).parent / folder

    return beside_data if beside_data.is_dir() else PROJECT_DIR / folder


# Second disaster-response code base (added 2026-10-29): the HOT Tasking
# Manager, the tool volunteers use to split a disaster area into mapping
# tasks for OpenStreetMap. FastAPI backend in backend/ (the React frontend
# in frontend/ is not indexed: no JavaScript extractor); pinned to the
# develop commit of 2026-10-15.
TASKING_MANAGER_REPO_URL = "https://github.com/hotosm/tasking-manager"

TASKING_MANAGER_COMMIT = "96c0c17f488c80e19196dbf6625130d793db411c"

TASKING_MANAGER_PATH = checkout_path("TASKING_MANAGER_PATH", "tasking-manager")

# Third and fourth disaster-response code bases (added 2026-11-02), both from the
# Humanitarian OpenStreetMap Team and used after disasters: the Drone Tasking
# Manager (volunteers fly drones over a disaster area for fresh imagery; FastAPI)
# and the Field Tasking Manager (field teams collect data on the ground with
# ODK / QField; Litestar). Backends in src/backend/, pinned to main of 2026-11-01.
DRONE_TM_REPO_URL = "https://github.com/hotosm/drone-tm"

DRONE_TM_COMMIT = "ad728fa12a523a96a7500e078a7357e8b0be5730"

DRONE_TM_PATH = checkout_path("DRONE_TM_PATH", "drone-tm")

FIELD_TM_REPO_URL = "https://github.com/hotosm/field-tm"

FIELD_TM_COMMIT = "438e50ba21c31a1ff0775779d4794fca3cc7580c"

FIELD_TM_PATH = checkout_path("FIELD_TM_PATH", "field-tm")

# what the src/backend layouts share: tests and generated assets stay out of the index
# ("images" is not in it: Drone TM's app/images is the imagery-upload package)
_HOT_BACKEND_EXCLUDES = {"__pycache__", "migrations", "tests", "node_modules", ".git", "static", "templates"}

REPOS = {
    "ushahidi": {
        "label": "Ushahidi Platform",
        "path": REPO_PATH,
        "url": "https://github.com/ushahidi/platform",
        "commit": USHAHIDI_COMMIT,
        "languages": ["php", "markdown"],
        "include_dirs": INCLUDE_DIRS,
        "doc_dirs": DOC_DIRS,
        "exclude_dirs": set(),
        "framework": "laravel",
    },
    "tasking_manager": {
        "label": "HOT Tasking Manager",
        "path": TASKING_MANAGER_PATH,
        "url": TASKING_MANAGER_REPO_URL,
        "commit": TASKING_MANAGER_COMMIT,
        "languages": ["python", "markdown"],
        "include_dirs": {"backend"},
        "doc_dirs": {"docs", "."},
        "exclude_dirs": {"__pycache__", "migrations", "docs-old", "images", "node_modules", ".git"},
        "framework": "fastapi",
        "route_files": ("backend/routes.py",),
    },
    "drone_tm": {
        "label": "HOT Drone Tasking Manager",
        "path": DRONE_TM_PATH,
        "url": DRONE_TM_REPO_URL,
        "commit": DRONE_TM_COMMIT,
        "languages": ["python", "markdown"],
        "include_dirs": {"src/backend"},
        "doc_dirs": {"docs", "."},
        "exclude_dirs": _HOT_BACKEND_EXCLUDES,
        "framework": "fastapi",
        "route_files": ("src/backend/app/main.py",),
        # imports are written from src/backend ("from app.tasks import task_routes"), and main.py
        # mounts every router under prefix=api_prefix (settings.API_PREFIX, "/api" by default)
        "python_root": "src/backend",
        "route_prefixes": {"api_prefix": "/api"},
        "test_dirs": ("src/backend/tests",),
    },
    "field_tm": {
        "label": "HOT Field Tasking Manager",
        "path": FIELD_TM_PATH,
        "url": FIELD_TM_REPO_URL,
        "commit": FIELD_TM_COMMIT,
        "languages": ["python", "markdown"],
        "include_dirs": {"src/backend"},
        "doc_dirs": {"docs", "."},
        "exclude_dirs": _HOT_BACKEND_EXCLUDES,
        "framework": "litestar",
        "route_files": ("src/backend/app/main.py",),
        "python_root": "src/backend",
        "test_dirs": ("src/backend/tests",),
    },
    "self": {
        "label": "This hub's own code",
        "hidden": True,
        "path": SELF_REPO_PATH,
        "url": SELF_REPO_URL,
        "commit": "HEAD",
        "languages": ["python", "markdown"],
        "include_dirs": {"rag", "deploy", "scripts"},
        "doc_dirs": {"docs", "reports", "."},
        "exclude_dirs": {
            "__pycache__", ".venv", "chroma_db", "tests/generated", "tests/fixtures",
            "frontend/static/assets", "node_modules", ".git", "slides", "screenshots",
            "session-2026-10-07", "ushahidi", "tasking-manager", "drone-tm", "field-tm", "mobile",
        },
    },
}


# Whether the web page offers the repository picker (and the Repository /
# Test Dataset tabs, the sample questions and the incident examples then
# follow the picked repository). Off by default since 2026-10-29 on Anmol's
# request: the second repository is reachable through the API and the CLI
# (?repo=tasking_manager) but the page keeps showing Ushahidi only, on
# localhost and on the live site, until UI_REPO_PICKER=1 is set.
UI_REPO_PICKER = os.environ.get("UI_REPO_PICKER", "0").strip().lower() in ("1", "true", "yes", "on")


# Page features hidden by default since 2026-10-29 (Anmol: "hide these in the
# localhost right now"): the Investigate tab, the Scenarios tab and the
# Concept Map's explanation pages (its Connections view stays). The code,
# the API endpoints, the tests and the measurements stay as they are; the
# page just does not show them. UI_HIDDEN_FEATURES="" shows everything
# again, UI_HIDDEN_FEATURES=investigate hides only that tab.
UI_FEATURES = ("investigate", "scenarios", "concept-explanations")

DEFAULT_HIDDEN_FEATURES = "investigate,scenarios,concept-explanations"


def parse_hidden_features(raw):
    """The known feature names in a comma-separated setting, in UI_FEATURES order; unknown names are ignored."""

    wanted = {x.strip().lower() for x in str(raw or "").split(",")}

    return tuple(f for f in UI_FEATURES if f in wanted)


UI_HIDDEN_FEATURES = parse_hidden_features(os.environ.get("UI_HIDDEN_FEATURES", DEFAULT_HIDDEN_FEATURES))


# The AI Assistants page's "Try it live" box runs the real MCP server code
# (hub_mcp.handle) inside the app, and that code calls the hub's HTTP API
# like it does on a developer's machine: here, the app's own port inside
# its container (uvicorn listens on 8000 in Docker and in app.py).
ASSISTANT_TRY_URL = os.environ.get("ASSISTANT_TRY_URL", "http://127.0.0.1:8000")


def visible_repos():
    """Names of the repositories the picker offers: the configured ones that are not hidden."""

    return [name for name, repo in REPOS.items() if not repo.get("hidden")]


def clone_targets():
    """
    (name, path, url, commit) of every repository that docker-entrypoint.sh
    fetches on first start: a pinned commit and a URL, so not this project
    itself ("HEAD", already in the image).
    """

    return [(name, str(repo["path"]), repo["url"], str(repo["commit"]))
            for name, repo in REPOS.items() if repo.get("url") and str(repo.get("commit") or "HEAD") != "HEAD"]

# Evidence strength of the best retrieved chunk (its hybrid score: cosine
# similarity plus the name / word / question-type bonuses). The scale
# depends on the embedding model, so the thresholds belong to the live
# index: calibrated on 2026-10-25 for the fine-tuned model + summaries
# (reports/evidence-calibration-ft-2026-10-25.json) against the 33
# answerable benchmark questions (lowest 0.548) and 12 questions the code
# base cannot answer (eval/out_of_scope.json; 9 of them below 0.50, 11
# below 0.53). The base-model index needs 0.60 / 0.70
# (reports/evidence-calibration-2026-10-25.json).
# Below EVIDENCE_ABSTAIN_SCORE the hub says "not enough evidence" and makes
# no LLM call (a first question only: a follow-up leans on the earlier
# turn); below EVIDENCE_WEAK_SCORE the answer is flagged as weak; from
# EVIDENCE_STRONG_SCORE on (with grounded citations) as strong.
EVIDENCE_ABSTAIN_SCORE = float(os.environ.get("EVIDENCE_ABSTAIN_SCORE", "0.50"))

# When the indexed code cannot answer a question (score below
# EVIDENCE_ABSTAIN_SCORE), the model is asked once whether the question is
# still about this project, the Ushahidi platform or software development;
# if so it answers from general knowledge, clearly labelled as not verified
# against the code ("What repository are we working on?", "What is OAuth?").
# Anything else ("Who is the Prime Minister?") is refused as out of scope.
# One short LLM call per such question; GENERAL_ANSWERS=0 restores the plain
# "not enough evidence" refusal with no LLM call.
GENERAL_ANSWERS = os.environ.get("GENERAL_ANSWERS", "1").strip().lower() not in ("0", "false", "no", "off")

EVIDENCE_WEAK_SCORE = float(os.environ.get("EVIDENCE_WEAK_SCORE", "0.60"))

EVIDENCE_STRONG_SCORE = float(os.environ.get("EVIDENCE_STRONG_SCORE", "0.85"))

# Server-side data of the hub itself (insights.jsonl, feedback.jsonl): next
# to the vector database by default, i.e. on the Docker data volume
HUB_DATA_DIR = Path(os.environ.get("HUB_DATA_DIR", Path(CHROMA_PATH).parent / "hub-data"))

# Answers to the same first question (same repository, model and prompt) are
# reused for ANSWER_CACHE_TTL seconds: a demo's repeated questions cost no
# Groq tokens. Follow-ups (with history) are never cached. 0 disables.
ANSWER_CACHE_TTL = int(os.environ.get("ANSWER_CACHE_TTL", "21600"))

ANSWER_CACHE_SIZE = int(os.environ.get("ANSWER_CACHE_SIZE", "200"))

# Repository searched when a request names none (the course project's
# main code base); the API/UI default, and the default of evaluate.py,
# search.py and tools/sourcegraph_eval.py ("all" = every repository)
DEFAULT_REPO = os.environ.get("DEFAULT_REPO", "ushahidi")

# The repository every chunk without a "repo" key belongs to: the whole
# collection was Ushahidi before the key existed (2026-10-21). A fact
# about old data, so not DEFAULT_REPO (with DEFAULT_REPO=self a backfill
# would stamp Ushahidi chunks as "self") and not overridable.
LEGACY_REPO = "ushahidi"

# "chroma" queries the persistent ChromaDB HNSW index directly;
# "faiss" builds an exact inner-product index (faiss.IndexFlatIP) from
# the SAME stored embeddings at start-up, so both stores can be compared
# on identical vectors (tools/rag_ablation.py, evaluate.py --store).
VECTOR_STORE = os.environ.get("VECTOR_STORE", "chroma").strip().lower()
