"""
Mobile app vs a real server: for every non-AI endpoint the Flutter app calls, fetch the real reply
from the running hub and compare its structure (keys and value types, recursively) with the JSON
fixture the app's tests are built on (mobile/test/fixtures/). A key the fixture has but the server
does not send, or a different type, is a place where the app could show something wrong.
Null on either side is ignored: the app reads every field defensively. No AI endpoint is called.

    .venv/bin/python scripts/mobile_contract_check.py http://localhost:8080 reports/mobile-api-contract-<date>.md
"""

import json
import sys
import urllib.parse
import urllib.request
from pathlib import Path

FIXTURES = Path(__file__).resolve().parents[1] / "mobile" / "test" / "fixtures"


def kind(value):
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    return {str: "string", list: "list"}.get(type(value), "object")


def merged(items):
    """One object holding every key any item of a list has (the items of a list vary)."""

    out = {}
    for item in items:
        out.update({k: v for k, v in item.items() if v is not None or k not in out})
    return out


# free-form content the app shows as raw JSON (an example body, status counts keyed by code, a scenario
# step's example data): its inner keys differ per endpoint on purpose, so only its type is compared
OPAQUE = ("$.body", "$.status_counts", "$.versions[].steps[].data", "$.test_example.data")


def compare(fixture, real, path, problems):
    fk, rk = kind(fixture), kind(real)
    if "null" in (fk, rk):
        return
    if path in OPAQUE:
        if fk != rk and not (fk in ("object", "list") and rk in ("object", "list")):
            problems.append(f"`{path}`: fixture {fk}, server {rk}")
        return
    if fk != rk:
        problems.append(f"`{path}`: fixture {fk}, server {rk}")
    elif fk == "object":
        for key in fixture:
            if key not in real:
                problems.append(f"`{path}.{key}` missing from the server reply")
            else:
                compare(fixture[key], real[key], f"{path}.{key}", problems)
    elif fk == "list":
        f_items, r_items = [x for x in fixture if x is not None], [x for x in real if x is not None]
        if f_items and r_items:
            if all(isinstance(x, dict) for x in f_items + r_items):
                compare(merged(f_items), merged(r_items), f"{path}[]", problems)
            else:
                compare(f_items[0], r_items[0], f"{path}[]", problems)


def main(hub, out):
    def fetch(path, params=None):
        url = hub.rstrip("/") + path + ("?" + urllib.parse.urlencode(params) if params else "")
        with urllib.request.urlopen(url, timeout=180) as reply:
            return json.loads(reply.read())

    cases = [("healthz", "/healthz", None), ("stats", "/api/stats", None), ("repos", "/api/repos", None),
             ("assistants", "/api/assistants", None), ("history_file", "/api/history",
                                                       {"file": "src/Ushahidi/DataSource/FrontlineSMS/FrontlineSMS.php"}),
             ("sourcegraph", "/api/sourcegraph", {"q": "where is verifyEntityLoaded", "k": 10})]
    repos = [r["name"] for r in fetch("/api/repos")["repos"] if not r.get("hidden") and r.get("chunks")]
    for repo in repos:
        scenario = (fetch("/api/scenarios", {"repo": repo}).get("scenarios") or [{}])[0].get("id")
        concept = (fetch("/api/concepts", {"repo": repo}).get("concepts") or [{}])[0].get("id")
        post = next((e for e in fetch("/api/catalog", {"repo": repo})["endpoints"] if e["method"] == "POST"), None)
        cases += [
            ("questions", "/api/questions", {"repo": repo}),
            ("catalog", "/api/catalog", {"repo": repo}),
            ("concepts", "/api/concepts", {"repo": repo}),
            ("codemap", "/api/codemap", {"repo": repo}),
            ("scenarios", "/api/scenarios", {"repo": repo}),
        ]
        if post:
            cases.append(("catalog_example", "/api/catalog/example", {"method": "POST", "path": post["path"], "repo": repo}))
        if concept:
            cases += [("concept_detail", f"/api/concepts/{concept}", {"repo": repo}),
                      ("codemap_concept", f"/api/codemap/concept/{concept}", {"repo": repo})]
        if scenario:
            cases.append(("scenario_sms-flood-report", f"/api/scenarios/{scenario}", {"repo": repo}))

    rows, failures = [], 0
    for fixture, path, params in cases:
        label = path + (f" ({params['repo']})" if params and params.get("repo") else "")
        try:
            real = fetch(path, params)
        except Exception as error:   # a failing endpoint is the worst contract break
            rows.append((label, fixture, "FAIL", f"request failed: {error}"))
            failures += 1
            continue
        problems = []
        compare(json.loads((FIXTURES / f"{fixture}.json").read_text()), real, "$", problems)
        failures += bool(problems)
        rows.append((label, fixture, "OK" if not problems else "DIFF", "; ".join(problems[:6])))

    lines = ["# Mobile app vs the real server: API contract check", "",
             f"Every non-AI endpoint the Flutter app calls, for every indexed code base ({', '.join(repos)}), fetched from",
             f"{hub} and compared with the fixture the app's tests use (keys and value types; null ignored).", "",
             f"Command: `.venv/bin/python scripts/mobile_contract_check.py {hub} {out}`", "",
             f"**Result: {len(rows) - failures} of {len(rows)} replies match; {failures} differ or failed.**", "",
             "| Endpoint | Fixture | Result | Differences |", "|---|---|---|---|"]
    lines += [f"| `{a}` | {b} | {c} | {d or '–'} |" for a, b, c, d in rows]
    Path(out).write_text("\n".join(lines) + "\n")
    print(f"{len(rows) - failures} of {len(rows)} match")
    for a, b, c, d in rows:
        if c != "OK":
            print(c, a, b, "|", d[:300])
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1], sys.argv[2]))
