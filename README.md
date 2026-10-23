# Disaster Response Intelligence Repo Hub

An AI onboarding assistant for the [Ushahidi](https://github.com/ushahidi/platform) crisis-mapping
platform. A volunteer developer pulled into a crisis can ask *"where is an incoming SMS report
parsed?"* and get the exact files and line numbers, a grounded explanation and an architecture
diagram in seconds, search the code semantically and through Sourcegraph, and rely on an AI-assisted
CI pipeline for rushed changes.

Built as the project of an **AI DevOps** course: [docs/course-mapping.md](docs/course-mapping.md)
maps every handout topic and course outcome to the code and the saved measurements.

![Code Search with the Sourcegraph panel](docs/screenshots/ui-sourcegraph.png)

## What it does

| | |
|---|---|
| **Ask** | Plain-English questions → summary, technical details, a Mermaid diagram and the code that was *actually retrieved* as evidence (file, lines, GitHub link pinned to the indexed commit). Follow-up questions keep the conversation. Each `(SOURCE n)` citation is checked against the sources the model saw and links to its evidence card. |
| **Code Search** | Local semantic + identifier search (about 0.1 s, no LLM) next to a **Sourcegraph** panel that turns the question into an exact keyword / symbol / path query on sourcegraph.com. |
| **Explain / Suggest refactor** | On every evidence item: an LLM explanation of the chunk, or one small refactor as a unified diff. Model and prompt version are shown with the result. |
| **Why this result** | Per-result score breakdown: semantic similarity, identifier / code / structural matches, implementation bonus, semantic → hybrid → final rank, and whether the LLM reranker moved it. |
| **Two repositories** | Ushahidi (PHP, 5,698 chunks) and this project's own code (Python, 1,821 chunks), with a repository filter everywhere. |
| **Never goes dark** | Groq keys are tried in order, then a local Ollama model; with no LLM at all the app still returns search results with a clear warning. |
| **AI DevOps tools** | `ai_review.py` (AI code review), `generate_tests.py` (test generation, coverage-guided), `doc_tests.py` (tests from documentation), `ai_fix.py` (issue → patch on a scratch branch → tests), `compare_models.py` (LLM comparison). |
| **Measured, not claimed** | A 33-question ground-truth benchmark, retrieval ablations, Sourcegraph vs RAG, model comparison and coverage reports, all saved under `reports/`. |

## Results (2026-10-21)

| Measurement | Result | Report |
|---|---|---|
| Retrieval without LLM (Ushahidi, 33 questions) | semantic MRR@10 0.587 · hybrid **0.614** (Hit@1 51.5%, Hit@5 75.8%) | `reports/eval/latest.md` |
| + LLM reranking of the top 25 (`qwen/qwen3.8-27b`) | **MRR@10 0.853**, Hit@1 78.8%, Hit@3 87.9%, Hit@5 97.0%, no failed reranks | `reports/model-rerank-comparison-2026-10-21.md` |
| Same rerank with other models | `openai/gpt-oss-20b` 0.840 · `openai/gpt-oss-120b` 0.845 (higher Hit@1 81.8%, but Hit@5 only 84.8–87.9%); ~21–23 s per question each | `reports/model-rerank-comparison-2026-10-21.md` |
| Sourcegraph (sourcegraph.com) on the same questions | MRR@10 0.543 overall; 0.924 on "where is X defined", 0.265 on paraphrased questions | `reports/sourcegraph-vs-rag-2026-10-21.md` |
| Vector store: Chroma HNSW vs FAISS exact | hybrid MRR@10 0.586 vs 0.571; 5 ms vs 3 ms per vector query | `reports/rag-ablation-2026-10-21.md` |
| Repository filter | all repositories 0.586 → Ushahidi only 0.614 (measured on 2026-10-21 with the earlier 663-chunk index of this project, whose reports quote the benchmark questions) | `reports/rag-ablation-2026-10-21.md` |
| Unit-test line coverage | 92.6% (743 tests, 2026-10-22); the 63 LLM-generated tests add 2 statements over the hand-written suite | `reports/coverage-2026-10-22.md` |
| Browser check (Selenium, headless Firefox) | 53 checks pass, including one real question (answer in 3.0 s, all 3 citations grounded, diagram), Explain, CSP/SRI headers and a 390 px phone viewport | `reports/ui-check-2026-10-23.log`, `scripts/ui_check.py` |

## How it works

```text
Ushahidi @78f81b4 (PHP + docs)        this project (Python + docs)
        │  php_extractor.py                 │  py_extractor.py         tree-sitter units
        └────────────┬──────────────────────┘
                     │  chunking.py: 60-line windows, markdown by heading, repo + commit metadata
                     ▼
   ingestion.py --repo NAME ──► BGE embeddings ──► ChromaDB (7,519 chunks, cosine)
                                                    └─ vectorstore.py: FAISS view for analysis

Question ──► retrieval.py   (repo filter, default: ushahidi)
               1. vector search (30 candidates, BGE query instruction)
               2. hybrid score = similarity + identifier / code / structural / implementation bonuses
               3. LLM rerank of the top 25 (llm.py, model selectable)  ── GET /api/search stops at 2
         ──► generator.py + prompts.py: top 3 chunks → JSON {simple, technical, diagram}, citations checked
         ──► UI: answer, diagram, evidence with "why", Explain / Refactor

Question ──► sourcegraph.py: intent → Sourcegraph query (symbol / content / path) ──► sourcegraph.com
```

Details: [docs/rag-architecture-analysis.md](docs/rag-architecture-analysis.md) ·
[docs/sourcegraph.md](docs/sourcegraph.md) · [docs/prompt-engineering.md](docs/prompt-engineering.md)

## Getting started

### Docker (recommended)

```bash
git clone https://github.com/Anmol1-stack/disaster-response-intelligence-repo-hub.git
cd disaster-response-intelligence-repo-hub
echo "GROQ_API_KEY=gsk_..." > .env    # optional; GROQ_API_KEYS=k1,k2 for a key chain
docker compose up --build             # http://localhost:8000  (PORT=8001 docker compose up for another port)
```

The first start fetches Ushahidi at the pinned commit and builds the vector database into the
`rag-data` volume (20–40 min on CPU); later starts are instant. `/healthz` reports
`database_ready`. AWS EC2 or any Ubuntu VM: [deploy/README.md](deploy/README.md).

### Local Python

Requires **Python 3.11** (3.10–3.12 work).

```bash
python -m venv .venv && source .venv/bin/activate
cd rag
pip install torch==2.14.1 --index-url https://download.pytorch.org/whl/cpu
pip install -r requirements.txt

git clone https://github.com/ushahidi/platform.git ../ushahidi
git -C ../ushahidi checkout 78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382

python ingestion.py              # every configured repository (~35 min on CPU, once)
python ingestion.py --repo self  # re-index only this project's own code (~3 min)
python check_db.py               # chunks per repository and type
python app.py                    # http://localhost:8000
```

### Viewing the UI from a laptop (VM setups)

On the development VM the app runs in the container `drih-app` on **port 8080**. In VS Code
(Remote-SSH) open the **PORTS** panel → **Forward a Port** → `8080`, then browse
`http://localhost:8080` on the laptop. Without VS Code, add a VirtualBox NAT rule
(TCP, host 8080 → guest 10.0.2.15:8080).

## API

| Endpoint | Purpose |
|---|---|
| `POST /api/ask` `{question, history?, repo?, model?}` | Answer with evidence: `answer` (simple, technical, diagram_type, diagram_code, `citations`), `sources` (file, lines, `why`, `in_prompt`), `llm_model`, `prompt_version`, `retrieval_query`, `retrieval_context` (previous turn used for a follow-up's embedding), `warning`, `timings` |
| `GET /api/search?q=&k=&repo=&why=` | Instant search, no LLM; `why=true` adds the score breakdown |
| `GET /api/sourcegraph?q=&k=` | Sourcegraph search with the formulated query, attempts and deep links |
| `POST /api/explain` `{chunk_id \| file+start_line, question?, model?}` | Markdown explanation of one chunk |
| `POST /api/refactor` `{chunk_id \| file+start_line, goal?, model?}` | One refactor as a unified diff + rationale |
| `GET /api/stats` | Chunks per repository, vector store, models, prompt versions, pinned commits |
| `GET /healthz` | Liveness + `database_ready` |

`repo` is `ushahidi` (default), `self` or `all`. Errors: 422 bad input / unknown model or
repository, 404 unknown chunk, 502 LLM or Sourcegraph unavailable, 503 database not built.

## Testing and evaluation

```bash
cd rag
pip install -r requirements-dev.txt
ruff check .
pytest                          # 759 unit tests in seconds, no ML libraries needed
pytest -m integration           # real ChromaDB + embedding model (in Docker: see AGENTS.md)
cd .. && .venv/bin/python scripts/ui_check.py docs/screenshots/ui --no-ask   # browser check (Firefox)
scripts/coverage.sh             # coverage with / without the generated tests
```

| Evaluation | Command |
|---|---|
| Retrieval benchmark (33 questions) | `python evaluate.py [--no-llm] [--repo ushahidi] [--model ID] [--store faiss] [--candidates N] [--no-docs] [--label TEXT]` |
| Retrieval ablations | `python tools/rag_ablation.py` |
| Sourcegraph vs RAG | `python tools/sourcegraph_eval.py [--llm] [--questions 1,8,31]` |
| LLM rerank, one run per model | `scripts/model_evals.sh` |
| Model answer quality (latency, JSON validity, citations) | `python tools/compare_models.py --questions 1,8,23,31 --models qwen/qwen3.8-27b,openai/gpt-oss-20b` |

Every run is saved under `reports/` (JSON + Markdown).

## AI DevOps tools

```bash
cd rag
python tools/ai_review.py --base origin/main                  # AI review of a diff
python tools/generate_tests.py --changed                      # regression tests for changed modules
python tools/generate_tests.py --all --uncovered ../reports/coverage/without-generated.json
python tools/doc_tests.py sourcegraph.py --docs ../docs/sourcegraph.md   # tests from documentation
python tools/ai_fix.py --issue "..." --repo self [--dry-run]  # issue → patch in .ai-fix/<slug>, tests run there
```

Assessment of these tools: [docs/ai-testing-evaluation.md](docs/ai-testing-evaluation.md).
Developer CLIs and editors (Gemini CLI commands, Cursor rules, Claude Code):
[docs/ai-tooling.md](docs/ai-tooling.md), [GEMINI.md](GEMINI.md), [AGENTS.md](AGENTS.md).

## CI

`.github/workflows/ci.yml` runs on every push and pull request:

1. **Lint and unit tests** (about a minute), plus a ground-truth check against the pinned Ushahidi commit.
2. **AI safety net** (pull requests): AI review of the diff, generated regression tests for changed
   modules, Ruff fixes as one-click suggestions. Needs the `GROQ_API_KEY` repository secret;
   advisory, never blocks a merge.
3. **Docker build and integration tests.**

## LLM providers

```text
Groq key 1 → key 2 → key 3 → key 4 → local Ollama model (llama3.2:3b)
```

Keys live in `.env` (gitignored): `GROQ_API_KEYS=k1,k2,...`, `OLLAMA_MODEL=llama3.2:3b`. A
rate-limited key hands over to the next one; a rejected key is skipped. The local model writes a
short plain-text answer only (about 85 s on the VM's CPU) and is refused for refactoring.
Selectable models (`LLM_MODELS`): `qwen/qwen3.8-27b` (default), `openai/gpt-oss-20b`,
`openai/gpt-oss-120b`, `ollama:llama3.2:3b`.

## Project structure

```text
rag/
  app.py               FastAPI: page + API
  config.py            settings (env-overridable, loads ../.env), repositories, models
  php_extractor.py     tree-sitter PHP units        py_extractor.py   tree-sitter Python units
  chunking.py          chunks + metadata            ingestion.py      per-repository ingestion
  retrieval.py         hybrid search, repo filter   vectorstore.py    FAISS store (analysis)
  llm.py               key chain, model selection   prompts.py        versioned prompt registry
  generator.py         answers, citations, explain, refactor
  rag_api.py           one request end to end       sourcegraph.py    Sourcegraph client + query formulation
  evaluate.py          benchmark                    eval/questions.json  33 ground-truth questions
  tools/               ai_review, generate_tests, doc_tests, ai_fix, compare_models,
                       rag_ablation, sourcegraph_eval, coverage_report, tag_repo
  tests/               unit + integration tests, tests/generated/ (LLM-written)
  frontend/            web UI (vanilla JS, no build step)
docs/                  course mapping, architecture, Sourcegraph, prompts, testing, responsible AI, tooling
deploy/                Ubuntu / EC2 install script, AWS CloudFormation, self-hosted Sourcegraph
scripts/               ui_check.py, coverage.sh, model_evals.sh, smoke_test_compose.sh
reports/               every measurement and run log
```

## Notes for the next phase

- **GitHub:** this repository (`Anmol1-stack/...`) is private; set the `GROQ_API_KEY` repository
  secret to enable the AI safety-net job.
- **Sourcegraph:** anonymous use of sourcegraph.com is throttled after bursts; set
  `SOURCEGRAPH_TOKEN`, or self-host ([deploy/sourcegraph.md](deploy/sourcegraph.md)).
- **More models:** Code Llama / StarCoder2 / DeepSeek Coder can join `compare_models.py` through
  Hugging Face providers (`HF_TOKEN`) or Ollama; not run here (disk and RAM limits).
- **AWS:** `deploy/aws-cloudformation.yml` and `deploy/install_on_ubuntu.sh` need an AWS account.
- **Responsible use:** [docs/responsible-ai.md](docs/responsible-ai.md).
