# The five proposed features: what was possible, what already existed, what was built

Date: 2026-10-28. For the team members who proposed the features. Built on
localhost only; nothing is on the live site yet.

The rule used for each idea: build it only if it can be done honestly from
the code, if it looks clean on screen, and only for the part the hub did not
already have. All three new pieces work without any AI call, so they cost no
Groq tokens.

| # | Proposal | Possible? | Already in the hub | Built (only the new part) |
|---|---|---|---|---|
| 1 | Disaster Scenario Simulator | Partly: the path through the code, yes; "live payload at every second" needs a running Ushahidi (PHP, MySQL), which the hub does not run | Investigate (traces a *problem* through the code), Ask (flow questions with a diagram, uses tokens) | **Scenarios tab**: 4 ready-made stories, 33 steps, each a real method with its exact lines, plain words, example data and the route |
| 2 | Code Galaxy (force-directed graph) | Yes, but a graph of all 1,384 files is an unreadable hairball, slow and "glittery" | Concept Map (the subsystems), Impact (one method's callers) | **Connections view** in the Concept Map: concepts, then one concept's classes, then one file and its neighbours |
| 3 | Blast Radius analyzer | Yes | The **Impact** button already gives one *method's* callers, endpoints, tests, history and risk | The *file-level* part, inside Connections: who depends on a file directly and within two steps, by role, endpoints that lead to it, background work in reach, risk with reasons |
| 4 | API Sandbox and payload generator | Partly: a "Try it" that sends the request needs a live Ushahidi; the full reply JSON is built at run time, so it cannot be predicted | API Catalog lists 215 endpoints with controller, method, middleware | **Example request** in each catalog row: real bodies from Ushahidi's own tests, the validation rules in plain words, cURL, the status codes the tests expect |
| 5 | Architecture Time Machine (V2 / V3 / V5) | Partly: the premise is wrong for this repository. "V2" here only *imports data* from old v2 sites, and V3 is a use-case / repository design, not Kohana MVC | Concept Map's "How the code is organised", the catalog's version filter, per-file git history | A **Compare** view in the web-report scenario: the same job in V3 and V5, layer by layer, with each path's commit activity |

## How each one was checked

- Scenarios: `tests/test_scenarios.py` fails if any step's method disappears
  from the pinned checkout; all 33 steps are located in the index
  (`reports/feature-coverage-2026-10-28.md`).
- Example requests: over all 215 catalog endpoints, 133 have a passing
  Ushahidi test to copy from; of the 83 write endpoints, 49 get a body from a
  test, 21 from the rules, 13 none (same report).
- Connections: 1,384 PHP files, 5,848 references. V3's container wiring
  (`service('repository.post')`, `$di->params[...]`) is read too; without it
  the V3 PostRepository showed 2 users instead of 16.
- Screen: `scripts/ui_check.py` (no AI call) passes on desktop and at phone
  width with no sideways scrolling; screenshots in `reports/ui-2026-10-28/`,
  log in `reports/ui-check-2026-10-28.log`.
