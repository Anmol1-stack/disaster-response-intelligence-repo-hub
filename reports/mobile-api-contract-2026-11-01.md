# Mobile app vs the real server: API contract check (2026-11-01)

Every non-AI endpoint the Flutter app calls was fetched from the running hub (http://localhost:8080) and its
structure (keys and value types, recursively; null on either side ignored, because the app reads
every field defensively) compared with the fixture the app's tests use (`mobile/test/fixtures/`).
AI endpoints (ask, explain, refactor, investigate with agents) are not called here: Groq tokens.

Command: `python contract_check.py mobile/test/fixtures http://localhost:8080 reports/mobile-api-contract-2026-11-01.md`

**Result: 28 of 28 replies match; 0 differ or failed.**

| Endpoint | Fixture | Result | Fixture keys the server lacks / type changes | Extra keys from the server |
|---|---|---|---|---|
| `/healthz` | healthz | OK | – | – |
| `/api/stats` | stats | OK | – | `$.repos.self` |
| `/api/repos` | repos | OK | – | – |
| `/api/questions (ushahidi)` | questions | OK | – | – |
| `/api/questions (tasking_manager)` | questions_tasking_manager | OK | – | – |
| `/api/catalog (ushahidi)` | catalog | OK | – | – |
| `/api/catalog (tasking_manager)` | catalog | OK | – | `$.endpoints[].registered` |
| `/api/catalog/example (ushahidi)` | catalog_example_rules | OK | – | – |
| `/api/catalog/example (ushahidi)` | catalog_example | OK | – | – |
| `/api/catalog/example (ushahidi)` | catalog_example_get | OK | – | – |
| `/api/concepts (ushahidi)` | concepts | OK | – | – |
| `/api/concepts (tasking_manager)` | concepts | OK | – | – |
| `/api/concepts/reports (ushahidi)` | concept_detail | OK | – | – |
| `/api/codemap (ushahidi)` | codemap | OK | – | – |
| `/api/codemap (tasking_manager)` | codemap | OK | – | – |
| `/api/codemap/concept/reports (ushahidi)` | codemap_concept | OK | – | – |
| `/api/codemap/file (ushahidi)` | codemap_file | OK | – | – |
| `/api/codemap/search (ushahidi)` | codemap_search | OK | – | – |
| `/api/scenarios (ushahidi)` | scenarios | OK | – | – |
| `/api/scenarios (tasking_manager)` | scenarios | OK | – | – |
| `/api/scenarios/sms-flood-report (ushahidi)` | scenario_sms-flood-report | OK | – | – |
| `/api/scenarios/web-report (ushahidi)` | scenario_web-report | OK | – | – |
| `/api/scenarios/csv-import (ushahidi)` | scenario_csv-import | OK | – | – |
| `/api/scenarios/verify-and-notify (ushahidi)` | scenario_verify-and-notify | OK | – | – |
| `/api/impact (ushahidi)` | impact | OK | – | – |
| `/api/history` | history_file | OK | – | – |
| `/api/sourcegraph` | sourcegraph | OK | – | – |
| `/api/assistants` | assistants | OK | – | – |
