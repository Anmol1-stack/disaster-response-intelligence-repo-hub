# Disaster Response Intelligence Repo Hub
**Project and architecture onboarding report**

Welcome to the team. This document takes you from zero to productive: what the project does, which
technologies it uses, how the code fits together, and where the evidence for each claim lives.
For the course view (handout topic → implementation → evidence) see
[docs/course-mapping.md](docs/course-mapping.md).

---

## 1. What is this project?

The **Disaster Response Intelligence Repo Hub** is an AI-powered developer onboarding tool for
**Ushahidi**, a large open-source PHP crisis-mapping platform used during earthquakes, floods and
elections.

During a crisis, a volunteer developer may need to ship a fix within hours with almost no context.
Instead of reading thousands of lines of PHP, they:

- **ask** in plain English (*"Where is an incoming SMS report parsed?"*) and get an answer grounded
  in the retrieved code, with file and line numbers, a diagram and checked citations;
- **search** the code by exact symbol, keyword or path through **Sourcegraph**, pinned to the
  same commit as the index (the semantic search powers Ask and the API);
- **explain** or **refactor** any piece of code with one click;
- see **why** each result was found (score breakdown, ranks).

The same assistant also indexes **this project's own code**, so new teammates can ask about it too.
Around it sits an AI-augmented DevOps toolchain: AI code review, AI-generated tests (from code and
from documentation), an issue-to-patch tool and a CI pipeline.

---

## 2. Technology stack

### Backend and AI
- **Python 3.11, FastAPI + Uvicorn**: the web server (`rag/app.py`) serving the UI and the API.
- **tree-sitter** (PHP and Python grammars): cuts code at real boundaries (methods, functions,
  classes, module-level code) instead of arbitrary character counts.
- **SentenceTransformers `BAAI/bge-base-en-v1.5`**: 768-dimensional embeddings of code and questions.
- **ChromaDB**: the vector database (cosine HNSW), with metadata filters per repository.
  **FAISS** (exact inner-product search) is built from the same stored vectors for the
  architecture analysis.
- **LangChain + Groq**: cloud LLMs for reranking, answers, explanations and refactors. Default
  `qwen/qwen3.8-27b`; `openai/gpt-oss-20b` and `openai/gpt-oss-120b` are selectable. Several keys
  are chained; when all are exhausted a local **Ollama** model (`llama3.2:3b`) writes a short
  answer. Without any LLM the tool still works as a search engine.
- **Sourcegraph** Stream Search API (sourcegraph.com by default, self-hosting documented).

### Frontend
- **HTML / CSS / vanilla JavaScript**, no build step; dark and light themes; responsive down to a
  phone width.
- **marked + DOMPurify** for safe Markdown, **Mermaid** (strict mode) for diagrams,
  **highlight.js** for code and diffs.

### DevOps and testing
- **pytest** (unit tests in seconds, integration tests on a real database inside Docker),
  **Selenium** browser check (`scripts/ui_check.py`), **pytest-cov** coverage.
- **Ruff** linting; **GitHub Actions** CI; **Docker / Compose**; deployment scripts for Ubuntu /
  AWS EC2 (`deploy/`).

---

## 3. How it works

### Phase A: building the index (`rag/ingestion.py`)
1. **Extraction**: `php_extractor.py` (Ushahidi) and `py_extractor.py` (this project) turn each
   file into units: methods and functions (with class, line numbers, calls, parameter types,
   abstract flag), class bodies and module-level code; files without functions become one unit.
2. **Chunking**: `chunking.py` splits long units into overlapping 60-line windows (the embedding
   model reads about 512 tokens) and Markdown docs by heading, and stamps every chunk with its
   `repo` and `commit`.
3. **Embedding and storage**: one repository at a time (`python ingestion.py --repo self`)
   replaces only that repository's chunks; `--rebuild` recreates everything. Today: 5,698 Ushahidi
   chunks (commit `78f81b4`) and 1,821 project chunks (re-indexed 2026-10-22).

### Phase B: answering a question
1. The browser sends the question (and, for a follow-up, the recent conversation) to `/api/ask`.
2. **Semantic search** (`retrieval.py`): the question is embedded with BGE's query instruction and
   the 30 nearest chunks of the selected repository (default: Ushahidi) are fetched. A follow-up
   that refers back ("which use cases call **it**?") adds the previous question to the embedding
   only, never to the filters or identifier matching.
3. **Hybrid ranking**: small bonuses for exact identifier matches, matching words in the code and
   call graph, and real implementations over abstract declarations. **Code Search stops here.**
4. **LLM reranking**: the model reorders the top 25 candidates (320-character previews); results it
   forgets keep their place, so nothing is lost.
