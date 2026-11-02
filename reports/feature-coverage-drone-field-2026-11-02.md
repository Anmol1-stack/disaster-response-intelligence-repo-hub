# Feature coverage — 2026-11-02 10:26

Command: `python tools/feature_coverage.py --base http://localhost:8080 --repo drone_tm --repo field_tm` (from `rag/`). No LLM call.

## Repository: drone_tm

### Scenarios

| scenario | version | steps | located in the index | only in the checkout | missing | route steps (found) |
|---|---|---|---|---|---|---|
| create-flood-project | api | 10 | 10 | 0 | 0 | 1 (1) |
| request-and-approve-task | api | 9 | 9 | 0 | 0 | 1 (1) |
| download-flight-plan | api | 10 | 10 | 0 | 0 | 1 (1) |
| upload-and-process-imagery | api | 10 | 10 | 0 | 0 | 1 (1) |
| odm-status-reconciled | api | 8 | 8 | 0 | 0 | 1 (1) |

### Example requests (every API catalog endpoint)

| measure | endpoints |
|---|---|
| endpoints | 93 |
| write endpoints | 45 |
| with a form request / DTO | 17 |
| with parsed rules | 17 |
| with a passing test (Ushahidi Behat) | 0 |
| with expected status codes | 0 |
| write: body from a test | 0 |
| write: body from the rules | 0 |
| write: body from the handler's documentation | 0 |
| write: no body | 28 |

### Code map

| measure | value |
|---|---|
| files | 116 |
| references | 293 |
| concepts | 11 |
| concept links | 58 |
| files in no concept | 0 |

## Repository: field_tm

### Scenarios

| scenario | version | steps | located in the index | only in the checkout | missing | route steps (found) |
|---|---|---|---|---|---|---|
| simple-buildings-project | htmx | 10 | 10 | 0 | 0 | 1 (1) |
| split-into-task-areas | htmx | 10 | 10 | 0 | 0 | 1 (1) |
| publish-to-odk | htmx | 10 | 10 | 0 | 0 | 1 (1) |
| mapper-scans-qr-code | htmx | 8 | 8 | 0 | 0 | 1 (1) |
| export-qfield-survey-data | htmx | 7 | 7 | 0 | 0 | 1 (1) |

### Example requests (every API catalog endpoint)

| measure | endpoints |
|---|---|
| endpoints | 71 |
| write endpoints | 31 |
| with a form request / DTO | 2 |
| with parsed rules | 2 |
| with a passing test (Ushahidi Behat) | 0 |
| with expected status codes | 0 |
| write: body from a test | 0 |
| write: body from the rules | 0 |
| write: body from the handler's documentation | 0 |
| write: no body | 29 |

### Code map

| measure | value |
|---|---|
| files | 134 |
| references | 427 |
| concepts | 11 |
| concept links | 49 |
| files in no concept | 32 |

