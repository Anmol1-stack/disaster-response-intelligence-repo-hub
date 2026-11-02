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
- Size: this VM (4 CPUs, 5.4 GB RAM) indexes about 3-4K lines a minute. Very large platforms such as
  Sahana Eden (about 25 MB of Python) are out of reach here.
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

## 4. Measurements

Filled in from `reports/` once measured.
