# AI developer tooling: Claude Code, Cursor, Gemini CLI, V0.dev, Sourcegraph

Course topics: *applications of Gemini CLI, V0.dev, Cursor and Sourcegraph*,
*AIDevOps scope and trends* (CO1, CO2).

This page separates what is **configured in the repository** from what a
developer would do with each tool, and says which parts were actually run.
Checked on the dev VM on 2026-10-21: the `gemini`, `cursor` and `claude`
command-line programs are not installed there.

| tool | role here | in the repository | status |
|---|---|---|---|
| Claude Code | coding agent that built and documented phases 3 to 6; since 2026-11-01 also a client of the hub's MCP server | `CLAUDE.md`, `.mcp.json` | used: from commit `b71b0e0` (2026-10-07) on; MCP verified end to end on 2026-11-01 (section 8) |
| Cursor | AI editor as an alternative way to work on the code | `.cursor/rules/project.mdc`, `AGENTS.md`, `.cursor/mcp.json` | Cursor's agent CLI installed on 2026-11-02: MCP server `ready`, and its AI answered a question through the hub (section 8) |
| Gemini CLI | terminal agent; ask the hub from the command line | `GEMINI.md`, `.gemini/commands/hub/search.toml`, `.gemini/commands/hub/ask.toml`, `.gemini/settings.json` | installed and logged in on 2026-11-02: MCP server `Connected`; its AI needs an eligible Google account or API key (section 8) |
| V0.dev | UI prototyping from a prompt | nothing | not used; the UI is hand-written (section 6) |
| Sourcegraph | exact code search and navigation | `rag/sourcegraph.py`, `GET /api/sourcegraph`, Code Search panel, `tools/sourcegraph_eval.py`, `deploy/sourcegraph.md` | used: live benchmark on 2026-10-21 (`docs/sourcegraph.md`) |

## 1. One set of facts for every agent

`AGENTS.md`, `CLAUDE.md`, `GEMINI.md` and `.cursor/rules/project.mdc` hold the
same facts: what the project is, the layout, the commands, the conventions and
the hard rules. Each tool reads its own file by default (Claude Code reads
`CLAUDE.md`, Gemini CLI `GEMINI.md`, Cursor the rules in `.cursor/rules/`), and
`AGENTS.md` is the vendor-neutral convention other coding agents read. The
bodies of `CLAUDE.md` and `GEMINI.md` were generated from `AGENTS.md`, so they
match word for word; edit the four together.

The documented commands were run on 2026-10-21: `python -m pytest -q` (482
passed, 16 integration tests deselected), `ruff check .` (clean), and the
integration tests in the existing `disaster-response-rag:phase6` image (16
passed).

The hard rules encode lessons from this project:

| rule | why |
|---|---|
| never commit `.env`, never print keys, refer to keys by position | four Groq keys live in `.env`; logs and reports are committed |
| develop with `--no-llm` and fakes, one batched live LLM check | free-tier keys allow about 200K tokens per day each; one full LLM evaluation uses most of a key's daily budget |
| no model or image downloads on the dev VM | about 5.4 GB RAM and a small disk |
| push only to `origin` | the team repository is read-only for this work; its git remote `team` has its push URL disabled (`DISABLED-do-not-push-to-the-team-repo`), a guard against an agent pushing to the wrong place |
| measurements go to `reports/`, numbers in docs only from there | every claim in `docs/` must be checkable |

## 2. Claude Code

**What it did.** Claude Code implemented and verified most of the work since
phase 3: the retrieval rebuild, the key chain and local fallback, the phase-6
features (Sourcegraph, prompt registry, FAISS, multi-repository index,
explain/refactor, model comparison), the reports and these documents. The
working method is visible in the repository: a written plan with constraints
and status (`reports/phase6-plan-2026-10-21.md`), work split by file so parallel
agents never edit the same module, unit tests with fakes before any LLM call,
one combined live LLM pass (`reports/llm-layer-live-2026-10-21.md`), and every
output saved under `reports/`.

