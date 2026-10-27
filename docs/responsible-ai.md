# Responsible AI: limitations, interpretability, data and safety

Course topic: *AI ethics, limitations and interpretability* (CO1), applied to
the whole hub.

**Intended use.** The hub helps a volunteer developer find and understand code
in the Ushahidi crisis-mapping platform quickly, for example during a disaster
response. It reads code; it does not change, commit or deploy anything. Every
answer is a starting point to check against the code it cites, never a
decision.

Numbers below come from the saved reports named next to them. Where something
has not been measured, this document says so.

## 1. Limitations

### 1.1 The model can still be wrong (hallucination)

The answer prompt restricts the model to the retrieved code and asks for a
fixed refusal sentence when the context is insufficient
(`docs/prompt-engineering.md`). That reduces invented details; it does not
prevent misreading code or over-generalising.

| what is checked automatically | what is not |
|---|---|
| every `SOURCE n` the answer cites was really in its prompt, and at least one is cited (`generator.check_citations`, shown as the grounding badge) | whether the cited code actually supports the sentence: "grounded" means citation-level grounding only |
| the answer is valid JSON (otherwise it is shown as plain text) | whether the explanation is correct |
| a refactor reply is a unified diff for the right file (`generator.parse_refactor_reply`) | whether the diff compiles, preserves behaviour or passes tests: it is not applied or run |
| local-model output is not junk (`generator.looks_degenerate`) | the quality of a 3-sentence local summary |

