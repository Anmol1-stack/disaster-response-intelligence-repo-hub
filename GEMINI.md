# GEMINI.md

Project context for Gemini CLI. `AGENTS.md`, `CLAUDE.md` and
`.cursor/rules/project.mdc` carry the same facts; keep them in sync when
something changes.

## Project

Disaster Response Intelligence Repo Hub: a RAG code-intelligence assistant for
the Ushahidi crisis-mapping platform (PHP, AGPL-3.0), indexed at the pinned
commit `78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382` (`config.USHAHIDI_COMMIT`).
This project's own code is indexed as a second repository, `self`. Since
2026-10-29 the HOT Tasking Manager (Python/FastAPI, humanitarian OpenStreetMap
mapping coordination) is a third one, `tasking_manager`, pinned at
`config.TASKING_MANAGER_COMMIT` (checkout `tasking-manager/`, gitignored, read-only).
Since 2026-11-02 two more HOT code bases used after disasters are indexed the same way: `drone_tm` (Drone Tasking Manager,
FastAPI) and `field_tm` (Field Tasking Manager, Litestar), checkouts `drone-tm/` and `field-tm/` (gitignored, read-only),
pinned at `config.DRONE_TM_COMMIT` / `config.FIELD_TM_COMMIT`; their backends live in `src/backend` (nested include folder,
`python_root`, `test_dirs` in `config.REPOS`). See docs/more-repositories.md.
The API and CLI take `?repo=` / `--repo`; the web page keeps showing Ushahidi
only until `UI_REPO_PICKER=1` (Anmol's decision: hidden on localhost and live
until he says otherwise). FastAPI backend, vanilla-JS UI without a build step,
CLI tools, pytest suite.
Home: `github.com/Anmol1-stack/disaster-response-intelligence-repo-hub` (private).

## Layout

```text
rag/                      backend; run every Python command from here
  app.py                  FastAPI: / (UI), POST /api/ask, GET /api/search, GET /api/sourcegraph,
                          POST /api/explain, POST /api/refactor, GET /api/catalog, GET /api/impact,
                          GET /api/history, GET /api/path, GET /api/concepts[/{id}], POST /api/investigate, POST /api/feedback,
                          GET /api/scenarios[/{id}], GET /api/codemap[/concept/{id}|/file|/search], GET /api/catalog/example,
                          GET /api/repos, GET /api/questions, GET /api/assistants, GET /api/insights, GET /api/stats, GET /healthz
                          (every repository-bound endpoint takes ?repo=; omitted = config.DEFAULT_REPO)
  config.py               every setting, env-overridable; loads ../.env
  retrieval.py            vector search + hybrid scoring + LLM rerank (shared by API, CLI, evaluation)
  rag_api.py              per-request orchestration, "why this result", follow-ups, explain/refactor,
                          evidence confidence, answer cache, learning path
  intent.py               rule-based question-type routing (ranking bonus + answer@v4 shape)
  api_catalog.py          endpoint -> controller -> method, parsed from the route files (Laravel) or the
                          FastAPI routers + registry (config.REPOS[...]["framework"], "route_files")
  impact.py               callers / endpoints / tests / git history / risk of one method
  insights.py             built-in observability + answer feedback (hub-data/ next to the DB)
  concepts.py             concept map: concepts + patterns joined with the index; Ushahidi's definitions are the
                          CONCEPTS constant, another repo's live in data/concepts_<repo>.json ("concepts",
                          "doc_terms") next to its briefings (Ushahidi's written once by tools/build_concepts.py,
                          the Tasking Manager's hand-written)
  investigate.py          Investigate tab: rule-based incident trace + a CrewAI crew (finder, tracer,
                          checker, writer) over the hub's tools; crewai ships in the Docker image (WITH_AGENTS=0 skips it)
  scenarios.py            Scenarios tab: hand-written crisis stories (data/scenarios_<repo>.json, every step a
                          real Class::method) joined with the index, API catalog and git history; V3 vs V5 compare
  api_examples.py         API Catalog "Example request": form-request rules, bodies from Ushahidi's own Behat
                          tests (or generated from the rules), cURL, the status codes the tests expect; for a
                          FastAPI repo the handler's Swagger-style docstring (body defaults, status codes)
  depgraph.py             Concept Map "Connections": file dependency graph (PHP imports, namespaces, V3 container
                          wiring; Python imports); concept / class / file views and the blast radius of a file
  hub_mcp.py              MCP server (stdio, standard library only) that gives Claude Code, Cursor and Gemini CLI
                          the hub's tools (search, ask, endpoints, impact, concepts, Sourcegraph, repos) over its
                          HTTP API; `python3 rag/hub_mcp.py --check`. Project configs: .mcp.json, .cursor/mcp.json,
                          .gemini/settings.json
  assistants.py           AI Assistants page (GET /api/assistants): the MCP tools and each assistant's config, one
                          source for the page and the three config files (tests/test_assistants.py keeps them equal)
  data/about_<repo>.json  what the page says about a repository (label, tagline, cards, sample questions,
                          incident examples) and the "facts" the answer prompt may use (rag_api.about)
  generator.py            answer / explain / refactor generation, parsing, citation check
  llm.py                  Groq key chain, local Ollama fallback, reranker
  prompts.py              versioned prompt registry
  sourcegraph.py          Sourcegraph stream-API client + query formulation
  local_search.py         Code Search fallback: exact-text search over the hub's own index when sourcegraph.com
                          lacks the repository (Drone / Field TM, this private repo) or times out
  vectorstore.py          FAISS store built from Chroma's stored embeddings
  chunking.py ingestion.py php_extractor.py py_extractor.py    indexing
  evaluate.py, eval/questions.json                              33-question Ushahidi retrieval benchmark
  eval/questions_tasking_manager.json                           24-question Tasking Manager benchmark (--repo tasking_manager)
  eval/out_of_scope.json                                        checked unanswerable questions (evidence calibration)
  data/git_history_<repo>.json                                  per-file git history (tools/build_git_history.py)
  search.py, check_db.py                                        CLI search, database inspection
  tools/                  ai_review, generate_tests, ai_fix, compare_models, coverage_report,
                          rag_ablation, sourcegraph_eval, tag_repo, groq_key_status (per-key Groq allowance),
                          feature_coverage (scenarios / example requests / code map, from the running app, --repo)
  tests/                  unit tests (fakes.py, fixtures/), test_integration.py (marker "integration"),
                          test_multi_repo.py (the second repository), generated/ (AI-generated regression tests)
  frontend/               templates/index.html, static/js/script.js, static/css/style.css
deploy/                   EC2/VM install script, CloudFormation, self-hosted Sourcegraph guide
mobile/                   Flutter app (iPhone + Android) with every tab of the page, over the same API; mobile/README.md
scripts/                  coverage.sh, model_evals.sh, smoke_test_compose.sh
reports/                  every measurement and run log (eval/, ablation, Sourcegraph, live LLM checks)
docs/                     design notes: sourcegraph, prompt-engineering, rag-architecture-analysis,
                          responsible-ai, ai-tooling
ushahidi/                 pinned upstream checkout (gitignored, read-only)
tasking-manager/          pinned HOT Tasking Manager checkout (gitignored, read-only; /data/tasking-manager in Docker)
drone-tm/ field-tm/       pinned HOT Drone / Field Tasking Manager checkouts (gitignored, read-only; /data/... in Docker)
```

