# Final check, 2026-11-01: website, AI assistants (MCP) and the mobile app

Everything below was run on the dev VM against the app on http://localhost:8080 (container
`drih-app`, picker on, no hidden features), at commit `183db0a` on `main` (the same commit as
`mobile-app`).

## What changed today

| Change | Where |
|---|---|
| Page background no longer moves: the three blurred orbs were animated and stuttered ("danced") in browsers without GPU compositing, such as the VM's | `rag/frontend/static/css/style.css` |
| MCP server for AI coding assistants: 7 tools over the hub's API, standard library only | `rag/hub_mcp.py` |
| Project configs that connect Claude Code, Cursor and Gemini CLI to it | `.mcp.json`, `.cursor/mcp.json`, `.gemini/settings.json` |
| AI Assistants tab on the website (tools, one pane per assistant, Copy config, settings) | `GET /api/assistants`, `rag/assistants.py`, `index.html`, `script.js` |
| AI Assistants screen in the Flutter app, same content | `mobile/lib/screens/assistants.dart` |
| The Flutter app (built in the cloud session) merged into `main` | `mobile/` |
| Browser check: stale check for the removed sidebar status box replaced by the answer's timing chips; new AI Assistants checks | `scripts/ui_check.py` |

## Results

| Check | Command | Result |
|---|---|---|
| Unit tests | `cd rag && python -m pytest -q` | **926 passed** (28 new for the MCP server and the page) |
| Lint | `cd rag && ruff check .` | clean |
| Website, every tab, desktop + phone width, **with one real AI question and one Explain** | `python scripts/ui_check.py reports/ui-check-2026-11-01/ui` | **106 of 106 PASS**, 0 skipped (`reports/ui-check-2026-11-01.log`) |
| Website without AI calls | same with `--no-ask` | 92 of 92 PASS (`reports/ui-check-2026-11-01-no-ask.log`) |
| MCP server against the real hub | scripted MCP session (`python3 rag/hub_mcp.py`) | all 7 tools answer correctly, Ushahidi and Tasking Manager (`reports/assistants-claude-code-2026-11-01.log`) |
| A real AI assistant using the hub | Claude Code 2.1.314, `claude -p ... --mcp-config .mcp.json` | it called `hub_search` and answered `TwilioController::handleRequest` (same log) |
| Mobile app vs the real server | contract check of every non-AI endpoint the app calls | **28 of 28** replies have exactly the fields and types the app's tests expect (`reports/mobile-api-contract-2026-11-01.md`); the refused off-topic answer and the Investigate probe (405) match too |
| GitHub CI on the pushed commit (183db0a) | `.github/workflows/ci.yml` | **green**: lint + unit tests, Docker build + integration tests (run 41343675731; the AI job runs only on pull requests) |

## Not verified here, and why

| What | Why | How to check |
|---|---|---|
| `flutter analyze` and `flutter test` (the app's widget tests, including the new AI Assistants tests) | the Flutter SDK is not installed on the VM, and its download was blocked by the permission system | on the Mac: `cd mobile && flutter pub get && flutter analyze && flutter test` |
| The app on the iPhone | needs Xcode on the Mac | `mobile/README.md`, "Evaluation day checklist" |
| Cursor and Gemini CLI themselves | Cursor is not installed; Gemini CLI needs a Google login | they use the same MCP server Claude Code used; open the project in either and switch on `drih-hub` |
| The live site | it still runs commit `24aa7b2` (28 Oct): no picker, Investigate / Scenarios hidden, no AI Assistants tab | deploy when Anmol says so (AWS login needed) |
