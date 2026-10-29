# Several code bases in one hub (2026-10-29)

The hub started as an assistant for one repository, Ushahidi. Since 2026-10-29
it also indexes the **HOT Tasking Manager** (github.com/hotosm/tasking-manager,
develop commit `96c0c17f`, Python/FastAPI), the Humanitarian OpenStreetMap
Team's tool for splitting a disaster area into OpenStreetMap mapping tasks and
coordinating mappers and validators. This note records what is shared, what is
per repository, what was measured, and how a further repository is added. The
numbers come from `reports/eval/2026-10-29-tasking-manager-*.json`,
`reports/ingestion-tasking-manager-2026-10-29.log` and
`reports/multi-repo-2026-10-29.md`.

Anmol's decision (2026-10-29): the feature is complete through the API and the
CLI, but the web page keeps showing Ushahidi only, on localhost and on the live
site, until he asks for the picker (`UI_REPO_PICKER=1`).

## Why the Tasking Manager

The 26 Oct discussion asked for *other* disaster-response repositories, not
more Ushahidi code. Candidates and why they were or were not chosen:

| repository | language | size | verdict |
|---|---|---|---|
| HOT Tasking Manager | Python (FastAPI) + React | 38K lines of backend Python, 198 endpoints | **chosen**: on-theme, well structured, the Python extractor already existed, 12 min to index on the dev VM |
| Sahana Eden | Python (web2py) | ~600K lines | too large for the 4-CPU / 5 GB VM (hours of indexing, a 1 GB index), hard to read for a newcomer |
| IFRC GO API | Python (Django) | ~110K lines, many migrations | possible later; Django route reading would be new code |
| InaSAFE | Python (QGIS plugin) | ~100K lines | not a web platform; little API surface |

## What is shared and what is per repository

Every chunk carries `repo` and `commit`; one ChromaDB collection holds all
repositories; a request names the repository (`?repo=`, `--repo`), omitted
means `config.DEFAULT_REPO` (Ushahidi). The retriever, the hybrid scoring, the
LLM reranker, the answer prompts (which name the repository and its language),
the evidence check, the cache, Insights and the Investigate crew are shared.
These parts know about the repository:

| part | Ushahidi | Tasking Manager | where |
|---|---|---|---|
| source extractor | PHP (tree-sitter) | Python (tree-sitter, already used for this project's own code) | `php_extractor.py`, `py_extractor.py` |
| embedding text | summary + code (Kaggle summaries, fine-tuned model) | code only, same fine-tuned model `models/bge-ushahidi-ft` | `chunking.build_embedding_text`, `tools/load_embeddings.py` |
| API catalog | Laravel route files | FastAPI: `backend/routes.py` registry + every `APIRouter` module; `Depends(login_required / admin_only)` shown as middleware | `api_catalog.parse_fastapi_routes` (`config.REPOS[...]["framework"]`, `"route_files"`) |
| example request | form-request rules + Behat tests | the handler's Swagger-style docstring: body defaults, documented status codes, the DTO it builds; `Authorization: Token` in the cURL | `api_examples.fastapi_example` |
| dependency graph | PHP imports, namespaces, V3 container wiring | Python imports (absolute and relative); roles controller / service / model / DTO / messaging / wiring | `depgraph.parse_python`, `ROLES`, `AREAS` |
| concept map | `concepts.CONCEPTS` + LLM-written briefings | hand-written definitions and briefings in `data/concepts_tasking_manager.json` (`concepts`, `doc_terms`, `briefings`) | `concepts.definitions(repo)` |
| scenarios | `data/scenarios_ushahidi.json` | `data/scenarios_tasking_manager.json`; a bare snake_case symbol is a module-level function, routes match with or without the trailing slash | `scenarios.split_symbol`, `route_key` |
| impact | PHP tests, Behat features | Python test files; a class-less handler is looked up by its name | `impact.analyze(..., languages)` |
| git history | `data/git_history_ushahidi.json` | `data/git_history_tasking_manager.json` (163 files, 6,689 commits read) | `tools/build_git_history.py` |
| benchmark | `eval/questions.json` (33) | `eval/questions_tasking_manager.json` (24, hand-written: 12 name an identifier or route, 12 are in everyday words) | `evaluate.questions_file(repo)` |
| page text and prompt facts | `data/about_ushahidi.json` | `data/about_tasking_manager.json` | `rag_api.about`, `/api/repos` |
| Sourcegraph | `SOURCEGRAPH_REPO` @ `SOURCEGRAPH_REV` | `github.com/hotosm/tasking-manager` @ the pinned commit | `app.sourcegraph_target` |
| checkout in Docker | `/data/ushahidi` | `/data/tasking-manager` (`config.checkout_path`), both fetched by `docker-entrypoint.sh` from `config.clone_targets()` | |

`self` (this project's own code) stays indexed and reachable through the API
but is `hidden` from the picker.

## Retrieval quality on the Tasking Manager (no LLM)

`python evaluate.py --no-llm --repo tasking_manager` inside the dev container,
24 questions, fine-tuned Ushahidi model on code-only text:

| system | MRR@10 | Hit@1 | Hit@3 | Hit@5 |
|---|---|---|---|---|
| semantic | **0.904** | 83.3% | 95.8% | 100.0% |
| hybrid (the API's ranking) | 0.825 | 75.0% | 83.3% | 91.7% |

Question-type routing (`--intent`) changed nothing. For comparison, on
Ushahidi the hybrid ranking is the better one (0.727 vs 0.667 semantic,
`reports/features-2026-10-25.md`). On the Tasking Manager the identifier
bonuses of the hybrid score hurt four questions (q8 2→6, q9 5→8, q13 1→4,
q24 2→4): its class names are short everyday words (`Task`, `User`,
`Project`), so a question that merely says "task" or "user" rewards every
chunk of those classes. The scoring was left unchanged, because Ushahidi's
measured numbers depend on it; the fix to try is a per-repository weight set
or a minimum identifier length for the bonus, measured on both benchmarks.

Two honest caveats: the 24 questions were written by reading the code
(an agent did it, a checker verified every file), which tends to produce
questions the index finds easily; and the embedding model was fine-tuned on
Ushahidi question/code pairs. The proper next step is the Kaggle run for the
Tasking Manager (summaries + a joint fine-tune, `tools/kaggle/`), about one
free GPU hour.

## How to add a fourth repository

1. Clone it next to `rag/` at a pinned commit and add it to `config.REPOS`
   (`label`, `path` via `checkout_path`, `url`, `commit`, `languages`,
   `include_dirs`, `doc_dirs`, `exclude_dirs`, `framework`, `route_files`).
   `docker-entrypoint.sh` then clones it on first start.
2. `python ingestion.py --repo <name>` (the collection's recorded model is used).
3. `tools/build_git_history.py` for `data/git_history_<name>.json`.
4. Write `data/about_<name>.json`, `data/concepts_<name>.json` and
   `data/scenarios_<name>.json`; `eval/questions_<name>.json` for the benchmark.
5. If the framework is neither Laravel nor FastAPI, add a route reader to
   `api_catalog.py` and an example builder to `api_examples.py`; if the
   language is neither PHP nor Python, add an extractor and `depgraph` rules.
6. Measure: `evaluate.py --no-llm --repo <name>`, `tools/feature_coverage.py
   --repo <name>`, `scripts/ui_check.py` with `UI_REPO_PICKER=1`.
