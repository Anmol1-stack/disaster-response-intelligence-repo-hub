# Commit ID map after the history rewrite of 2026-10-23

On 2026-10-23 the Co-Authored-By trailers were removed from the commit messages on `main`
(`git filter-branch --msg-filter` from `5ea51c6` on; files unchanged, tree of the tip identical,
the 9 earlier commits and the team repository's history untouched). Commit IDs from `5ea51c6` on
changed. Reports and logs keep the IDs they were written with; this table translates them. The
index's `self` commit was updated from `365e0cf` to `7e1da81` (same files) on the dev VM and the live server.

| old | new | subject |
|---|---|---|
| `5ea51c6` | `b71b0e0` | fix(rag): rebuild retrieval pipeline on a shared, tested core |
| `27d23c8` | `ff1d817` | test: replace debug scripts with a real pytest suite |
| `513a76a` | `cab0ff5` | feat(eval): ground-truth benchmark with MRR and Hit@k |
| `066ffbb` | `16e57e1` | feat(ui): safe rendering, real evidence, reliable diagrams, persistent history |
| `d64a88d` | `a3ef39d` | ci: fast lint+unit job, Docker build with integration tests, auto-fix suggestions |
| `dd60343` | `7db42b6` | docs: accurate README/report, health check, eval results and screenshots |
| `61f8124` | `4223ee7` | feat(api): instant code search, stats endpoint, per-request timings |
| `0e08149` | `a6c7eb9` | feat(llm): wait out Groq rate limits instead of failing |
| `e176c33` | `2d1ebb6` | feat(tools): AI review and auto-generated regression tests |
| `cbd8288` | `4f429e1` | ci: run on every branch, add AI safety-net job on pull requests |
| `b336e9d` | `1829cb6` | feat(ui): redesign with Code Search tab, live status, timings and diagram viewer |
| `5ee5c51` | `ec00786` | feat(deploy): Ubuntu/EC2 install script, configurable port, smoke test without rebuild |
| `cb25c77` | `e89ba7d` | fix: address AI review findings |
| `2fa8cfd` | `a511c83` | docs: phase-2 README/report, UI screenshots, eval/smoke/review/generated-test reports |
| `6b2e83e` | `8ba7973` | fix(llm): no LangChain import in the retry helper (CI runs unit tests without it) |
| `3d23f8c` | `c0f6b5e` | docs: record green CI run in the phase-2 report |
| `f83c97f` | `7145207` | docs: how to reach the UI from the laptop (VS Code port forward or VirtualBox NAT rule) |
| `275cdbe` | `88a81fd` | feat(ui): Beacon redesign with light theme, search-first landing and richer answers |
| `8a67e45` | `f8ce894` | feat(retrieval): rerank 25 candidates, optional BM25 index, eval subsets |
| `8c599c1` | `be32c92` | docs: phase-3 status table, eval runs, UI screenshots, deck v4 |
| `9bf9c33` | `b303fcb` | feat(llm): ordered Groq key chain with local Ollama fallback |
| `aaa7432` | `976ffbd` | docs: save session outputs (helper scripts, job logs, terminal-only results) |
| `5d16a4f` | `c0d8245` | feat(deploy): CloudFormation template, key-chain-aware install script; full evaluation at  |
| `db98fb7` | `ca5e2b9` | fix: review follow-ups for the key chain and the AWS template |
| `0a55d88` | `b847e7b` | docs: final UI screenshots from the verification run |
| `d40f0a0` | `64c4363` | docs: save the remaining session job logs |
| `e0eaf32` | `0e2eb4c` | feat(sourcegraph): search client, query formulation, benchmark comparison tool; Python ext |
| `a79c605` | `b81eced` | feat(sourcegraph): first live Sourcegraph-vs-RAG benchmark report; path questions prefer t |
| `e9884c8` | `a923430` | feat: multi-repo index, FAISS store, prompt registry, explain/refactor, citations, follow- |
| `a93e066` | `5e75955` | chore: move this work to Anmol1-stack/disaster-response-intelligence-repo-hub |
| `5723b83` | `8d3ac12` | fix(rag_api, generator): repo-aware file fallback limited to indexed files; local model ca |
| `b876558` | `c7807ce` | feat(eval): record rerank fallbacks per question; reproducible multi-model rerank comparis |
| `b561630` | `c88691a` | feat(tools): model comparison, Sweep-style ai_fix, coverage-guided test generation, covera |
| `24da251` | `96d9ec0` | fix(rag_api): keep the namespace in API sources so rerank prompts rebuilt from /api/search |
| `6394dfe` | `cc54928` | feat(ui): Sourcegraph panel, repo and model pickers, explain/refactor, why-this-result, ci |
| `daf8f7b` | `e968ed9` | fix(security): sandbox model-written tests - no secrets, no network, stricter filter |
| `8144f03` | `fab82b7` | docs: course mapping, Sourcegraph, prompt engineering, RAG analysis, AI testing, responsib |
| `42d9f8b` | `e663268` | eval: LLM rerank comparison of three Groq models on all 33 questions |
| `3b57ec4` | `d18595a` | feat(tools): documentation-based test generation (doc_tests.py) |
| `0dce975` | `c595734` | fix(llm layer): review findings - follow-ups, refactor parsing, repo=all, key handling, lo |
| `f8342d5` | `dc84f0b` | docs: prompt guide and README follow the fixed follow-up logic and answer@v3 |
| `8a6e1c3` | `e59c3b2` | fix(retrieval/data/eval): review findings - legacy rows, Python module/class units, repo d |
| `cbd4131` | `5bb7240` | fix(php_extractor): whole-file units end on the last line; docs follow the repo default an |
| `365e0cf` | `7e1da81` | fix(security): rate-limited and optionally token-protected LLM endpoints, pinned CDN scrip |
| `117acf5` | `84ca5aa` | index: re-index this project's own code (1,821 chunks with module/class units; 7,519 total |
| `20d8f3d` | `841210c` | fix(search): clear message instead of a traceback without a database (patch by tools/ai_fi |
| `022a5d6` | `491c1df` | eval: answer quality of three Groq models (6 questions, answer@v3, same retrieved context) |
| `a775a8d` | `20f3649` | test: coverage-guided generated tests for retrieval.py (live run); coverage report 2026-10 |
| `8ddaa04` | `acc4123` | fix: review findings - reranker sees follow-up context, elliptical follow-ups, refactor sa |
| `4fd1c9d` | `59b04ef` | feat(retrieval): exact-identifier candidates and definition bonus - constants of this proj |
| `6309ff1` | `b663805` | fix(security): audit-hook sandbox for model-written code (generate_tests, doc_tests, ai_fi |
| `d96f775` | `314562b` | docs(deploy): FORWARDED_ALLOW_IPS=* only behind a proxy that replaces X-Forwarded-For; unl |
| `0255db2` | `9a1a241` | fix(ui): review findings - honest rerank chip, citation check on what the model read, cont |
| `e3f58ec` | `e9c86dd` | docs: live browser check (53 PASS, real question + Explain) with screenshots; responsible- |
| `48596a4` | `6432e02` | feat(deploy): public HTTPS on AWS - Caddy, Elastic IP, sslip.io name, deploy key, database |
| `055098f` | `e1a3af9` | fix(deploy): seed script no longer loses its remote steps; live AWS deployment report |
| `21665a9` | `880d755` | feat(deploy): sleep when idle, wake on visit |
| `26b8aeb` | `cbb5040` | fix(deploy): no reserved concurrency for the wake function |
| `bf622e3` | `cf37620` | docs(reports): sleep/wake test of the live deployment (wake in 25 s) |
| `778ddba` | `52ca19f` | Merge pull request #1 from Anmol1-stack/deploy/public-https |