The live index (since 2026-10-25) uses the fine-tuned embedding model
`models/bge-ushahidi-ft` (next to the database: `/data/models` in Docker) over
summary + code: the collection records its model and retrieval / ingestion
load exactly that one (`config.embedding_model_path`). It was built on Kaggle
(`tools/kaggle/summaries_finetune.py`) and installed with
`tools/load_embeddings.py`; the previous collection is kept as
`ushahidi_code_base`. Measured in `reports/features-2026-10-25.md`.

## Commands

```bash
# host setup: unit tests and lint need only the light requirements (no torch / ChromaDB)
python -m venv .venv && source .venv/bin/activate
pip install -r rag/requirements-dev.txt
# full stack (CPU torch first), plus Ushahidi at the pinned commit next to rag/
pip install torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu && pip install -r rag/requirements.txt
git clone https://github.com/ushahidi/platform.git ushahidi && git -C ushahidi checkout 78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382

cd rag
python -m pytest -q            # unit tests (pytest.ini deselects the integration marker)
ruff check .                   # lint: rules E4, E7, E9, F, B; line length 120
python ingestion.py            # build the index (every configured repo found; Ushahidi ~35 min on CPU)
python ingestion.py --repo self   # add/replace one repository only (~3 min)
python ingestion.py --repo tasking_manager   # the Tasking Manager (~12 min on CPU; clone it next to rag/ first)
python app.py                  # http://localhost:8000
python search.py --no-llm "where is an incoming SMS report parsed"
```

Docker: `docker compose up --build` (http://localhost:8000, `PORT=8001` for
another port). Integration tests (real ChromaDB + embedding model, no LLM) run
in the image:

```bash
# CI form (builds the image: large download)
docker build -t disaster-response-rag:ci . && docker run --rm disaster-response-rag:ci pytest -m integration -q -p no:cacheprovider
# dev VM form (existing image, current code mounted, no build)
docker run --rm --entrypoint "" -w /app/rag -v "$PWD/rag:/app/rag" disaster-response-rag:phase6 python -m pytest -m integration -q -p no:cacheprovider
```

Dev VM: the app runs in the container `drih-app` (`rag/` bind-mounted) at
http://localhost:8080; restart it after backend changes (`docker restart drih-app`).

Evaluation (writes to `reports/`):