Observed: in the live check the model followed the intent of the refusal rule
but paraphrased the fixed sentence ("Based on the provided code, I could not
determine which specific use cases call this method",
`reports/llm-layer-live-2026-10-21.md`). The first forced local-model fallback
produced pure junk ("TSA withinphonhaus底 cold ColdColdWithinwithin Within
within ...", `reports/session-2026-10-07/job-logs/beh670gmc.log`), which is why
the junk filter exists. An explanation of one chunk cannot see its callers and
says so ("Not visible in this chunk").

### 1.2 Retrieval can miss the right code

The model only sees the top 3 retrieved chunks (2 for the local model). When none of them is from the
right file, the answer is built on the wrong code, and the model cannot know
that a better file exists.

| configuration (33 benchmark questions) | correct file in the top 3 | no correct file in the top 3 | source |
|---|---|---|---|
| hybrid order, no LLM reranking (search-only mode, or the local fallback, which reads only the top 2) | 66.7% | 33.3% | `reports/eval/2026-10-21-2140-semantic-hybrid.json` |
| hybrid + LLM reranking (normal mode with a Groq key) | 84.8% | 15.2% | `reports/eval/2026-10-07-full-rerank25.json` |

The weakest category is permissions: in the served configuration, three of the
ten "Security & Permissions" questions (q23, q28, q30) have no correct file in
the hybrid top 10 (`docs/rag-architecture-analysis.md`, section 11).

### 1.3 The index is a snapshot pinned to a commit

- Ushahidi is indexed at `78f81b4be6c9aa7cc0a49d6b9d53cf744f45d382` (commit
  date 2026-07-17). A crisis deployment may run another version; the hub
  describes this one. Evidence links open GitHub at the pinned commit, so a link
  always shows the code the answer was based on.
- This project is indexed at `b81eced`; its code has changed since. Re-index
  with `python ingestion.py --repo self` (about 3 minutes).
- Moving the Ushahidi pin means changing `config.USHAHIDI_COMMIT`, checking the
  benchmark's ground truth against the new commit (a unit test does that) and
  rebuilding the index (about 35 minutes on the dev VM).

### 1.4 Exact search vs semantic search

Neither engine is enough alone (`reports/sourcegraph-vs-rag-2026-10-21.md`).
Sourcegraph's exact search is near perfect when the question names an
identifier (MRR@10 0.924 on definition questions) and weak on paraphrased
questions (correct file in the top 10 for 5 of 17 keyword questions, against 13
of 17 for the RAG hybrid ranking). The RAG retrieval finds code by meaning but
can rank look-alike code first. The comparison is in the benchmark report; since
2026-10-27 the Code Search tab shows Sourcegraph only.

### 1.5 Model quality differs and is only partly measured

- The default model is `qwen/qwen3.8-27b` on Groq. `openai/gpt-oss-20b` and
  `openai/gpt-oss-120b` are selectable per request, but **no comparison has been
  run yet** (`cd rag && python tools/compare_models.py` writes
  `reports/model-comparison-<date>.md`; `scripts/model_evals.sh` writes the
  33-question reranking comparison `reports/model-rerank-comparison-<date>.md`).
- The local fallback `llama3.2:3b` runs on the CPU: about 85 s per answer
  (`reports/ollama-fallback-2026-10-07.log`), plain-text summary only, no
  reranking, no diagram (the backup diagram from the retrieved code is shown),
  explanations capped at 160 tokens, refactoring refused.
- Code-specific models (Code Llama, StarCoder2, DeepSeek Coder) are supported
  through configuration but were not run (no model downloads on the dev VM).

### 1.6 The benchmark is small

33 questions, written by the team, for one codebase; the hybrid weights were
tuned on the same questions and there is no held-out set. One question is worth
3.0 percentage points of Hit@k.

## 2. Interpretability features

| feature | what it shows | where |
|---|---|---|
| evidence always comes from retrieval | the chunks shown as evidence are the chunks that were retrieved and sent to the model, never a list the model wrote; the cards the model actually read are marked "in prompt" (the first 3 for a Groq answer, 2 for the local model), so a SOURCE number can be checked against them | `rag_api.get_rag_answer`, evidence cards |
| "Why this result" | per evidence chunk: semantic similarity (1 minus cosine distance), each hybrid bonus with its weight and the words that matched, the rank after the vector stage, the hybrid stage and the final order, and whether the LLM reranker moved it | `rag_api.score_breakdown` (`sources[].why`), button on each evidence card |
| grounding badge | "grounded · all N sources cited", "grounded · SOURCE 1, 3", "no citations" or "invalid citation: SOURCE 5"; every "SOURCE n" in the text links to evidence card n | `generator.check_citations` (`answer.citations`) |
| follow-up context | for a follow-up that refers back ("where is it validated?"), the note "Follow-up: the previous question was added to the search (embedding only)" shows the earlier turn that was used | `retrieval_context` |
| model, prompt version, provider | e.g. `qwen3.8-27b`, `answer@v3`, `key 1` or `local llama3.2:3b` on every answer; model and prompt version on every explanation and refactor proposal | `llm_model`, `prompt_version`, `llm_provider` |
| timings | total, search, rerank and answer time per request | `timings` |
| warnings | why the LLM was not used ("Search results only") or that the local model wrote the answer | `warning` |
| backup diagram | a diagram built from the retrieved code, used when the model's Mermaid diagram is missing or fails to render | `rag_api.build_fallback_diagram` |
| Sourcegraph query | the formulated query, the detected intent, every fallback query tried and its match count | Code Search tab, `GET /api/sourcegraph` |
| refactor label | "A proposal, not an applied change: review it against the file before using it." | refactor result |

The API carries the same fields, so tools and tests can check them without the
UI (`POST /api/ask` → `sources[].why`, `answer.citations`, `retrieval_query`,
`llm_model`, `prompt_version`, `llm_provider`, `warning`, `timings`).

## 3. Data, privacy and licensing

**What is indexed.** Source code and documentation only: the Ushahidi
repository's `src`, `app`, `config`, `routes`, `bootstrap` and `docs` folders, and
this project's code, documentation and reports. No crisis reports, user records
or databases are indexed. The Ushahidi code contains organisational addresses
(for example `team@ushahidi.com` in file headers) and placeholder examples; this
project's documents name team members and GitHub accounts.

**Licensing.** The Ushahidi platform is licensed under the GNU AGPL-3.0
(`ushahidi/LICENSE.md`, `"license": "AGPL-3.0"` in its `composer.json`). The hub
shows excerpts with links to the public upstream repository. A change made to
Ushahidi code from a refactor proposal is a modification of AGPL-3.0 code and
follows that licence's terms. This repository itself has no licence file yet.

**Where data goes.**

| destination | what is sent | when | how to avoid it |
|---|---|---|---|
| Groq (cloud LLM) | the question, up to 6 previous turns, up to 25 code previews of 320 chars (reranking) and 3 code chunks (answer); one chunk for explain or refactor; for the developer tools: diffs (`ai_review.py`), module source (`generate_tests.py`), issue text and code (`ai_fix.py`) | `/api/ask`, `/api/explain`, `/api/refactor`, the LLM tools | run without a key (search-only), or pick the local `ollama:` model |
| sourcegraph.com | the formulated query: identifiers and keywords from the question, the whole question only when no keyword survives; a User-Agent naming this repository | Code Search tab (switch on), `/api/sourcegraph`, `tools/sourcegraph_eval.py` | the panel's switch; a self-hosted instance (`deploy/sourcegraph.md`) |
| Hugging Face inference router | prompts with code | only `tools/compare_models.py` with `hf:` model ids and `HF_TOKEN` | do not use `hf:` ids |
| font and script CDNs (from the browser) | ordinary page-load requests to `fonts.googleapis.com`, `fonts.gstatic.com`, `cdn.jsdelivr.net`, `cdnjs.cloudflare.com` (pinned files with integrity hashes, section 4; no `Referer`) | every page load | vendor the libraries (not done) |

Stays local: the embedding model (baked into the Docker image, which runs with
`HF_HUB_OFFLINE=1`), the vector database, the Ollama model, and the browser's
own storage (a log of up to 100 questions and answers, the theme and the
Sourcegraph switch; "Clear" in the History tab deletes the log).

## 4. Secrets handling and access

- `.env` holds the keys and is listed in both `.gitignore` and `.dockerignore`.
  `config.load_env_file` never overrides a variable already set in the
  environment.
- Keys are referred to by position in logs ("Groq key 2 rejected (...)"), error
  texts are cut to 80 to 160 characters, and `GET /api/stats` reports only the
  number of keys (`llm_keys`). CI reads the `GROQ_API_KEY` repository secret; the
  CloudFormation template keeps keys in AWS Secrets Manager (`deploy/README.md`).
- The file reader behind explain and refactor (`rag_api.read_repo_span`,
  `repo_file_allowed`) only reads a path that resolves inside the configured
  checkout (no `..` or symlink escape), starts in an indexed folder, has no
  hidden component (`.git`, `.env`, ...) and no excluded folder (`chroma_db`,
  `.venv`, `tests/generated`, ...). So `.env` can never be read and sent to an LLM
  through these endpoints.
- Requests are validated (HTTP 422): question up to 1,000 characters, history up
  to 6 turns of 2,000 characters, `k` up to 30, `repo` must be configured or
  `all`, `model` must be in `LLM_MODELS`.
- In the browser, model Markdown passes through DOMPurify, code and text are
  escaped, only `http(s)` links are inserted, and Mermaid runs with
  `securityLevel: 'strict'`.
- The page's third-party files are pinned to exact versions and loaded with
  Subresource Integrity (`sha384` of the file bytes): marked 15.0.12, DOMPurify
  3.4.17, Mermaid 11.17.2, highlight.js 11.11.1 and the two Phosphor icon
  stylesheets (2.1.2) the page uses. A changed file on a CDN is refused by the
  browser instead of running. Only the Google Fonts stylesheet has no hash:
  Google serves different CSS per browser, and CSS cannot run scripts.
- `GET /` sends a Content-Security-Policy (`rag/app.py`): scripts only from this
  server, the exact pinned CDN URLs (a path, not a whole CDN host, so another
  package on the same CDN is refused) and the one inline script with a fresh
  nonce per response; no inline event handlers (`script.js` attaches every
  handler itself); data only to this server (`connect-src 'self'`); no
  `<object>`, no `<base>`, no framing by other sites (`frame-ancestors 'self'`;
  `'self'` rather than `'none'` because the browser check frames the page at
  phone width from the same server). Styles keep `'unsafe-inline'` (style
  attributes, Mermaid's SVG). Every response also carries
  `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. The
  scripted Firefox run (`scripts/ui_check.py`) fails on any CSP violation,
  since the browser reports each one as a page error.
- The endpoints that spend LLM tokens (`/api/ask`, `/api/explain`,
  `/api/refactor`) are limited per client address (`LLM_RATE_LIMIT`, default 20
  per minute, sliding window) and in total (`LLM_MAX_CONCURRENT`, default 4
  running at once); over either limit they answer 429 with `Retry-After`
  before any work starts, so a burst cannot take every worker thread from
  search. With `HUB_ACCESS_TOKEN` set they also need the header `X-Hub-Token`
  (constant-time comparison, 401 otherwise; `HUB_ACCESS_SCOPE=api` extends it to
  every `/api/*` endpoint); the page asks for the token once and keeps it in
  `localStorage`. Unset (local use), nothing changes. `python app.py` listens on
  127.0.0.1 unless it runs in a container or `APP_HOST` says otherwise.
- Sourcegraph: one question sends at most 4 queries (`SOURCEGRAPH_MAX_ATTEMPTS`)
  and the result cache holds at most 256 entries, so a crafted question cannot
  turn one request into dozens of searches or grow memory without bound.
- Deployment (`deploy/README.md`): the CloudFormation template requires an
  `AllowedCidr` of /8 or narrower (never `0.0.0.0/0`), generates the access token in
  Secrets Manager and keeps the Groq keys and the optional GitHub token there
  too; the install script reads a private repository's token from a root-only
  file through `GIT_ASKPASS` (never a token in the clone URL), and the guide puts
  a TLS reverse proxy in front of anything public.

Gaps:

- One shared token, no user accounts: everyone with the token can spend the
  Groq budget, and requests are not attributed to people. Rotate it by changing
  `HUB_ACCESS_TOKEN` and restarting.
- The rate limiter and the concurrency cap live in the memory of one process:
  a restart resets them and several replicas would each allow the full rate.
  Behind a reverse proxy the client address is the proxy's unless uvicorn is
  told to trust it (`FORWARDED_ALLOW_IPS`).
- The app speaks plain HTTP; the token crosses the network in clear text unless
  a TLS proxy is in front (`deploy/README.md`, "Security").
- The token sits in the browser's `localStorage`, readable by any script the
  page runs; the CSP and DOMPurify are what keep foreign scripts out.
- **Host (dev VM), not repository code:** Ollama's systemd unit sets
  `OLLAMA_HOST=0.0.0.0:11434`, so the local model answers anyone on the
  network, with no token. Bind Ollama to 127.0.0.1, or to the Docker bridge
  address (`172.17.0.1`) so the app container keeps its fallback, before the VM
  is exposed (`deploy/README.md`, "Security", point 5). Not changed here: it
  needs root and is the owner's decision.

## 5. Rate limits and graceful degradation

| situation | behaviour | what the user sees |
|---|---|---|
| a Groq key is rate-limited (429) | the next key is tried at once; every request starts again at key 1 | `key N` on the answer |
| every key is limited and Groq's "try again in N s" hint is at most 10 s | wait out the hint, then pass over the keys again (up to two more passes for an answer, one for reranking, explain and refactor) | a slower answer |
| a key is rejected (401/403) | skipped for the rest of the process | answers from the next key |
| a model id that is not in `LLM_MODELS` | rejected before any call | HTTP 422 listing the allowed ids |
| Groq does not know the model (404 `model_not_found`) | fails at once, no retry on the other keys; the message names the allowed models | on `/api/ask`: search results with that warning; on explain/refactor: HTTP 502 |
| prompt larger than the per-minute budget | no retry | as above |
| every key exhausted, local model configured | `llama3.2:3b` writes a short plain-text answer from the top 2 chunks (about 85 s); reranking is skipped and the hybrid order kept | a warning and the backup diagram |
| local output is junk, or no LLM at all | the request still succeeds with the retrieved code | "Search results only" with the reason |
| reranker fails | hybrid order kept | normal answer |
| Sourcegraph throttled or offline | HTTP 502 with the reason | "Sourcegraph unavailable" in its column; the local column is unaffected; a switch turns Sourcegraph off |
| vector database missing | HTTP 503 "Build it with: python ingestion.py" | error card; `/api/sourcegraph` still works |

Known wording issue: when the local model answers, the warning always says the
Groq keys are "rate-limited", even when they were rejected (the 2026-10-07 test
used invalid keys, `reports/ollama-fallback-2026-10-07.log`). The message is
built in `rag_api.get_rag_answer`.

## 6. When not to trust the assistant: checklist for a crisis-time developer

Before acting on an answer, check:

- [ ] **Badge.** "no citations" or "invalid citation" means the text is
  unverified.
- [ ] **Evidence.** Open the cited evidence card. If the code does not show what
  the sentence claims, trust the code.
- [ ] **Mode.** A "Search results only" or "local model" note means no LLM
  reranking: the results are in hybrid order, and on the benchmark a third of
  the questions had no correct file among the first three results in that
  order. Read further down the evidence list.
- [ ] **Topic.** Permission, role and input-validation questions are the
  weakest area. Search the class names you see (`Policy`, `Authorizer`,
  `isAllowed`) with Sourcegraph and read the code.
- [ ] **"Who calls X?"** Retrieval favours the definition over the callers. Run
  the method name through Sourcegraph's content search and read every hit.
- [ ] **Version.** The hub describes Ushahidi at commit `78f81b4`. If the
  deployment runs another version, compare the file there.
- [ ] **Follow-ups.** If the "Follow-up: ..." note shows an earlier question that
  misses your point, ask the full question again.
- [ ] **Unknowns.** "Not visible in this chunk" in an explanation means unknown;
  open the file.
- [ ] **Refactors.** Never apply a proposal without reading it, running the
  tests and getting a review. The hub has not compiled or tested it.
- [ ] **High stakes.** Changes to authentication, data deletion or the intake of
  personal data (SMS, e-mail, social media) always need a human review, however
  confident the answer looks.

## 7. Environmental and cost note

- No GPU is used anywhere. Embeddings run on the CPU: about 45 ms to embed a
  question (live `/api/search` timing), about 35 minutes once for the whole
  Ushahidi index, 3 minutes for this project. Retrieval takes under 0.1 s per
  question.
- LLM inference runs on Groq's free tier: about 8K input tokens per minute and
  200K tokens per day per key (`README.md`); one rerank request is about 3K
  tokens, and one full 33-question evaluation with the LLM uses most of one key's
  daily budget. No paid service is used.
- The local fallback costs CPU time (about 85 s per answer) and is only a last
  resort.
- Energy use was not measured.
- Compute-saving choices: per-repository ingestion instead of full rebuilds,
  the FAISS index built from stored vectors instead of re-embedding, unit tests
  with fakes and recorded fixtures instead of live LLM or Sourcegraph calls, a
  5-minute Sourcegraph cache, and short code previews for the reranker.

## 8. Accessibility of the UI

- **Keyboard.** Enter asks (Ask tab) or searches (Code Search tab); `/` focuses
  the active search box when the cursor is not in a field; Ctrl+K or Cmd+K
  focuses it from anywhere; Esc closes the diagram view. Evidence cards are
  native `<details>`/`<summary>` elements, and the navigation tabs are buttons,
  so both work with the keyboard.
- **Themes.** Dark by default, light on request (sidebar button), remembered per
  browser and applied before the first paint so the page does not flash;
  diagrams follow the theme.
- **Motion.** `prefers-reduced-motion` turns animations and transitions off.
- **Screen readers.** Notifications use an `aria-live="polite"` status region;
  the repository and model pickers and the statistics strip have `aria-label`s;
  decorative backgrounds are `aria-hidden`.
- **Checked before:** the scripted Firefox run on 2026-10-07 checked the
  light/dark toggle and the `/` shortcut (20 of 20 checks passed,
  `reports/status-2026-10-07.md`).
- **Not done:** the theme does not follow the operating system's preference;
  the tabs have no ARIA tab roles; several icon buttons rely on `title` text; no
  contrast or screen-reader audit (for example axe or Lighthouse) has been run.
