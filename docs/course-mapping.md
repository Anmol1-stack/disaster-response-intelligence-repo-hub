# Course mapping — AI DevOps project

**Project:** Disaster-Response Repo Intelligence Hub — an AI assistant that lets a volunteer developer
understand the [Ushahidi](https://github.com/ushahidi/platform) crisis-mapping codebase in minutes
during an emergency, plus an AI-augmented CI pipeline for rushed changes.

This page maps every topic and course outcome of the handout to what in this repository
demonstrates it, and to the evidence a reviewer can check (files, saved measurements,
commands, screenshots). Everything listed was run on the development VM unless the
status column says otherwise.

Repository: `github.com/Anmol1-stack/disaster-response-intelligence-repo-hub`.
Indexed code: Ushahidi at the pinned commit `78f81b4` (5,698 chunks) and this project's own
code (1,821 chunks since the 2026-10-22 re-index), 7,519 chunks in total. The retrieval
measurements below were taken on 2026-10-21 with the earlier 663-chunk index of this project;
the Ushahidi part, which every benchmark question targets, is unchanged.

## 1. Course outcomes

| Outcome | What demonstrates it | Evidence |
|---|---|---|
| **CO1** — understand the foundations and tools of AI code intelligence | Embedding-based retrieval, hybrid scoring, LLM reranking and answer generation built from first principles and measured; several LLMs compared on the same benchmark; limitations documented | `docs/rag-architecture-analysis.md`, `docs/responsible-ai.md`, `reports/rag-ablation-2026-10-21.md`, `reports/model-rerank-comparison-2026-10-21.md` |
| **CO2** — apply tools for intelligent code search, navigation, testing and automation | Sourcegraph integration with natural-language query formulation, cross-repository semantic search, AI test generation with coverage measurement, AI review and issue-to-patch automation in CI | `rag/sourcegraph.py`, `docs/sourcegraph.md`, `reports/sourcegraph-vs-rag-2026-10-21.md`, `rag/tools/`, `.github/workflows/ci.yml`, `docs/ai-testing-evaluation.md` |
| **CO3** — create AI-augmented software-engineering workflows | A working RAG pipeline (LangChain + ChromaDB, FAISS as an analysed alternative) behind a web app and API; a code Q&A bot with citations and follow-ups; documentation-grounded answers; AI tools wired into GitHub Actions and developer CLIs | `rag/`, `rag/frontend/`, `docker-compose.yml`, `docs/ai-tooling.md`, `GEMINI.md`, `.gemini/commands/`, `.cursor/rules/` |

## 2. Handout topics

| # | Handout topic | Implementation in this project | Evidence | Status |
|---|---|---|---|---|
| 1 | Scope and trends of AIDevOps | Section 3 below maps AI into every DevOps stage of this project; the project brief (crisis-time onboarding) is the motivating case | `PROJECT_REPORT.md`, this page | Done |
| 2 | Prompt engineering for code completion and refactoring | Versioned prompt registry (`answer` v1/v2, `rerank`, `explain`, `refactor`, `local_answer`, `query_formulation`) with the technique of each prompt recorded; **Explain** and **Suggest refactor** (unified diff) on every evidence item | `rag/prompts.py`, `rag/generator.py`, `docs/prompt-engineering.md`, `reports/llm-layer-live-2026-10-21.md` | Done, live-checked |
| 3 | Evaluate the capabilities of different code models | Same 33 questions reranked by each available model; answer quality (JSON validity, grounded citations, latency) on a subset; local Llama 3.2 3B as the offline fallback; Code Llama / StarCoder2 / DeepSeek Coder pluggable through Ollama or Hugging Face providers | `scripts/model_evals.sh`, `rag/tools/compare_models.py`, `reports/model-rerank-comparison-2026-10-21.md`, `reports/model-comparison-*.md` | Done for the Groq models; Code Llama / StarCoder2 not run (disk and RAM limits, see the report) |
| 4 | Set up Sourcegraph for semantic code navigation and query formulation | Sourcegraph Stream-API client pinned to the indexed commit; rule-based natural-language → Sourcegraph query formulation (definition / usage / path / keyword intents) with an LLM variant; `/api/sourcegraph` and the Code Search tab (Sourcegraph only since 2026-10-27; the local index was compared with it in the benchmark); self-hosting files | `rag/sourcegraph.py`, `docs/sourcegraph.md`, `deploy/sourcegraph.md`, `docker-compose.sourcegraph.yml`, `reports/sourcegraph-vs-rag-2026-10-21.md` | Done against sourcegraph.com; self-hosted instance documented, not run (RAM) |
| 5 | LLM-powered code understanding across repositories | Multi-repository index (Ushahidi PHP + this project's Python, tree-sitter extractors for both), repository filter in the API and CLI (`?repo=`, `--repo`; the web UI searches Ushahidi only since 2026-10-25), per-repository ingestion without rebuilding the others | `rag/ingestion.py --repo`, `rag/py_extractor.py`, `rag/retrieval.py`, `reports/ingestion-self-2026-10-21.log` | Done |
| 6 | Analyse RAG architectures and their accuracy implications | Seven retrieval configurations measured on the benchmark: vector store (Chroma HNSW vs FAISS exact), candidate count, documentation chunks, query instruction, repository filter; plus semantic vs hybrid vs LLM-reranked | `rag/tools/rag_ablation.py`, `rag/vectorstore.py`, `rag/evaluate.py`, `reports/rag-ablation-2026-10-21.md`, `docs/rag-architecture-analysis.md` | Done |
| 7 | Build and refine a code Q&A bot with LangChain | LangChain + Groq answers grounded in retrieved code; follow-up questions with conversation history; citation check and grounding badge; key chain with local fallback; 33-question ground-truth benchmark | `rag/rag_api.py`, `rag/generator.py`, `rag/llm.py`, `rag/eval/questions.json`, `reports/eval/` | Done |
| 8 | Evaluate AI-based testing tools for coverage and usefulness | LLM-generated regression tests (the CodiumAI/Codeium role), line coverage measured with and without them, coverage-guided generation (`--uncovered`) | `rag/tools/generate_tests.py`, `scripts/coverage.sh`, `reports/coverage-2026-10-21.md`, `docs/ai-testing-evaluation.md` | Done |
| 9 | GitHub Actions with AI-enhanced CI/CD | Lint + unit tests in about a minute, an AI safety-net job on pull requests (AI review + generated tests + one-click Ruff fix suggestions), Docker build with end-to-end tests | `.github/workflows/ci.yml`, `rag/tools/ai_review.py` | Runs green on the team repository (2026-10-07); wiring to the new repository is the next step |
| 10 | End-to-end DevOps workflows with Sweep.dev and other AI automation | Sweep's GitHub bot is discontinued, so its role is rebuilt: `ai_fix.py` turns an issue into a patch on a scratch git worktree and runs the tests; `ai_review.py` reviews diffs | `rag/tools/ai_fix.py`, `rag/tools/ai_review.py`, `reports/ai-fix-*.md`, `reports/ai-review-*.md` | Done |
| 11 | Integrate RAG pipelines into DevOps toolchains for retrieval and resolution | The same retrieval API serves the web app, the CLI, the Gemini CLI commands, `ai_fix.py` (retrieval for the patch) and the evaluation tools | `rag/app.py`, `.gemini/commands/hub/`, `rag/tools/ai_fix.py` | Done |
| 12 | AI ethics, limitations and interpretability | "Why this result" score breakdown per evidence item, citation grounding badge, evidence always taken from retrieval (never from the LLM), model and prompt version shown with each answer; limitations and data handling written up | `rag/rag_api.py` (`score_breakdown`, `check_citations`), `docs/responsible-ai.md` | Done |
| 13 | Applications of Gemini CLI, V0.dev, Cursor and Sourcegraph | Project context files and custom commands for Gemini CLI, Cursor rules, Claude Code instructions, Sourcegraph integration; V0.dev discussed as a prototyping option | `GEMINI.md`, `.gemini/commands/hub/*.toml`, `.cursor/rules/project.mdc`, `CLAUDE.md`, `AGENTS.md`, `docs/ai-tooling.md` | Done (V0.dev: written analysis, not used) |

## 3. AI across the DevOps lifecycle of this project

| Stage | Where AI helps here | Human control point |
|---|---|---|
| Plan / understand | Ask the hub "where is X", follow-up questions, Explain on any chunk | The evidence list shows the exact files and lines used |
| Code | Suggest refactor (unified diff), Cursor / Gemini CLI with project rules | Diffs are shown, never applied by the web app |
| Build | Docker image with the embedding model baked in | Pinned dependencies, reproducible build |
| Test | Generated regression tests, coverage-guided generation | Generated tests are kept only if they pass; reviewed before commit |
| Review / merge | AI review of the PR diff, Ruff fix suggestions | Advisory only: the AI job never blocks a merge |
| Resolve incidents | `ai_fix.py`: issue → retrieved code → patch on a scratch branch → tests → report | A person reviews the branch before anything is merged |
| Operate | Health check, statistics endpoint, key chain with local fallback, search-only mode | Degrades to plain search instead of failing |

## 4. Measured results at a glance

| Measurement | Result | Source |
|---|---|---|
| Retrieval on 33 ground-truth questions (Ushahidi, no LLM) | semantic MRR@10 0.587, hybrid 0.614 (Hit@1 51.5%, Hit@5 75.8%) | `reports/eval/latest.md` |
| With LLM reranking (`qwen/qwen3.8-27b`, top 25, 2026-10-21) | MRR@10 0.853, Hit@1 78.8%, Hit@3 87.9%, Hit@5 97.0%; no failed reranks; ~23 s per question | `reports/eval/2026-10-21-model-qwen-qwen3-8-27b.json` |
| Sourcegraph (sourcegraph.com) on the same questions | MRR@10 0.543, Hit@1 51.5%; 0.924 on "where is X defined" questions, 0.265 on paraphrased ones | `reports/sourcegraph-vs-rag-2026-10-21.md` |
| Reranking model comparison (33 questions, same retrieval) | `qwen/qwen3.8-27b` 0.853 / Hit@5 97.0%; `openai/gpt-oss-120b` 0.845 / 87.9%; `openai/gpt-oss-20b` 0.840 / 84.8%; the GPT-OSS models win Hit@1 (81.8% vs 78.8%) but sometimes push the right file out of the top 10 | `reports/model-rerank-comparison-2026-10-21.md` |
| Sourcegraph with LLM-written queries instead of the rules | MRR@10 0.472 (better on 2 questions, worse on 6): the rule-based formulation stays the default | `reports/sourcegraph-vs-rag-llm-2026-10-21.md` |
| Chroma HNSW vs FAISS exact search | hybrid MRR@10 0.586 vs 0.571 (one question differs); 5 ms vs 3 ms per vector query | `reports/rag-ablation-2026-10-21.md` |
| Repository filter (cross-repository noise) | all repositories 0.586 → Ushahidi only 0.614 hybrid MRR@10 | `reports/rag-ablation-2026-10-21.md` |
| Live LLM tools | explain 1.8 s, refactor 1.0 s (valid diff), follow-up answer 1.6 s (valid JSON, all citations grounded) | `reports/llm-layer-live-2026-10-21.md` |
| Latency target from the brief (< 60 s) | retrieval ~0.1 s per question; answers in seconds | `reports/eval/` |

## 5. Project-based learning criteria

| Criterion | How the project meets it |
|---|---|
| Application-oriented learning | A working system used on a real 1,400-file codebase, not a toy example |
| Demonstrable outcome | Web app + API in Docker (`docker compose up`), deployment script and AWS template in `deploy/` |
| Team feasibility | Clear module boundaries: retrieval/data, LLM layer, web UI, tools/CI, evaluation, documentation |
| Assessability | Ground-truth benchmark, saved reports for every measurement, automated tests (unit, integration, browser), the demo script below |

## 6. Ten-minute demo script

1. `docker ps` shows the `drih-app` container; open `http://localhost:8080` (VS Code PORTS tab forwards 8080 to the laptop).
2. The status panel shows both indexed repositories, the vector store and the LLM models.
3. **Code Search** tab: "where is an incoming SMS report parsed" — local semantic results (SMSSync / Sislog controllers) appear in about 0.1 s; the Sourcegraph panel shows how it formulated the question: `incoming sms report parsed` found nothing, so it relaxed the query to `incoming sms` and returned `TwilioController.php`.
4. Switch the repository filter to **self** and search "how are rate limits retried" — the hub finds its own `rag/llm.py` (the rate-limit handling of the Groq key chain).
5. **Ask** tab: "Where is the EntityExists contract defined?" — answer with a diagram, a grounding badge and clickable `(SOURCE n)` citations.
6. Ask a follow-up: "which use cases call it?" — the retrieval query shown below the answer includes the earlier question.
7. Open **why this result** on an evidence item: similarity, identifier matches, hybrid and final rank, whether the LLM reranker moved it.
8. Click **Explain**, then **Suggest refactor** on the same item: Markdown explanation and a unified diff, each with the model and prompt version.
9. In a terminal: `python rag/tools/ai_fix.py --issue "..." --repo self --dry-run` shows the retrieved files and the prompt; the saved report shows a full run.
10. Open `reports/` for the measurements: benchmark, ablation, Sourcegraph comparison, model comparison, coverage.

## 7. Likely viva questions

1. **Why hybrid scoring on top of vector search?** Code questions often name identifiers; the hybrid score adds small bonuses for exact identifier, code and call-graph matches. Measured: MRR@10 0.587 → 0.614 for Ushahidi questions (0.425 → 0.586 across all repositories).
2. **What does the LLM reranker add, and at what cost?** It reorders the top 25 candidates: MRR@10 0.614 → 0.853 on the benchmark (Hit@5 97%), for about 2–3K tokens and ~20 s per question with a reasoning model.
3. **Why does Sourcegraph lose overall but win on some questions?** It is exact: excellent when the question names a symbol (MRR 0.924 on definition questions), weak on paraphrases (0.265). It won on three permission questions through exact phrases such as `"Manage Posts"`.
4. **Why not FAISS in production?** On this corpus it was not more accurate (0.571 vs 0.586), and Chroma also stores the documents and metadata needed for filters; FAISS was faster (3 vs 5 ms) but the question embedding dominates latency.
5. **How do you stop hallucinated evidence?** Evidence cards always come from retrieval, not from the model; citations are checked against the sources the model actually saw; the grounding badge flags invalid citation numbers.
6. **What happens when the Groq keys are rate-limited?** Four keys are tried in order, then the local Llama 3.2 3B model writes a short answer; without any LLM the app returns search results only.
7. **How is the index kept correct?** Ushahidi is pinned to one commit; each repository is re-ingested on its own (`ingestion.py --repo NAME`), and the ground-truth test checks every expected file exists at that commit.
8. **How do you know the generated tests are useful?** Line coverage is measured with and without them (`reports/coverage-2026-10-21.md`), and only tests that pass are kept.
9. **What are the limits of the AI fix tool?** It works on a scratch git worktree, refuses patches outside the repository, never commits, and needs a human review of the branch.
10. **What data leaves the machine?** Questions and code snippets go to Groq (cloud LLM) and search queries to sourcegraph.com; keys stay in a gitignored `.env`; no personal data is indexed.
