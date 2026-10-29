# Second repository: HOT Tasking Manager — 2026-10-29

What was built, what was measured and how, for the multi-repository feature
(Anmol, 2026-10-29: "implement the multi repo"; then "execute this feature but
right now I don't want it on the UI"). Branch `multi-repo`. Design note:
`docs/multi-repo.md`. Nothing here is deployed to the live site.

## The repository

| | |
|---|---|
| repository | github.com/hotosm/tasking-manager (BSD-2), the Humanitarian OpenStreetMap Team's tool for splitting a disaster area into OpenStreetMap mapping tasks |
| pinned commit | `96c0c17f488c80e19196dbf6625130d793db411c` (develop, 2026-10-15) |
| indexed | `backend/` (Python, FastAPI; migrations left out) + Markdown in `docs/` and the root: 160 code files, 26 doc files, **1,872 chunks** (835 methods, 354 functions, 348 classes, 145 module parts, 189 doc sections, 1 file) |
| not indexed | `frontend/` (React), `tests/`, `migrations/` |
| indexing | 12 min 20 s in the dev container with the live fine-tuned model `models/bge-ushahidi-ft`, code-only text (no summaries); collection now 9,615 chunks (Ushahidi 5,697, Tasking Manager 1,872, this hub 2,046) — `reports/ingestion-tasking-manager-2026-10-29.log` |
| git history | 163 indexed files, 6,689 commits read — `rag/data/git_history_tasking_manager.json` |

## Hidden on the page by request

`config.UI_REPO_PICKER` (env `UI_REPO_PICKER`) is off by default. The page is
then exactly as before: the browser check on the dev app (`drih-app`, :8080)
passed **76 of 76** checks (2 skipped: no LLM calls), including the new
"repository picker hidden" check — `reports/ui-check-2026-10-29.log`,
`reports/ui-2026-10-29/`.

With the switch on, a temporary container on :8001 (`docker run ... -e
UI_REPO_PICKER=1`, same database and checkouts) passed **83 of 83** checks:
the sidebar "Code base" picker lists Ushahidi Platform and HOT Tasking
Manager; picking the Tasking Manager redraws the sample questions, the hero
title, the API Catalog (198 endpoints), the Repository tab and the Test
Dataset tab (24 questions); switching back restores the Ushahidi cards —
`reports/ui-check-picker-2026-10-29.log`, `reports/ui-picker-2026-10-29/`.

## What works for the new repository (API and CLI, `?repo=tasking_manager`)

| feature | result | how |
|---|---|---|
| API Catalog | **198 of 198** endpoints read and resolved to their handler (96 GET, 54 POST, 25 DELETE, 21 PATCH, 2 PUT; 110 need a login, 18 admin-only, 7 optional login, 63 public) | `api_catalog.parse_fastapi_routes`: `backend/routes.py` registry + every `APIRouter` module, `Depends(login_required / admin_only)` recorded as middleware; a commented-out route is skipped |
| Example request | 186 of 198 endpoints have a documentation block; 44 of 77 write endpoints get a request body from its defaults; 172 list their documented status codes; the DTO the handler builds is linked | `api_examples.fastapi_example`: a lenient indentation parser for the Swagger-style docstrings (PyYAML rejects their indentation) |
| Concept Map + Connections | see "Feature coverage" below | hand-written definitions and briefings (`data/concepts_tasking_manager.json`); Python imports as dependency edges, roles controller / service / model / DTO / messaging |
| Scenarios | see "Feature coverage" below | `data/scenarios_tasking_manager.json`; a bare snake_case symbol is a module-level function |
| Impact | callers, endpoints, Python test files, git history, risk | e.g. `MappingService._is_task_undoable`: 1 caller, 6 test files, history present |
| Investigate | the crew's tools search the picked repository (context variable); the agents are told which code base | `investigate.run_investigation(repo=...)` |
| Code Search (Sourcegraph) | `github.com/hotosm/tasking-manager@96c0c17f…` | `app.sourcegraph_target` |
| Test Dataset | `/api/questions?repo=tasking_manager`: 24 questions in 6 categories | `eval/questions_tasking_manager.json` |
| Repository text and prompt facts | `/api/repos` with `data/about_<repo>.json` | the answer prompt's PROJECT FACTS name the picked repository and the others |

## Retrieval benchmark (no LLM)

`python evaluate.py --no-llm --repo tasking_manager [--intent]` in the dev
container; 24 hand-written questions (12 name an identifier or route, 12 are
in everyday words), ground truth = the files whose code answers them.

| system | MRR@10 | Hit@1 | Hit@3 | Hit@5 |
|---|---|---|---|---|
| semantic | **0.904** | 83.3% | 95.8% | 100.0% |
| hybrid (what the API ranks by) | 0.825 | 75.0% | 83.3% | 91.7% |

Same numbers with and without question-type routing (`--intent`). Files:
`reports/eval/2026-10-29-tasking-manager-intent.{json,log}`,
`reports/eval/2026-10-29-tasking-manager-plain.{json,log}`.

Reading of the gap (`docs/multi-repo.md`): the hybrid identifier bonus was
tuned on Ushahidi's long CamelCase names; the Tasking Manager's class names
are everyday words (`Task`, `User`, `Project`), so a question that says
"task" or "team" rewards every chunk of those classes (q8: the `assign_team`
handlers climb above `ProjectAdminService.is_user_action_permitted_on_project`;
q13: `Task.is_mappable` above `docs/validation.md`). The scoring is unchanged
because Ushahidi's measured numbers depend on it; a per-repository weight set
is the thing to try next, measured on both benchmarks. The questions were
written by reading the code, which favours the index; and the model was
fine-tuned on Ushahidi pairs. The proper next step is the Kaggle run
(summaries + a joint fine-tune) for this repository.

## Live LLM check (one batch, 4 questions, key 1, about 25K tokens)

`reports/answer-live-multi-repo-2026-10-29.{md,json}`, dev app, `answer@v5`,
`qwen/qwen3.8-27b`:

| repo | question | evidence | citations | time |
|---|---|---|---|---|
| tasking_manager | How does a mapper lock a task before working on it, and what is written to the task history? | strong | 3 cited, grounded (`task.py`, `mapping_service.py`) | 2.9 s (cache-warm rerank) |
| tasking_manager | How does a user log in with their OpenStreetMap account? | strong | 2 cited, grounded (`authentication.py`, `authentication_service.py`) | 17.7 s |
| tasking_manager | What repository are we working on? | insufficient → answered from the project facts, labelled general knowledge; names the HOT Tasking Manager, the commit and the stack correctly | — | 19.7 s |
| ushahidi | Where is an incoming SMS report parsed? | moderate (as on 2026-10-28) | SMSSync, Sislog, Infobip, Mteja, Africa's Talking controllers | 21.0 s |

## Tests and lint

`python -m pytest -q`: **898 passed**, 19 deselected (integration), 0 failed;
`ruff check .` clean. New: `tests/test_multi_repo.py`
(FastAPI reading, Python dependency edges, Python symbols in scenarios,
examples from docstrings, per-repository concepts and benchmarks, the
repository endpoints, the picker switch, the data files).

## Feature coverage (`tools/feature_coverage.py --repo ushahidi --repo tasking_manager`)

`reports/feature-coverage-multi-repo-2026-10-29.{md,json}`, from the dev app, no LLM:

| measure | Ushahidi | Tasking Manager |
|---|---|---|
| scenarios (stories / steps, all located in the index) | 4 stories, 33 steps, 33 located, 6 of 6 route steps found | 4 stories (map a task, validate mapped tasks, create a flood project, OSM sign-in), 35 steps, 35 located, 4 of 4 route steps found |
| API catalog endpoints | 215 | 198 |
| write endpoints with a request body | 70 of 83 (49 from a Behat test, 21 from the rules) | 44 of 77 (from the handlers' documentation blocks) |
| endpoints with expected status codes | 136 (from the tests) | 172 (documented) |
| concept map | 10 concepts, 32 briefings (LLM-written 2026-10-27) | 10 concepts with 26 sub-concepts, 36 briefings (hand-written by an agent, every "start here" location verified by `ast`), 0 backend files outside a concept |
| code map | 1,417 files, 5,866 references, 53 concept links, 234 files in no concept | 160 files, 1,416 references, 73 concept links, 0 files in no concept |

The Ushahidi code map grew from 1,384 to 1,417 files because the graph now
reads every indexed folder of a repository (`config/`, `routes/`,
`bootstrap/` were left out before); the route files finally take part as
"Routes" nodes. Everything else about Ushahidi is unchanged.

## Hidden on the page since later the same day

Anmol also asked (2026-10-29) to hide the Investigate tab, the Scenarios tab
and the Concept Map's explanation pages on localhost; the Connections view
stays. `config.UI_HIDDEN_FEATURES` (default all three) renders
`<body data-hidden="...">` and the CSS hides them; the code, the API, the
tests and every number above stay as they are, `UI_HIDDEN_FEATURES=""` shows
them again. Verified by the browser check with the new "hidden as configured"
checks: **63 of 63 pass**, 5 skipped (the three hidden features and the two
LLM clicks of `--no-ask`), no console errors — `reports/ui-check-2026-10-29b.log`,
screenshots in `reports/ui-2026-10-29b/`.
