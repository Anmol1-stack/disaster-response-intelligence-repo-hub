# Web UI → app: completeness check

Every tab, panel, button, chip, badge and action of the web page
(`rag/frontend/templates/index.html`, `rag/frontend/static/js/script.js`, checked at commit
`6b4c7a9`), mapped to the app screen that implements it.

**Status:**
- ✅ = implemented.
- ≈ = implemented but adapted for a phone (the reason is given).
- ✖ = not in the app (the reason is given).

## Sidebar → navigation drawer (`lib/screens/shell.dart`)

| Web element | App | Status |
|---|---|---|
| Brand: lifebuoy mark, "Ushahidi AI" / "Disaster Response AI", "Repo Intelligence Hub"; tap = Ask | Drawer header | ✅ |
| "Code base" picker (from `/api/repos`, hidden repos and repos with 0 chunks skipped) | Drawer, under the brand | ≈ The web shows it only when `/api/stats` says `repo_picker: true`. You asked for the app to offer every feature, so it shows the picker whenever `/api/repos` exists. With a 404 it shows a note and uses the default code base. |
| Switching code base: new chat, all caches reset, every tab reloads for that repo | Drawer picker | ✅ |
| "Workspace" / "Project" labels | Drawer | ✅ |
| Tabs in order: Ask, Investigate, Scenarios, Code Search, API Catalog, Concept Map, Test Dataset, History, Repository, AI Assistants, About (same Phosphor icons) | Drawer | ✅ |
| Badge "MCP" (AI Assistants) | Drawer | ✅ |
| Badge "AGENTS" (Investigate), "INSTANT" (Code Search) | Drawer | ✅ |
| Endpoint count badge (API Catalog, "–" until loaded) | Drawer | ✅ |
| History count badge | Drawer | ✅ |
| Theme toggle (Light / Dark, remembered) | Drawer footer; Settings → Theme (adds "System") | ✅ |
| GitHub link of the code base | Drawer footer | ✅ |
| Server's hidden features (`UI_HIDDEN_FEATURES`: Investigate, Scenarios, concept explanations) | — | ≈ Shown in the app (your choice: "implement all the features the UI offers"). A screen whose endpoint answers 404 shows a note instead. |
| — (app only) Settings tab | Drawer → Settings | ✅ new |

## Ask (`lib/screens/ask.dart`)

