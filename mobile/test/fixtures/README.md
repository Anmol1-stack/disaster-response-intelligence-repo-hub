# Test fixtures

JSON replies of the hub's API, used by the app's unit and widget tests (no real server, no AI call).

They were produced on 2026-10-31 by running the real FastAPI app (`rag/app.py`) through
`fastapi.testclient.TestClient` at commit `6b4c7a9`: real routing, validation, `rag_api`,
concepts, scenarios, API catalog, example requests, code map, impact and the chunker over the
pinned Ushahidi / Tasking Manager checkouts. Only three things were replaced, the same way
`rag/tests` does it: the vector store (an in-memory collection holding the real chunk metadata),
Groq (canned replies, so answer / explain / refactor texts are made up) and sourcegraph.com
(the recorded stream `rag/tests/fixtures/sourcegraph/symbol_verifyEntityLoaded.sse`).

Exceptions:

- `investigate_agents.json` is the real live reply in `reports/investigate-live-2026-10-27.json`.
- `healthz.json` says `database_ready: true` (as a running server does; the generator had no database).
- `error_502_refactor.json` holds the backend's real refusal message for a diff that misses its file.