| command (from `rag/`) | needs |
|---|---|
| `python evaluate.py --no-llm --label "..."` | vector DB + embedding model (Docker image); searches the API's default repository (`ushahidi`) unless `--repo all` or another name is given; `--repo tasking_manager` uses `eval/questions_tasking_manager.json` |
| `python tools/rag_ablation.py` | same |
| `python tools/sourcegraph_eval.py --questions 1,8,31` | network (sourcegraph.com); no LLM |
| `python tools/compare_models.py --questions 3,8 --pause 10` | app on :8080 + Groq tokens |
| `scripts/model_evals.sh` (from the repository root) | Docker image + `.env` keys; about 100K tokens per model |
| `python tools/ai_fix.py --issue "..." --dry-run` | app on :8080 (or `--no-api`); LLM unless `--dry-run` |
| `scripts/coverage.sh` (from the repository root) | host venv |

The Docker form for the first two is in `docs/rag-architecture-analysis.md`
("Reproducing the numbers").

## Conventions

- Python 3.11 is the target (CI and Docker). Small functions with docstrings
  that explain why; heavy imports (torch, chromadb, sentence-transformers,
  langchain_groq) stay inside functions so unit tests run with
  `requirements-dev.txt` only.
- Every setting lives in `config.py` with an environment override; no hardcoded
  paths.
- Prompts live only in `prompts.py`. A change is a new version (`answer@v3`),
  never an edit of a measured version; API responses carry `prompt_version`.
- Never trust model output structurally: parse defensively
  (`generator.parse_answer`, `parse_refactor_reply`, `llm.parse_rerank_order`).
  Evidence shown to users always comes from retrieval, never from the model.
- Unit tests use fakes (`tests/fakes.py`, monkeypatched `get_llm`) and recorded
  fixtures (`tests/fixtures/sourcegraph/`): no network, no LLM. New behaviour
  gets a test.
- Every measurement is saved under `reports/` (Markdown + JSON, with the
  command). Numbers in docs come from `reports/`; never invent one.
- Frontend: plain JS/CSS, no build step. Escape everything (`escapeHtml`),
  render model Markdown through DOMPurify.

## Rules

- Never commit `.env` and never print or log API keys (`GROQ_API_KEYS`,
  `GROQ_API_KEY`, `SOURCEGRAPH_TOKEN`, `HF_TOKEN`); refer to keys by position
  ("key 2").
- Groq free-tier keys are scarce (about 200K tokens per key per day): build and
  test without the LLM first (`--no-llm`, fakes), then one batched live check.
  Do not call `/api/ask`, `/api/explain` or `/api/refactor` in loops.
- Dev VM limits (4 CPUs, ~5.4 GB RAM, small disk): no model or Docker image
  downloads; do not rebuild the Ushahidi collection (35 min), use
  `python ingestion.py --repo self` for this project's code.
- Git: push only to `origin` (Anmol1-stack). The `team` remote
  (manyaagarwal23) is read-only; never push there.
- Write outputs to `reports/` or `docs/`, not only to the terminal or `/tmp`.
- Treat `ushahidi/`, `tasking-manager/`, `drone-tm/` and `field-tm/` as read-only: the benchmarks' ground truth is pinned to them.
- The repository picker stays off (`UI_REPO_PICKER` unset) on localhost and on the live site until Anmol asks
  for it; never turn it on in a deployment on your own. Since 2026-10-30 the dev container `drih-app` on localhost runs with `UI_REPO_PICKER=1` and `UI_HIDDEN_FEATURES=` (Anmol asked to see the picker and every feature there); Since 2026-11-18 the live site runs the same (picker on, every tab: .env UI_REPO_PICKER=1, UI_HIDDEN_FEATURES=none; deploy with deploy/update_server.sh + deploy/seed_database.sh).
- Since 2026-10-29 the page hides the Investigate tab, the Scenarios tab and the Concept Map's explanation pages
  (`config.UI_HIDDEN_FEATURES`, default all three; the Connections view stays). Code, API, tests and reports stay;
  show them again only when Anmol asks (`UI_HIDDEN_FEATURES=""`).

## Gemini CLI custom commands (`.gemini/commands/hub/`)

With the app running (http://localhost:8080 on the dev VM, or set `HUB_API` to
its base URL), two project commands call the hub's API from the CLI:

| command | calls | cost |
|---|---|---|
| `/hub:search <text>` | `GET /api/search` (vector + identifier ranking, top 8) | none: no LLM |
| `/hub:ask <question>` | `POST /api/ask` (retrieval, LLM rerank, grounded answer with citations) | Groq free-tier tokens per call |

Both inject the API's JSON into the prompt with `!{...}`; Gemini CLI
shell-escapes `{{args}}` there, `curl --data-urlencode` and a `python3` JSON
builder keep any question text safe. Per Gemini CLI's documentation, it asks
for confirmation before running the shell command. Prefer `/hub:search` for
lookups and keep `/hub:ask` for questions that need an explanation.