| Web element | App | Status |
|---|---|---|
| Hero "Understand **Ushahidi** in seconds, not days." (gradient word = code base) | Ask, before the first question | ✅ |
| Question box with rotating example placeholders (repo's `search_examples`) | Composer | ✅ |
| Model picker ("default · model", models from `/api/stats`) | Composer | ✅ |
| Send button (gradient) / Enter | Composer: send button and keyboard "search" key | ✅ |
| "Try one of these" sample cards (icon, category, short question; tap = ask) | Ask | ✅ They come from `/api/repos`, or from the web's static six. |
| Chat mode: "Ask" top bar + "New chat" | Ask | ✅ |
| User bubble, AI bubble with robot avatar | Ask | ✅ |
| Pipeline progress: searching → reranking top N → writing answer | AI bubble | ✅ Adds a **Cancel** button. |
| Follow-up history (last 6 turns, 2,000 chars each) and the follow-up placeholder / hint | Ask | ✅ |
| Error card (server's real message, never a fake answer) | AI bubble | ✅ |
| 401: asks for the access code once, retries | Dialog | ✅ The code is stored in secure storage. |
| 429: retry message | Error card | ✅ *"Busy, try again in N s."* (from `Retry-After`) |
| Meta chips: question type (intent), evidence level, general knowledge, total time, search ms, rerank ms / "no reranking", answer ms, N sources, model, prompt version, local model / Groq key N, grounding badge (grounded / no citations / invalid citations), cached | Answer | ✅ Their explanations show on long-press. |
| Copy answer | Answer | ✅ |
| Thumbs up / down → `POST /api/feedback`, "Thanks, recorded" | Answer | ✅ |
| Follow-up retrieval note ("previous question was added to the search") | Answer | ✅ |
| Warning cards: general answer, out of scope, not enough evidence (with tips), note / search results only | Answer | ✅ |
| Matching endpoints card | Answer | ✅ |
| AI Summary card (Markdown) | Answer | ✅ |
| Technical Details card (Markdown) | Answer | ✅ |
| "(SOURCE n)" citations open evidence card n (flash; warning when it was not in the prompt) | Answer | ✅ |
| Architecture Visualization (Mermaid; LLM diagram, then backup) | Answer, WebView | ✅ If drawing fails, the app shows the source (the web removes the card). |
| Diagram "Expand" (full-screen modal, click / Esc to close) | Full-screen page, back to close | ≈ A phone has no Esc key. Pinch-zoom is added. |
| Repository Evidence card (collapsible; "N retrieved chunks", "N sent to the model" / "not sent to a model") | Answer | ✅ |

## Evidence cards (`lib/widgets/evidence.dart`), used by Ask, Code Search and Investigate

| Web element | App | Status |
|---|---|---|
| Rank, "in prompt" chip, file icon + dir / name, line range, repo badge (indexed / Sourcegraph) | Card | ✅ |
| GitHub link at the indexed commit / Sourcegraph link | Card | ✅ Opens in the browser. |
| Class::method, type badge, matching lines, score bar, index-time summary | Card | ✅ |
| Expand to see the code (highlighted) | Tap the card | ✅ |
| Explain → `POST /api/explain` (model, prompt, time, cached, Copy, Close) | Card | ✅ |
| Suggest refactor → `POST /api/refactor` (rationale, diff, Copy diff, note) | Card | ✅ |
| Impact → `GET /api/impact` (risk, reasons, callers, possible callers, endpoints, tests, file history) | Card | ✅ |
| Why this result (score terms on their own scales, ranks, reranker move) | Card | ✅ |
| Results cached per chunk and model | All tools | ✅ |
| — (app only) File history → `GET /api/history` | Code viewer (tap a Code Search result) | ✅ new |

## Code Search (`lib/screens/code_search.dart`)

| Web element | App | Status |
|---|---|---|
| Title, "instant · no LLM" pill, subtitle | Code Search | ✅ |
| Search box, result count 5 / 10 / 20, search button | Code Search | ✅ |
| Sourcegraph panel: title, "exact · keyword / symbol / path" tag, **live** switch (remembered) | Code Search | ✅ |
| Caption with the Sourcegraph host (repo @ rev on long-press) | Code Search | ✅ |
| Formulated query, intent tag, "N queries tried" fallbacks, identifier / keyword terms | Code Search | ✅ |
| Meta chips: shown / matches, server time, total time, limit hit, Open in Sourcegraph | Code Search | ✅ |
| Sourcegraph note card, empty state, off state | Code Search | ✅ |
| "Sourcegraph unavailable" with the server's `error` (502) | Code Search | ✅ |
| Results (expand in place, Explain / Suggest refactor) | Tap opens the code viewer | ≈ You asked that a tap opens the code. The viewer has every tool plus File history. |
| A slow reply never overwrites a newer search | Code Search | ✅ |

## API Catalog (`lib/screens/catalog.dart`)

| Web element | App | Status |
|---|---|---|
| Title, pill, subtitle | API Catalog | ✅ |
| Filter box, version select, method select | API Catalog | ≈ The version list is built from the data. For Ushahidi it is the same v5 / v3; for other code bases it shows their own versions. |
| Meta chips: N of M endpoints, need a login, route files, linked to code | API Catalog | ✅ |
| Row: method badge, path, controller::method, "inherited from", "inline function" / "no controller", middleware chips (auth with lock) | API Catalog | ✅ |
| Handler code / Route links | Row | ✅ |
| Explain (handler) | Row | ✅ |
| Example request: login chip, Copy cURL, Close; tabs Request / cURL / Rules (n) / What comes back; test-sourced or rule-made body; rules table; resource; checked properties; status codes with counts | Row | ✅ The rules table is shown as one card per field. |
| Ask about it (fills Ask) | Row | ✅ |
| All 215 rows on one page | List | ≈ Shows 40 rows, then "Show more" (phone performance). |

## Concept Map (`lib/screens/concepts.dart`)

| Web element | App | Status |
|---|---|---|
| Title, pill, subtitle, Explanations / Connections switch | Concept Map | ✅ |
| Filter concepts; chips "N concepts · M sub-concepts", "N briefings" | Explanations | ✅ |
| Concept cards (colour edge, dot, name, tagline, file / sub-concept counts, caret) | Explanations | ✅ |
| Briefing: What it is, How it works, Start reading here (symbol, file, lines, why, Code link, Explain), Learn next chips, Ask the hub chips, Documentation links, Sub-concepts; no-briefing "Key code" | Explanations | ✅ |
| Connections: class / file search with suggestions (Enter = first match) | Connections | ✅ |
| Breadcrumbs All concepts › concept › file | Connections | ✅ |
| Concept graph (circles sized by files, weighted links), concept's classes by role, file's users / dependencies | Connections | ≈ Drawn natively and laid out top to bottom for a narrow screen. Pinch-zoom is added. |
| Hover a node to highlight its links | Connections | ≈ Long-press (touch screens have no hover). |
| Panels: "How the parts connect" + strongest links; concept panel + "Read the explanation"; blast radius (risk, reasons, direct / two steps, by role, endpoints, background work, Open the code, Ask about it) | Connections | ✅ |
| Group legend | Connections | ✅ |

## Scenarios (`lib/screens/scenarios.dart`)

| Web element | App | Status |
|---|---|---|
| Title, pill, subtitle; story cards (icon, title, actor, steps per version, compare) | Scenarios | ✅ |
| Story header; version switch + Compare; version note | Scenarios | ✅ |
| Step rail (coloured by layer), step card: step n of N, layer, title, explanation, route (method, path, middleware, Route link), symbol + file + lines, example data (JSON), "Worth knowing" | Scenarios | ✅ |
| Open the code, Impact, Connections (opens Concept Map → Connections on that file), Ask about it | Step card | ✅ |
| Back / Play the story (6 s per step with progress line) / Next; layer legend | Scenarios | ✅ |
| Arrow keys move between steps | Swipe left / right on the step | ≈ Phones have no arrow keys. |
| Compare: table V3 vs V5 per aspect; "Where the work happens now" commit cards | Scenarios | ≈ The table is shown as one card per row (too wide for a phone). |
| 404 on an older server | Note | ✅ new |

## Investigate (`lib/screens/investigate.dart`)

| Web element | App | Status |
|---|---|---|
| Title, "crew of 4 AI agents" pill, subtitle | Investigate | ✅ |
| Incident box (10–1,500 chars), **AI agents** switch, Investigate button, incident chips (tap = run, as on the web) | Investigate | ✅ |
| Progress: four crew steps advancing every 25 s, or the rule-based busy line | Investigate | ✅ Adds **Cancel**. |
| Report: mode chip, time, AI calls · tokens, model, prompt version, intent; note; Incident report (Markdown); Matching endpoints; Evidence the trace found; What each agent found (expandable) | Investigate | ✅ Adds Copy for the report. |
| Ctrl / Cmd + Enter runs | — | ✖ A phone has no such keys; the Investigate button does the same. |
| 404 on an older server | Note (checked with a GET, which answers 405 and runs nothing) | ✅ new |

## Test Dataset, History, Repository, About

| Web element | App | Status |
|---|---|---|
| Test Dataset: "N questions · ground truth", subtitle with the benchmark file, categories with icons, questions (tap = ask) | Test Dataset (`dataset.dart`) | ✅ Older server: the web's static 33 questions. |
| History: "N saved", Clear, items (question, time, expandable answer), empty state | History (`history.dart`) | ✅ Clear asks for confirmation. |
| Repository: header (globe, label, tagline, summary, languages · chunks · commit), "What does this repository contain?", "How does X work?" flow, "Why is this codebase significant?" (Ushahidi), View Source on GitHub | Repository (`repository.dart`) | ✅ |
| About: header, pills, "What is this project?", the three-step card, Key Features & How it Works, the 7-step RAG pipeline | About (`about.dart`) | ✅ |
| AI Assistants (`GET /api/assistants`, added 2026-11-01): title and "MCP · Claude Code · Cursor · Gemini CLI" pill, subtitle, the flow (assistant → MCP server → the hub's API → the same index), the 7 MCP tools with their "no AI keys" / "uses AI keys" tag and parameters, one tab per assistant (Claude Code, Cursor, Gemini CLI) with its project file, steps, config and Copy config, Gemini's /hub:search and /hub:ask commands, the settings (HUB_URL, HUB_TOKEN, HUB_REPO) and the check command with Copy | AI Assistants (`assistants.dart`) | ✅ The flow is stacked vertically on a phone. Older server without the endpoint: a note. |

## Page-wide behaviour

| Web element | App | Status |
|---|---|---|
| Toast messages | Snack bar styled as the toast | ✅ |
| `title` tooltips | Long-press tooltips | ≈ Touch screens have no hover. |
| "/" or Ctrl/Cmd+K focuses search; Esc closes the diagram | — | ✖ These are keyboard shortcuts with no phone equivalent; the back button closes the diagram. |
| `/api/stats` retried 8× while the server starts | — | ≈ The app loads once and shows a **Retry** button with the error. Settings → Wake server waits for a sleeping server. |
| Access-code prompt shared by requests that fail together | Dialog | ✅ |
| Dark / light theme | Both, plus System | ✅ |

## Not in the app, because the web page does not show them either

`GET /api/search`, `GET /api/path` (learning path) and `GET /api/insights` have code in
`script.js`, but no current web screen shows them: the local-search column and the
Insights / Learning-path panels left the page. The app follows the page.

## App-only additions

- **Settings**: server URL, access code, wake URL with *Wake server*, *Test connection*.
- **Cancel** on every AI call.
- **Code viewer** with File history (`GET /api/history`).
- **Older-server fallbacks** for missing endpoints.
