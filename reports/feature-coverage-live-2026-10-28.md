# Feature coverage — 2026-10-28 21:04

Command: `python tools/feature_coverage.py --base https://13-210-119-136.sslip.io` (from `rag/`). No LLM call.

## Scenarios

| scenario | version | steps | located in the index | only in the checkout | missing | route steps (found) |
|---|---|---|---|---|---|---|
| sms-flood-report | shared | 9 | 9 | 0 | 0 | 0 (0) |
| web-report | v5 | 7 | 7 | 0 | 0 | 1 (1) |
| web-report | v3 | 7 | 7 | 0 | 0 | 1 (1) |
| csv-import | v5 | 5 | 5 | 0 | 0 | 3 (3) |
| verify-and-notify | v5 | 5 | 5 | 0 | 0 | 1 (1) |

## Example requests (every API catalog endpoint)

| measure | endpoints |
|---|---|
| endpoints | 215 |
| write endpoints | 83 |
| with a form request | 46 |
| with parsed rules | 42 |
| with a passing Ushahidi test | 133 |
| with expected status codes | 136 |
| write: body from a test | 49 |
| write: body from the rules | 21 |
| write: no body | 13 |

## Code map

| measure | value |
|---|---|
| files | 1,384 |
| references | 5,848 |
| concept links | 53 |
| files in no concept | 234 |
