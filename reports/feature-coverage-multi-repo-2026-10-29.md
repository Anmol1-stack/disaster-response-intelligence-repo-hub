# Feature coverage — 2026-10-29 10:24

Command: `python tools/feature_coverage.py --base http://localhost:8080 --repo ushahidi --repo tasking_manager` (from `rag/`). No LLM call.

## Repository: ushahidi

### Scenarios

| scenario | version | steps | located in the index | only in the checkout | missing | route steps (found) |
|---|---|---|---|---|---|---|
| sms-flood-report | shared | 9 | 9 | 0 | 0 | 0 (0) |
| web-report | v5 | 7 | 7 | 0 | 0 | 1 (1) |
| web-report | v3 | 7 | 7 | 0 | 0 | 1 (1) |
| csv-import | v5 | 5 | 5 | 0 | 0 | 3 (3) |
| verify-and-notify | v5 | 5 | 5 | 0 | 0 | 1 (1) |

### Example requests (every API catalog endpoint)

| measure | endpoints |
|---|---|
| endpoints | 215 |
| write endpoints | 83 |
| with a form request / DTO | 46 |
| with parsed rules | 42 |
| with a passing test (Ushahidi Behat) | 133 |
| with expected status codes | 136 |
| write: body from a test | 49 |
| write: body from the rules | 21 |
| write: body from the handler's documentation | 0 |
| write: no body | 13 |

### Code map

| measure | value |
|---|---|
| files | 1,417 |
| references | 5,866 |
| concepts | 10 |
| concept links | 53 |
| files in no concept | 234 |

## Repository: tasking_manager

### Scenarios

| scenario | version | steps | located in the index | only in the checkout | missing | route steps (found) |
|---|---|---|---|---|---|---|
| map-a-task | api | 9 | 9 | 0 | 0 | 1 (1) |
| validate-mapped-tasks | api | 9 | 9 | 0 | 0 | 1 (1) |
| create-flood-project | api | 9 | 9 | 0 | 0 | 1 (1) |
| osm-sign-in | api | 8 | 8 | 0 | 0 | 1 (1) |

### Example requests (every API catalog endpoint)

| measure | endpoints |
|---|---|
| endpoints | 198 |
| write endpoints | 77 |
| with a form request / DTO | 26 |
| with parsed rules | 47 |
| with a passing test (Ushahidi Behat) | 0 |
| with expected status codes | 172 |
| write: body from a test | 0 |
| write: body from the rules | 0 |
| write: body from the handler's documentation | 44 |
| write: no body | 33 |

### Code map

| measure | value |
|---|---|
| files | 160 |
| references | 1,416 |
| concepts | 10 |
| concept links | 73 |
| files in no concept | 0 |