**What is configured.** `CLAUDE.md` gives the agent the commands and the rules
above at the start of every session. No custom slash commands or hooks are
configured in the repository.

**What a developer would do.** Typical requests that fit the rules:

- "Add a `rerank@v2` prompt version with a unit test; do not call the LLM."
- "Run the unit tests and ruff, and fix what fails."
- "Index this project again with `python ingestion.py --repo self` in the
  container and check the counts with `check_db.py`."

The project's own AI tools are separate from Claude Code and run with the Groq
key chain, locally or in CI: `tools/ai_review.py` (review of a diff, posted on
pull requests), `tools/generate_tests.py` (regression tests, kept only when they
pass) and `tools/ai_fix.py` (issue text → retrieved code → one diff in a scratch
git worktree → tests).

## 3. Cursor

**What is configured.** `.cursor/rules/project.mdc` is a project rule with the
frontmatter Cursor expects:

```text
---
description: Project rules for the Disaster Response Intelligence Repo Hub, ...
globs: rag/**/*.py,rag/frontend/**/*.js,...,docs/**/*.md
alwaysApply: true
---
```

`alwaysApply: true` includes it in every chat and agent request in this
workspace; the body lists the commands, conventions and hard rules in short
form.

**What a developer would do.** Open the repository in Cursor and use its chat
with file references (for example "@rag/retrieval.py explain how the hybrid
score is computed"), let its agent make a change under the rules, and run the
unit tests in the integrated terminal. Cursor builds its own semantic index of
the open workspace; the hub's index differs in purpose: crisis-time questions
about Ushahidi with a measured benchmark, citations and a pinned commit.

**Not done:** Cursor is not installed on the VM, so the rule file has not been
exercised in Cursor.

## 4. Gemini CLI

**What is configured.** `GEMINI.md` is the project context. Two custom
commands in `.gemini/commands/hub/` call the running hub (Gemini CLI turns the
folder name into a namespace, so the files become `/hub:search` and
`/hub:ask`):

```text
$ gemini                      # from the repository root, with the hub running
> /hub:search where is an incoming SMS report parsed
> /hub:ask How does the system check whether a user has Manage Posts permission?
```

| command | API call | cost | what Gemini is told to do with the JSON |
|---|---|---|---|
| `/hub:search` | `GET /api/search` (top 8) | none | list `file:start-end` with class::method and one sentence each; name the best match; never invent files or lines |
| `/hub:ask` | `POST /api/ask` | Groq tokens per call | show any warning first; give the summary and technical points with the `(SOURCE n)` citations; map SOURCE n to `sources[n-1]`; report grounding, model, prompt version and time |

How the commands work: each TOML file has a `description` and a `prompt`. The
prompt contains a `!{...}` block whose shell output (the API's JSON) is injected
into the prompt; `{{args}}` is the text typed after the command, and Gemini CLI
shell-escapes it inside `!{...}`. The search command passes it to
`curl -G --data-urlencode q=...`; the ask command builds the JSON body with
`python3 -c 'import json,sys; print(json.dumps({"question": sys.argv[1]}))'` and
pipes it to `curl --data-binary @-`, so quotes, braces or `&` in a question
cannot break the request. `HUB_API` overrides the default base URL
`http://localhost:8080`. According to Gemini CLI's documentation it asks for
confirmation before running an injected shell command.

**What was verified (2026-10-21), without Gemini CLI:** both files parse as TOML
(Python `tomllib`); the `!{...}` block was extracted with brace matching; `{{args}}`
was replaced by a shell-quoted test question containing double quotes, `&`,
braces and an apostrophe; the search command ran against the live API and
returned 8 results with the question intact; for the ask command only the JSON
body builder was run (it produced the exact question), because `/api/ask` spends
Groq tokens. **Not verified:** a run inside Gemini CLI itself.

**What a developer would do beyond the commands:** use Gemini CLI with
`GEMINI.md` as a general terminal agent, for example to summarise
`reports/rag-ablation-2026-10-21.md` or to draft a test for a function, under the
same rules as the other agents.

## 5. Sourcegraph

Sourcegraph is integrated into the product, not only used as a developer tool:
the stream-API client with natural-language query formulation, the
`GET /api/sourcegraph` endpoint, the Code Search panel next to the local index,
and a benchmark against the RAG retrieval. On the 33 benchmark questions it
reached MRR@10 0.543 against 0.610 for the RAG hybrid ranking, with near-perfect
results when the question names an identifier (MRR@10 0.924 on definition
questions) and two questions found that the RAG retrieval misses
(`reports/sourcegraph-vs-rag-2026-10-21.md`). Each hit links to Sourcegraph's web
UI at the pinned commit, where its own code navigation takes over. Details,
limits and the self-hosting guide: `docs/sourcegraph.md`, `deploy/sourcegraph.md`.

## 6. V0.dev

**What V0 does.** V0 (Vercel) generates React user-interface code, typically
Next.js with Tailwind CSS and shadcn/ui components, from a text prompt or a
screenshot, and lets you iterate on it in the browser.

**How this UI could have been prototyped there.** A prompt describing the
screens and the API contract would produce a clickable prototype within minutes,
for example:

```text
A developer tool for crisis responders, dark and light theme. Left sidebar with
tabs Ask, Code Search, Test Dataset, History. Ask tab: a large question box;
answer cards "AI Summary" and "Technical Details" with clickable "(SOURCE n)"
citation chips; a diagram card; an evidence list where each item shows the file
path, line range, class::method, a score bar, collapsible code and the buttons
Explain, Suggest refactor and "Why this result" (a horizontal bar breakdown of
similarity and bonuses). Code Search tab: two columns, "Local index" and
"Sourcegraph", the second showing the formulated query and its fallback attempts.
Data: GET /api/search?q=&k= returns {results:[{file,start_line,end_line,class,
method,score,content}]}; POST /api/ask returns {answer:{simple,technical,
diagram_code,citations}, sources:[...,why], llm_model, prompt_version, timings}.
```

**What this project did instead.** The "Beacon" UI is hand-written HTML, CSS and
vanilla JavaScript in `rag/frontend/` (one template, one script, one stylesheet),
served by FastAPI through a Jinja2 template and static files. There is no
`package.json`, no build step and no Node.js in the Docker image (based on
`python:3.11-slim`); libraries (Marked, DOMPurify, Mermaid, highlight.js) load
from CDNs. That keeps the image and CI Python-only, keeps the security handling
explicit in one file (`escapeHtml`, DOMPurify for model Markdown, `safeUrl` for
links, Mermaid in strict mode), and lets a volunteer change the UI without a
toolchain. The costs: no component library, hand-written DOM rendering, and a
dependency on CDNs (see `docs/responsible-ai.md`).

**Bringing a V0 design in later** (not done): either use the V0 prototype as a
visual reference and port its layout into `style.css` and `script.js`, or adopt
React for real, which means a Node build stage in the Dockerfile, serving the
built files from FastAPI, and re-implementing the safety rules (React escapes
text by default, but model Markdown would still need sanitising before
`dangerouslySetInnerHTML`).

## 7. Where the AI tools sit in the development loop

| stage | tools in this repository | evidence |
|---|---|---|
| understand code | the hub (Ask, Code Search with RAG and Sourcegraph), Gemini `/hub:*` commands, Claude Code or Cursor chat with the agent files | `reports/eval/`, `reports/sourcegraph-vs-rag-2026-10-21.md` |
| change code | Claude Code or Cursor under `AGENTS.md` / `CLAUDE.md` / project rules; `tools/ai_fix.py` (Sweep-style issue → patch on a scratch branch; Sweep's own bot is discontinued, `sweep.yaml` is inactive) | `tools/ai_fix.py` docstring |
| test | `tools/generate_tests.py` (48 of 50 generated tests kept on 2026-10-07); coverage with and without them (`scripts/coverage.sh`, not run yet) | `reports/generated-tests-2026-10-07.md` |
| review | `tools/ai_review.py` on pull requests (16 findings, 7 fixed on 2026-10-07) | `reports/ai-review-2026-10-07.md` |
| CI/CD | GitHub Actions: lint and unit tests, the AI safety net on pull requests, Docker build and integration tests | `.github/workflows/ci.yml` |

## 8. MCP server: the hub inside every assistant (2026-11-01)

`rag/hub_mcp.py` is an MCP server (Model Context Protocol, the standard way coding assistants call
outside tools). Claude Code, Cursor and Gemini CLI start it with `python3` (standard library only, no
virtualenv) and talk to it over stdio; it calls the running hub's HTTP API, so the assistant gets the
same answers as the web page from the same index.

| tool | hub endpoint | AI keys |
|---|---|---|
| `hub_search` | `GET /api/search` | no |
| `hub_ask` | `POST /api/ask` | yes (Groq) |
| `hub_endpoints` | `GET /api/catalog` (filtered) | no |
| `hub_impact` | `GET /api/impact` | no |
| `hub_concept` | `GET /api/concepts[/{id}]` | no |
| `hub_sourcegraph` | `GET /api/sourcegraph` | no |
| `hub_repos` | `GET /api/repos` | no |

Project configs, written from `rag/assistants.py` (a unit test keeps them equal): `.mcp.json`
(Claude Code, `${VAR:-default}` expansion), `.cursor/mcp.json` (Cursor, `${env:HUB_TOKEN}`; a relative
script path, because Cursor's agent does not expand `${workspaceFolder}`), `.gemini/settings.json` (Gemini CLI, `$HUB_TOKEN` in the `env` block). Settings:
`HUB_URL` (default http://localhost:8080), `HUB_TOKEN` (the access code, live site only), `HUB_REPO`.
The web page and the mobile app show all of this on the **AI Assistants** tab (`GET /api/assistants`).

What was verified on 2026-11-01:
- 28 unit tests (`rag/tests/test_assistants.py`): protocol (initialize and version negotiation,
  notifications, tools/list, tools/call, errors, batches, parse errors), every tool against a fake hub,
  HTTP errors (401 / 429 / 404 hints), unexpanded placeholders, the config files, `/api/assistants`.
- A scripted MCP session against the running hub (`python3 rag/hub_mcp.py`): all seven tools listed;
  search, endpoints, impact, concept, repos and a Tasking Manager search returned the expected code.
- **Claude Code 2.1.314** headless with `--mcp-config .mcp.json`: it started the server, called
  `hub_search` and answered `TwilioController::handleRequest` (`reports/assistants-claude-code-2026-11-01.log`).
- **Cursor** (`cursor-agent` 2026.10.22, Cursor's official command-line agent, installed on the VM on
  2026-11-02): `cursor-agent mcp list` reads `.cursor/mcp.json` and reports `drih-hub: ready`;
  `cursor-agent mcp list-tools drih-hub` lists all seven tools. The first try failed because the agent
  does not expand `${workspaceFolder}`; the config now uses the relative path (it starts project servers in
  the project folder).
- **Cursor's AI through the hub** (2026-11-02, logged in): `cursor-agent -p "...use ONLY hub_search..."
  --approve-mcps --trust` answered `src/Ushahidi/DataSource/Twilio/Twilio.php Twilio::registerRoutes`
  (`reports/assistants-cursor-2026-11-02.log`). In script mode the agent rejects tool calls unless they are
  allowed: only `Mcp(drih-hub:hub_search)` was added to `~/.cursor/cli-config.json` ("permissions.allow"),
  never the blanket `--force`.
- **Gemini CLI** 0.66.0 installed on the VM on 2026-11-02 (`npm install -g --prefix ~/.local @google/gemini-cli`),
  logged in with Google, project folder trusted: `gemini mcp list` shows
  `✓ drih-hub: python3 rag/hub_mcp.py (stdio) - Connected`. Its AI did not answer: Google replied
  `IneligibleTierError` ("not eligible for Gemini Code Assist for individuals", typical for a school or work
  Google account), so the end-to-end question needs a personal Google account or a `GEMINI_API_KEY`
  (`reports/assistants-gemini-2026-11-02.log`).

