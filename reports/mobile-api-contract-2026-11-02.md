# Mobile app vs the real server: API contract check

Every non-AI endpoint the Flutter app calls, for every indexed code base (ushahidi, tasking_manager, drone_tm, field_tm), fetched from
http://localhost:8080 and compared with the fixture the app's tests use (keys and value types; null ignored).

Command: `.venv/bin/python scripts/mobile_contract_check.py http://localhost:8080 reports/mobile-api-contract-2026-11-02.md`

**Result: 42 of 42 replies match; 0 differ or failed.**

| Endpoint | Fixture | Result | Differences |
|---|---|---|---|
| `/healthz` | healthz | OK | – |
| `/api/stats` | stats | OK | – |
| `/api/repos` | repos | OK | – |
| `/api/assistants` | assistants | OK | – |
| `/api/history` | history_file | OK | – |
| `/api/sourcegraph` | sourcegraph | OK | – |
| `/api/questions (ushahidi)` | questions | OK | – |
| `/api/catalog (ushahidi)` | catalog | OK | – |
| `/api/concepts (ushahidi)` | concepts | OK | – |
| `/api/codemap (ushahidi)` | codemap | OK | – |
| `/api/scenarios (ushahidi)` | scenarios | OK | – |
| `/api/catalog/example (ushahidi)` | catalog_example | OK | – |
| `/api/concepts/reports (ushahidi)` | concept_detail | OK | – |
| `/api/codemap/concept/reports (ushahidi)` | codemap_concept | OK | – |
| `/api/scenarios/sms-flood-report (ushahidi)` | scenario_sms-flood-report | OK | – |
| `/api/questions (tasking_manager)` | questions | OK | – |
| `/api/catalog (tasking_manager)` | catalog | OK | – |
| `/api/concepts (tasking_manager)` | concepts | OK | – |
| `/api/codemap (tasking_manager)` | codemap | OK | – |
| `/api/scenarios (tasking_manager)` | scenarios | OK | – |
| `/api/catalog/example (tasking_manager)` | catalog_example | OK | – |
| `/api/concepts/projects (tasking_manager)` | concept_detail | OK | – |
| `/api/codemap/concept/projects (tasking_manager)` | codemap_concept | OK | – |
| `/api/scenarios/map-a-task (tasking_manager)` | scenario_sms-flood-report | OK | – |
| `/api/questions (drone_tm)` | questions | OK | – |
| `/api/catalog (drone_tm)` | catalog | OK | – |
| `/api/concepts (drone_tm)` | concepts | OK | – |
| `/api/codemap (drone_tm)` | codemap | OK | – |
| `/api/scenarios (drone_tm)` | scenarios | OK | – |
| `/api/catalog/example (drone_tm)` | catalog_example | OK | – |
| `/api/concepts/projects (drone_tm)` | concept_detail | OK | – |
| `/api/codemap/concept/projects (drone_tm)` | codemap_concept | OK | – |
| `/api/scenarios/create-flood-project (drone_tm)` | scenario_sms-flood-report | OK | – |
| `/api/questions (field_tm)` | questions | OK | – |
| `/api/catalog (field_tm)` | catalog | OK | – |
| `/api/concepts (field_tm)` | concepts | OK | – |
| `/api/codemap (field_tm)` | codemap | OK | – |
| `/api/scenarios (field_tm)` | scenarios | OK | – |
| `/api/catalog/example (field_tm)` | catalog_example | OK | – |
| `/api/concepts/projects (field_tm)` | concept_detail | OK | – |
| `/api/codemap/concept/projects (field_tm)` | codemap_concept | OK | – |
| `/api/scenarios/simple-buildings-project (field_tm)` | scenario_sms-flood-report | OK | – |
