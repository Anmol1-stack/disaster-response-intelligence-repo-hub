"""
Coverage of the 2026-10-28 features (Scenarios, Example request, Code map),
read from a running app: no LLM, no second copy of the embedding model.

- Scenarios: how many steps the index locates exactly ("index"), only in the
  checkout ("file") or not at all ("missing"); route steps with their route.
- Example requests: over every API catalog endpoint, how many have a form
  request with rules, a passing Ushahidi test to copy from, and a body
  (from a test, or generated from the rules) for each write endpoint.
- Code map: files, references, links between concepts.

    python tools/feature_coverage.py                      # app on http://localhost:8080, default repository
    python tools/feature_coverage.py --repo ushahidi --repo tasking_manager   # one section per repository
    python tools/feature_coverage.py --base http://localhost:8001
Writes reports/feature-coverage-<date>.md / .json.
"""

import argparse
import json
import urllib.parse
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

REPORTS_DIR = Path(__file__).resolve().parents[2] / "reports"


def get(base, route, **params):
    params = {k: v for k, v in params.items() if v is not None}
    url = base.rstrip("/") + route + ("?" + urllib.parse.urlencode(params) if params else "")
    with urllib.request.urlopen(url, timeout=60) as response:
        return json.load(response)


def measure(base, repo=None):
    """The numbers for one repository (None = the API's default repository)."""

    out = {"repo": repo, "scenarios": [], "examples": Counter(), "code_map": {}}
    for card in get(base, "/api/scenarios", repo=repo)["scenarios"]:
        detail = get(base, f"/api/scenarios/{card['id']}", repo=repo)
        for version in detail["versions"]:
            found = Counter(step["found"] for step in version["steps"])
            routes = [step for step in version["steps"] if step.get("route")]
            out["scenarios"].append({"id": card["id"], "version": version["id"], "steps": len(version["steps"]), **found,
                                     "routes": len(routes), "routes_found": sum(1 for s in routes if s.get("route_info"))})
    catalog = get(base, "/api/catalog", repo=repo)
    examples = out["examples"]
    for endpoint in catalog["endpoints"]:
        e = get(base, "/api/catalog/example", method=endpoint["method"], path=endpoint["path"], repo=repo)
        write = endpoint["method"] in ("POST", "PUT", "PATCH")
        examples["endpoints"] += 1
        examples["write endpoints"] += write
        examples["with a form request / DTO"] += bool(e["request_class"])
        examples["with parsed rules"] += bool(e["rules"])
        examples["with a passing test (Ushahidi Behat)"] += bool(e["test_example"])
        examples["with expected status codes"] += bool(e["outcomes"])
        examples["write: body from a test"] += write and e["body_source"] == "test"
        examples["write: body from the rules"] += write and e["body_source"] == "rules"
        examples["write: body from the handler's documentation"] += write and e["body_source"] == "docs"
        examples["write: no body"] += write and not e["body_source"]
    code_map = get(base, "/api/codemap", repo=repo)
    out["code_map"] = {"files": code_map["files"], "references": code_map["edge_count"], "concepts": len(code_map["nodes"]),
                       "concept links": len(code_map["edges"]), "files in no concept": code_map["unassigned"]}
    out["examples"] = dict(examples)
    return out


def render(results, when, base):
    lines = [f"# Feature coverage — {when}", "",
             f"Command: `python tools/feature_coverage.py --base {base}" + "".join(f" --repo {r['repo']}" for r in results if r["repo"])
             + "` (from `rag/`). No LLM call.", ""]
    for result in results:
        lines += [f"## Repository: {result['repo'] or 'default'}", "",
                  "### Scenarios", "", "| scenario | version | steps | located in the index | only in the checkout | missing | route steps (found) |",
                  "|---|---|---|---|---|---|---|"]
        for s in result["scenarios"]:
            lines.append(f"| {s['id']} | {s['version']} | {s['steps']} | {s.get('index', 0)} | {s.get('file', 0)} | {s.get('missing', 0)} | "
                         f"{s['routes']} ({s['routes_found']}) |")
        if not result["scenarios"]:
            lines.append("| (no scenario file for this repository) | | | | | | |")
        lines += ["", "### Example requests (every API catalog endpoint)", "", "| measure | endpoints |", "|---|---|"]
        lines += [f"| {k} | {v} |" for k, v in result["examples"].items()]
        lines += ["", "### Code map", "", "| measure | value |", "|---|---|"]
        lines += [f"| {k} | {v:,} |" for k, v in result["code_map"].items()]
        lines.append("")
    return "\n".join(lines) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--base", default="http://localhost:8080")
    parser.add_argument("--repo", action="append", default=[], help="repository to measure (repeatable; default: the API's default repository)")
    parser.add_argument("--out", help="report path without extension (default: reports/feature-coverage-<date>)")
    args = parser.parse_args()
    results = [measure(args.base, repo) for repo in (args.repo or [None])]
    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    report = render(results, when, args.base)
    print(report)
    REPORTS_DIR.mkdir(exist_ok=True)
    stem = Path(args.out) if args.out else REPORTS_DIR / f"feature-coverage-{when[:10]}"
    stem.with_suffix(".md").write_text(report, encoding="utf-8")
    stem.with_suffix(".json").write_text(json.dumps({"when": when, "base": args.base, "repos": results}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