5. **Generation** (`generator.py`, prompts from `prompts.py`): the best 3 chunks go into a versioned
   prompt; the model returns JSON (summary, technical details, Mermaid diagram) and cites
   `(SOURCE n)`. Citations are checked against the sources it saw.
6. **Display**: answer, diagram (or a backup built from the retrieved code), grounding badge,
   evidence cards with "why this result", Explain / Suggest refactor, timings, model and prompt
   version.

### Phase C: Sourcegraph (`rag/sourcegraph.py`)
The question is classified (definition, usage, path, keywords), turned into Sourcegraph queries
(`type:symbol EntityExists`, `"Manage Posts"`, ...) pinned to the indexed commit and the indexed
directories, and run against sourcegraph.com until one returns matches. Exact search wins on
"where is X defined" questions; the semantic search wins on paraphrased ones.

### Phase D: measuring quality
- `evaluate.py`: 33 ground-truth questions; MRR@10 and Hit@k for semantic, hybrid and LLM-reranked
  results; flags for every architecture choice (store, candidates, docs, query instruction, repo,
  model).
- `tools/rag_ablation.py`, `tools/sourcegraph_eval.py`, `scripts/model_evals.sh`,
  `tools/compare_models.py`, `scripts/coverage.sh`: ablations, Sourcegraph comparison, model
  comparison, coverage. Every run is saved under `reports/`.

### Phase E: protecting rushed changes
- **CI** (`.github/workflows/ci.yml`): lint and unit tests in about a minute; on pull requests an
  AI review, generated tests for changed modules and one-click Ruff fixes; a Docker build with
  integration tests.
- **AI tools** (`rag/tools/`): `ai_review.py` (review a diff), `generate_tests.py` (tests from code,
  coverage-guided), `doc_tests.py` (tests from documentation: failures reveal doc/code mismatches),
  `ai_fix.py` (issue → retrieved code → patch in a scratch git worktree → tests → report; never
  touches the main tree). Model-written tests run without secrets and without network access.

---

## 4. Safety and operations

- Keys live only in the gitignored `.env`. Model-written code never sees them.
- The LLM endpoints are rate-limited per client and can require a shared token
  (`HUB_ACCESS_TOKEN`) when the service is exposed; see [deploy/README.md](deploy/README.md).
- Explain / Refactor read files only inside the indexed directories of the right repository.
- The UI escapes every server, model and Sourcegraph value; third-party scripts are pinned with
  Subresource Integrity.
- Limitations and data handling: [docs/responsible-ai.md](docs/responsible-ai.md).

---

## 5. Where things are

| Path | What |
|---|---|
| `rag/app.py` | Web server and API |
| `rag/config.py` | All settings (environment-overridable), repositories, models |
| `rag/retrieval.py`, `rag/vectorstore.py` | Search pipeline; FAISS store |
| `rag/llm.py`, `rag/generator.py`, `rag/prompts.py` | LLM key chain, answers / explain / refactor, prompt registry |
| `rag/rag_api.py` | One request end to end (answer, search, stats, explain, refactor) |
| `rag/sourcegraph.py` | Sourcegraph client and query formulation |
| `rag/php_extractor.py`, `rag/py_extractor.py`, `rag/chunking.py`, `rag/ingestion.py` | Building the index |
| `rag/evaluate.py`, `rag/eval/questions.json` | Benchmark |
| `rag/tools/` | AI DevOps tools and evaluation tools |
| `rag/tests/` | Unit, integration and generated tests; fixtures (a PHP and a Python sample repository, recorded Sourcegraph responses) |
| `rag/frontend/` | Web UI |
| `scripts/` | Browser check, coverage, model evaluation, compose smoke test |
| `deploy/` | Ubuntu / EC2 install, CloudFormation, self-hosted Sourcegraph |
| `docs/` | Course mapping, architecture analysis, Sourcegraph, prompts, AI testing, responsible AI, AI tooling, screenshots |
| `reports/` | Every measurement and run log |
| `GEMINI.md`, `AGENTS.md`, `CLAUDE.md`, `.cursor/`, `.gemini/` | Context and commands for AI coding tools |

---

## 6. Your first hour

1. Start the app (`docker compose up --build`, or `docker start drih-app` on the dev VM) and open it.
2. Ask a question from the **Test Dataset** tab; open "why this result" on the evidence.
3. Run the unit tests: `cd rag && python -m pytest -q`.
4. Read [docs/rag-architecture-analysis.md](docs/rag-architecture-analysis.md) and the latest
   `reports/eval/latest.md`.
5. Pick a task, then try `python rag/tools/ai_fix.py --issue "..." --repo self --dry-run` to see what
   the assistant would retrieve for it.

**You are now onboarded. Happy coding!**
