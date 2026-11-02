"""
Scenario walkthroughs: real disaster-response stories followed step by step
through the Ushahidi code (added 2026-10-28). No LLM.

The stories are written by hand from the code at the pinned commit
(data/scenarios_<repo>.json): each step names a file and a symbol
("Class::method") and says in plain words what happens there, so a
volunteer can follow a report from the citizen's phone to the database
without knowing any class names first. At request time every step is
joined with the index (its exact line range, hence a GitHub link) and an
entry step with the API catalog (where its route is declared, and the
route's middleware). A step the index does not hold is found in the
checkout by its "function name(" line, so its link still works;
tests/test_scenarios.py fails when a step no longer exists at all.

A scenario can have several versions (the V5 API and the older V3 API) and
a "compare" table: the same job done by two generations of the code, with
the commit activity of each path from the git history.
"""

import json
import re
import threading
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"

# what the colour of a step means; the UI shows these as a legend
LAYERS = {
    "entry": "Request arrives",
    "check": "Checks",
    "logic": "Logic",
    "store": "Saved",
    "after": "Side effects",
    "reply": "Reply",
}

_DATA = {}
_LOCK = threading.Lock()


def data_path(repo):
    return DATA_DIR / f"scenarios_{repo}.json"


def load(repo):
    """The scenario file of `repo` ({} when there is none), read once per process."""

    with _LOCK:
        if repo not in _DATA:
            path = data_path(repo)
            _DATA[repo] = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
        return _DATA[repo]


def split_symbol(symbol):
    """
    ("Class", "method") from "Class::method"; ("Class", "") for a bare class
    name; ("", "function") for a bare snake_case name (a Python module-level
    function, such as a FastAPI route handler, has no class).
    """

    cls, sep, method = str(symbol or "").partition("::")
    cls, method = cls.strip(), method.strip()
    if not sep and cls and not cls[0].isupper():
        return "", cls
    return cls, method


def outline(data):
    """What the Scenarios tab lists first: one card per story, without the steps."""

    return [{
        "id": s["id"], "title": s["title"], "actor": s.get("actor", ""), "icon": s.get("icon", ""), "story": s.get("story", ""),
        "versions": [{"id": v["id"], "label": v["label"], "steps": len(v.get("steps", []))} for v in s.get("versions", [])],
        "compare": bool(s.get("compare")),
    } for s in data.get("scenarios", [])]


def find_scenario(data, scenario_id):
    return next((s for s in data.get("scenarios", []) if s.get("id") == scenario_id), None)


def chunk_index(metadata):
    """{(source, class, method): (start_line, end_line)} of the indexed chunks; method "" for a class chunk."""

    index = {}
    for m in metadata:
        key = (m.get("source"), m.get("class") or "", m.get("method") or "")
        index.setdefault(key, (m.get("start_line"), m.get("end_line")))
    return index


def line_in_file(root, file, cls, method):
    """1-based line of "function method(" (or of "class Cls" without a method) in the checkout, or None."""

    if not root or not file:
        return None
    try:
        lines = (Path(root) / file).read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if str(file).endswith(".py"):
        pattern = re.compile(rf"^\s*(?:async\s+)?def\s+{re.escape(method)}\s*\(" if method else rf"^\s*class\s+{re.escape(cls)}\b")
    else:
        pattern = re.compile(rf"\bfunction\s+{re.escape(method)}\s*\(" if method else rf"\b(?:class|trait|interface)\s+{re.escape(cls)}\b")
    return next((number for number, line in enumerate(lines, 1) if pattern.search(line)), None)


def route_key(method, path):
    """
    "POST /v5/posts" with the trailing slash dropped, so "/api/v2/projects/" and "/api/v2/projects"
    meet, and typed parameters written plain ("{project_id:int}" -> "{project_id}", Litestar's style).
    """

    path = re.sub(r"\{(\w+):[^}]+\}", r"{\1}", str(path or "/"))
    return f"{method} {path.rstrip('/') or '/'}"


def route_index(catalog):
    """{"POST /v5/posts": endpoint} from the API catalog."""

    return {route_key(e.get("method"), e.get("path")): e for e in (catalog or {}).get("endpoints", [])}


def resolve_step(step, index, root=None, routes=None):
    """
    A step with its line range and where it was found ("index", "file" or
    "missing") and, for a step that names a route, where the route is
    declared and its middleware (None when the catalog does not have it).
    """

    cls, method = split_symbol(step.get("symbol"))
    out = {**step, "class": cls, "method": method, "start_line": None, "end_line": None, "found": "missing"}
    hit = index.get((step.get("file"), cls, method))
    if hit:
        out.update(start_line=hit[0], end_line=hit[1], found="index")
    else:
        line = line_in_file(root, step.get("file"), cls, method)
        if line:
            out.update(start_line=line, end_line=line, found="file")
    if step.get("route"):
        verb, _, route_path = str(step["route"]).partition(" ")
        e = (routes or {}).get(route_key(verb, route_path))
        out["route_info"] = {"method": e.get("method"), "path": e.get("path"), "file": e.get("route_file"),
                             "line": e.get("route_line"), "middleware": e.get("middleware") or []} if e else None
    return out


def detail(scenario, metadata, root=None, catalog=None, history=None):
    """
    One scenario with every step resolved. history(file) -> {commits, first,
    last} or None gives the compare table each path's commit activity.
    """

    index = chunk_index(metadata)
    routes = route_index(catalog)
    versions = [{**v, "steps": [resolve_step(s, index, root, routes) for s in v.get("steps", [])]}
                for v in scenario.get("versions", [])]
    out = {**scenario, "versions": versions, "layers": LAYERS}
    compare = scenario.get("compare")
    if compare:
        activity = []
        for a in compare.get("activity", []):
            h = (history(a["file"]) if history else None) or {}
            activity.append({**a, "commits": h.get("commits"), "first": h.get("first"), "last": h.get("last")})
        out["compare"] = {**compare, "activity": activity}
    return out
