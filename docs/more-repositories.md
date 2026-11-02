# More disaster-response repositories (2026-11-02)

Anmol's question: can the hub work for **any** disaster or rescue repository just by giving its name,
the way it works for Ushahidi, or only for selected repositories that get the same treatment as
Ushahidi? And if it cannot be fully automatic, add at least two more repositories with the same
features.

## 1. Feasibility: what works for any repository, and what needs work per repository

The hub's features fall into three groups.

| Group | Features | For a new repository |
|---|---|---|
| **Automatic** for any repository in a supported language (PHP or Python; Markdown docs) | Indexing (Tree-sitter units, the fine-tuned embedding model, ChromaDB), **Ask** (search, rerank, grounded answer with citations and diagram), **Explain / Refactor / Why this result**, **Impact** (callers, tests, risk), **Connections** (import graph, blast radius), git history, **Investigate** (rule-based trace and the AI crew), the **AI Assistants** MCP tools | Add a `config.REPOS` entry (URL, pinned commit, which folders hold the code) and run `ingestion.py --repo <name>`: about 10-15 minutes on this VM for a 25-40K-line backend |
| **Per web framework** (written once per framework, then automatic) | **API Catalog** (endpoint → handler), **Example request**, the endpoints that reach a method in Impact | Readers exist for Laravel (Ushahidi), FastAPI (Tasking Manager, Drone TM) and, since today, Litestar (Field TM). Django, Flask, Express, Spring ... would each need a reader first |
| **Hand-curated per repository** (knowledge, not code) | **About page** (what the system is, sample questions), **Concept Map explanations**, **Scenarios** (crisis stories through the code), the **benchmark** that measures search accuracy | Written by reading the code; every file, symbol, line and route is checked by unit tests against the checkout |

So the answer is: **typing a repository name gives the automatic group straight away** (for PHP and
Python code). The framework group works without extra effort when the framework already has a
reader. The curated group needs a few hours of writing per repository, which is what makes the
Ushahidi experience as good as it is. The hub's architecture is the same for every repository;
what differs is the knowledge.

Limits found while doing it:
- Languages: JavaScript / TypeScript, Java, Go and C# have no extractor yet, so their code would be
  indexed as plain text at best.
- Size: on this VM (4 CPUs, 5.4 GB RAM) a backend of 25-40K lines indexes in roughly 10-15 minutes
  (the Tasking Manager, 38K lines, took about 12). Very large platforms such as Sahana Eden (about 25 MB of
  Python) are out of reach here.
- Sourcegraph (Code Search) only knows repositories that sourcegraph.com indexes; smaller ones may
  return nothing there, while the hub's own search still works.

## 2. Candidates (searched 2026-11-02)

| Repository | What it is | Backend | Decision |
|---|---|---|---|
| ushahidi/platform | crisis reports from SMS, web, social media | Laravel (PHP) | already in the hub |
| hotosm/tasking-manager | volunteers map a disaster area task by task | FastAPI | already in the hub (2026-10-29) |
| **hotosm/drone-tm** | volunteers fly drones over a disaster area for fresh imagery | FastAPI | **added** (`drone_tm`) |
| **hotosm/field-tm** | field teams collect data on the ground (ODK, QField) | Litestar | **added** (`field_tm`), with a new Litestar reader |
| IFRCGo/go-api | the Red Cross / Red Crescent emergency operations platform | Django REST | next candidate: needs a Django reader; about 3 times bigger |
| sahana/eden | emergency management framework | web2py | too big for this VM (25 MB of Python) |
| hackathon projects (RescueRadar, Ro Help, disaster-monitoring, afetharita) | small relief apps | Django | not maintained or too small to be representative |

## 3. What was done for the two new repositories

- `config.REPOS["drone_tm"]` and `["field_tm"]`: pinned commits, backend folder `src/backend`
  (`chunking.find_files` and `rag_api.repo_file_allowed` now accept a nested include folder),
  `python_root` for their imports, `test_dirs` for Impact, `route_prefixes` for Drone TM.
- API Catalog: the FastAPI reader now follows multi-name imports, routers imported directly and
  prefixes held in variables; a new Litestar reader follows `Router(path, route_handlers)` through
  lists, imports and nested routers. Typed parameters (`{project_id:int}`) are shown plain.
- Indexed with the same fine-tuned model; git history files for Impact.
- About page, concept map with briefings, scenarios and a benchmark per repository.
- Tests: `rag/tests/test_more_repos.py`.

## 4. Measurements (2026-11-02, dev VM, all from `reports/`)

| | Drone TM | Field TM |
|---|---|---|
| Indexed (files / chunks) | 129 / 1,800 | 145 / 1,713 |
| API catalog endpoints (all mounted) | 93 | 71 |
| Write endpoints with an example body (from the request model) | 17 of 45 | 2 of 31 (mostly HTML form posts) |
| Concept map: concepts / dependency links | 11 / 293 | 11 / 427 |
| Scenarios (steps found in the index) | 5 (47 of 47) | 5 (45 of 45) |
| Benchmark, no LLM: hybrid MRR@10 / Hit@1 / Hit@5 | **0.859** / 79.2% / 91.7% | **0.867** / 83.3% / 91.7% |
| Live AI answer (one question) | grounded, 3 of 3 citations valid, 5.2 s | grounded, 3 of 3 citations valid, 53.1 s |
| Code Search (sourcegraph.com) | not indexed there: the page says so | not indexed there: the page says so |

For comparison (same no-LLM benchmark): Ushahidi 0.727, Tasking Manager 0.825.

Reports: `reports/eval/2026-11-02-drone-tm-benchmark.json`, `reports/eval/2026-11-02-field-tm-benchmark.json`,
`reports/feature-coverage-drone-field-2026-11-02.md`, `reports/answer-live-more-repos-2026-11-02.json`,
`reports/ui-check-2026-11-02.log` (117 of 117, every code base through the picker, one live AI question),
`reports/mobile-api-contract-2026-11-02.md` (42 of 42 replies match the app's expectations, all four code bases),
`reports/ingestion-drone-field-2026-11-02.log`, `reports/ingestion-drone-tm-images-2026-11-02.log`.

Found and fixed on the way: Drone TM's `app/images` package was excluded by a shared "images" exclude
(now indexed); Code Search scoped every repository to Ushahidi's folders (the Tasking Manager's backend was
invisible to it); the Example request endpoint refused HEAD routes (422); the dependency map could not resolve
imports written from `src/backend`; the page and the app introduced a documented body as "no example body".
