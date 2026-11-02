"""
Code map: which Ushahidi files depend on which, as pictures small enough
to read (added 2026-10-28). No LLM.

Edges come from the PHP source of the checkout, read once per process: a
file depends on a class when it imports it (`use A\\B\\C;`), names it fully
qualified (`\\A\\B\\C`, route strings such as 'A\\B\\C@method' included) or
relative to an import (`V3\\Repository\\PostRepository` after `use
Ushahidi\\Modules\\V3;`), or names a class of its own namespace, which PHP
needs no import for. Extends and implements fall under the same rules. V3
also wires classes by name through its container, so those links are read
too: `$di->set('repository.post', ...X::class)` names a service,
`service('repository.post')` uses it, `$di->params[A::class][...] =
$di->lazyGet('repository.post')` makes A depend on it, and Laravel's
`bind(Interface::class, Concrete::class)` links an interface to the class
that answers for it. An unused import still counts, so an edge means
"refers to", not "calls".

A whole-codebase graph (about 1,400 files) is an unreadable hairball, so
there are three views, each a few dozen nodes at most:
- concepts: the Concept Map's top-level concepts as nodes, an edge weighted
  by the file-level dependencies that cross from one concept to another;
- one concept: its most connected classes, laid out by role (entry,
  checks, logic, data);
- one file: who uses it (upstream) and what it uses (downstream), plus the
  reach of a change ("blast radius"): dependents within two steps by role,
  the API endpoints whose handler is among them, the tests that name the
  class, and a rule-of-thumb risk with its reasons.
The method-level view of a change stays in impact.py (the Impact button).
"""

import re
import threading
from collections import Counter, defaultdict
from pathlib import Path

from api_catalog import blank_comments, blank_python_comments, module_name

SOURCE_DIRS = ("src", "app")

# Python repositories (the Tasking Manager, this project): a file depends on
# the modules it imports (`from backend.services.x import Y`, `import a.b`);
# the chunks' namespace is the dotted module path, so the two agree.
_PY_FROM = re.compile(r"^\s*from\s+([\w.]+)\s+import\s+([^\n(]+|\([^)]*\))", re.MULTILINE)
_PY_IMPORT = re.compile(r"^\s*import\s+([\w.]+(?:\s*,\s*[\w.]+)*)", re.MULTILINE)
_PY_CLASS = re.compile(r"^class\s+(\w+)", re.MULTILINE)
TEST_DIR = "tests"

# (role, pattern over the repository path): the first match wins, so the order matters.
# The PHP patterns are Ushahidi's Laravel layout; the Python ones the Tasking
# Manager's FastAPI layout (backend/api = handlers, services, models, dtos).
ROLES = (
    ("test", r"^tests/"),
    ("route", r"/routes/|^backend/routes\.py$"),
    ("console", r"/Console/"),
    ("job", r"/Jobs?/|Job\.php$|cron_jobs\.py$"),
    ("policy", r"Policy\.php$|Authorizer\.php$|/Policies/|/Authorizer/|authentication_service\.py$"),
    ("controller", r"Controller\.php$|^backend/api/.*\.py$"),
    ("request", r"/Requests?/|Request\.php$"),
    ("validator", r"/Validator/|Validator\.php$"),
    ("handler", r"Handler\.php$"),
    ("command", r"/Commands/|Command\.php$"),
    ("query", r"/Queries/|Query\.php$"),
    ("usecase", r"/Usecase/"),
    ("messaging", r"^backend/services/messaging/"),
    ("service", r"^backend/services/.*\.py$"),
    ("listener", r"/Listeners?/|Listener\.php$|Subscriber\.php$"),
    ("event", r"/Events?/|Event\.php$"),
    ("repository", r"Repository\.php$|/Repository/"),
    ("resource", r"/Resources?/|Resource\.php$|Collection\.php$|/Formatter/|Transformer|^backend/models/dtos/"),
    ("model", r"/Models?/|/Entity/|/Entities/|^backend/models/postgis/"),
    ("datasource", r"/DataSource/"),
    ("wiring", r"ServiceProvider\.php$|/ContainerConfig/|/Providers?/|^backend/(main|db|config|pagination|exceptions)\.py$"),
)

ROLE_LABELS = {
    "test": "Test", "route": "Routes", "console": "Console command", "controller": "Controller", "request": "Request check",
    "policy": "Permission", "validator": "Validator", "handler": "Handler", "command": "Command", "query": "Query",
    "usecase": "Use case", "service": "Service", "messaging": "Messaging", "listener": "Listener", "event": "Event",
    "job": "Background job", "repository": "Repository", "model": "Model / entity", "resource": "Response shape",
    "datasource": "Data source", "wiring": "Wiring", "other": "Other",
}

# columns of the concept view, left to right: where a request enters, is checked, handled, stored
GROUPS = (
    ("entry", "Entry", ("route", "controller", "datasource", "console")),
    ("checks", "Checks", ("request", "policy", "validator")),
    ("logic", "Logic", ("usecase", "service", "command", "query", "handler", "event", "listener", "job", "messaging")),
    ("data", "Data", ("repository", "model", "resource")),
    ("other", "Other", ("wiring", "other")),
)

SIDE_EFFECT_ROLES = ("listener", "job", "console", "event", "datasource", "messaging")

_ROLE_PATTERNS = [(role, re.compile(pattern)) for role, pattern in ROLES]
_DECLARATION = re.compile(r"^\s*(?:abstract\s+|final\s+|readonly\s+)*(?:class|interface|trait|enum)\s+(\w+)", re.MULTILINE)
_NAMESPACE = re.compile(r"^\s*namespace\s+([\w\\]+)\s*;", re.MULTILINE)
_USE = re.compile(r"^\s*use\s+\\?([\w\\]+)(?:\s+as\s+(\w+))?\s*;", re.MULTILINE)
_GROUP_USE = re.compile(r"^\s*use\s+\\?([\w\\]+)\\\{([^}]*)\}\s*;", re.MULTILINE)
_QUALIFIED = re.compile(r"\\?\b((?:Ushahidi|App)(?:\\{1,2}\w+)+)")
_RELATIVE = re.compile(r"(?<![\\\w$])([A-Za-z_]\w*(?:\\\w+)+)")
_WORD = re.compile(r"\b[A-Z]\w+\b")
_DI_SET = re.compile(r"\$di->set\(\s*'([^']+)'\s*,([^;]+);")
_DI_WIRE = re.compile(r"\$di->(?:params|setters)\[\s*([\\\w]+)::class\s*\](?:\[[^\]]*\])*\s*=\s*([^;]+);")
_BIND = re.compile(r"->(?:bind|singleton)\(\s*([\\\w]+)::class\s*,\s*([\\\w]+)::class")
_SERVICE = re.compile(r"\bservice\(\s*'([^']+)'")
_CLASS_REF = re.compile(r"([\\\w]+)::class")
_LAZY_GET = re.compile(r"lazyGet\(\s*'([^']+)'")

_GRAPHS = {}
_LOCK = threading.Lock()


# where a file sits, shown next to its name: PostRepository exists in V3, V5 and as a contract
AREAS = (("/Modules/V5/", "V5"), ("/Modules/V3/", "V3"), ("/Modules/V2/", "V2"), ("src/Ushahidi/Core/", "Core"),
         ("src/Ushahidi/Contracts/", "Contract"), ("src/Ushahidi/DataSource/", "DataSource"), ("src/Ushahidi/Authzn/", "Authzn"),
         ("src/Ushahidi/Multisite/", "Multisite"), ("src/Ushahidi/Addons/", "Addons"), ("app/", "App"),
         ("backend/api/", "API"), ("backend/services/", "Services"), ("backend/models/postgis/", "Models"),
         ("backend/models/dtos/", "DTOs"), ("tests/", "Tests"))


def area_of(path):
    return next((label for marker, label in AREAS if marker in path or path.startswith(marker)), "")


def role_of(path):
    for role, pattern in _ROLE_PATTERNS:
        if pattern.search(path):
            return role
    return "other"


def group_of(role):
    return next((g for g, _, roles in GROUPS if role in roles), "other")


def parse_php(text):
    """What one PHP file says about dependencies: namespace, declared classes, referenced names, container wiring."""

    clean = blank_comments(text)
    match = _NAMESPACE.search(clean)
    ns = match.group(1) if match else ""
    aliases = {}
    for full, alias in _USE.findall(clean):
        aliases[alias or full.rsplit("\\", 1)[-1]] = full
    for prefix, names in _GROUP_USE.findall(clean):
        for name in filter(None, (n.strip() for n in names.split(","))):
            full, _, alias = name.partition(" as ")
            aliases[(alias or full).strip().rsplit("\\", 1)[-1]] = f"{prefix}\\{full.strip()}"

    def resolve(name):
        name = name.replace("\\\\", "\\")
        if name.startswith("\\"):
            return name[1:]
        head, _, rest = name.partition("\\")
        if head in aliases:
            return aliases[head] + ("\\" + rest if rest else "")
        if head in ("Ushahidi", "App") and rest:   # written absolute in practice (strings, docblocks)
            return name
        return f"{ns}\\{name}".lstrip("\\")

    referenced = set(aliases.values())
    referenced |= {q.replace("\\\\", "\\") for q in _QUALIFIED.findall(text)}   # also inside strings: 'App\\X@y'
    referenced |= {resolve(r) for r in _RELATIVE.findall(clean)}
    services = {}
    for key, rhs in _DI_SET.findall(clean):
        classes, alias = _CLASS_REF.findall(rhs), _LAZY_GET.search(rhs)
        services[key] = ("class", resolve(classes[0])) if classes else ("alias", alias.group(1)) if alias else None
    wiring = [(resolve(owner), [resolve(c) for c in _CLASS_REF.findall(rhs)], _LAZY_GET.findall(rhs)) for owner, rhs in _DI_WIRE.findall(clean)]
    return {
        "namespace": ns, "declared": _DECLARATION.findall(clean), "referenced": referenced, "words": set(_WORD.findall(clean)),
        "services": {k: v for k, v in services.items() if v}, "wiring": wiring, "service_calls": set(_SERVICE.findall(clean)),
        "binds": [(resolve(a), resolve(b)) for a, b in _BIND.findall(clean)],
    }


def service_classes(parsed):
    """{container key: qualified class} from every `$di->set(...)`, aliases (lazyGet of another key) followed."""

    raw = {}
    for facts in parsed.values():
        raw.update(facts["services"])
    resolved = {}
    for key in raw:
        kind, value, hops = *raw[key], 0
        while kind == "alias" and value in raw and hops < 4:
            kind, value = raw[value]
            hops += 1
        if kind == "class":
            resolved[key] = value
    return resolved


def parse_python(text, path):
    """
    What one Python module says about dependencies: its dotted module name,
    the classes it declares and the modules it imports (`from a.b import c`
    names a.b and, when c is a module too, a.b.c; `import a.b` names a.b;
    a relative import is resolved against the module's own package).
    """

    clean = blank_python_comments(text)
    module = module_name(path)
    package = module.rsplit(".", 1)[0] if "." in module else ""
    if module.endswith(".__init__"):
        package = module[:-len(".__init__")]
    imported = set()
    for source, names in _PY_FROM.findall(clean):
        if source.startswith("."):
            dots = len(source) - len(source.lstrip("."))
            base = package.split(".")
            base = base[:len(base) - (dots - 1)] if dots > 1 else base
            source = ".".join(p for p in base + [source.lstrip(".")] if p)
        imported.add(source)
        for name in re.findall(r"\w+", names.replace("import", " ")):
            if name != "as":
                imported.add(f"{source}.{name}")
    for group in _PY_IMPORT.findall(clean):
        for name in group.split(","):
            imported.add(name.strip())
    return {"module": module, "declared": _PY_CLASS.findall(clean), "imported": imported}


def build(files, python_root=""):
    """
    The graph from {repository path: source text}: nodes {path: {name,
    qualified, role}}, uses {path: set(paths)} and used_by (the reverse).
    PHP files link by class name (see the module docstring), Python files by
    the modules they import. `python_root`: the folder the code's own imports
    start from ("src/backend" for the Drone / Field Tasking Managers, whose
    code says `from app.tasks import ...`), so those imports find their files.
    """

    root_prefix = (str(python_root).strip("/") + "/") if python_root else ""

    nodes, by_name, by_namespace, parsed, by_module = {}, {}, defaultdict(dict), {}, {}
    python = {}
    for path, text in files.items():
        if path.endswith(".py"):
            facts = parse_python(text, path)
            python[path] = facts
            name = facts["declared"][0] if facts["declared"] else Path(path).stem
            nodes[path] = {"name": name, "qualified": facts["module"], "role": role_of(path)}
            by_module[facts["module"]] = path
            if facts["module"].endswith(".__init__"):
                by_module[facts["module"][:-len(".__init__")]] = path
            if root_prefix and path.startswith(root_prefix):
                rooted = module_name(path[len(root_prefix):])
                by_module.setdefault(rooted, path)
                if rooted.endswith(".__init__"):
                    by_module.setdefault(rooted[:-len(".__init__")], path)
            continue
        facts = parse_php(text)
        parsed[path] = facts
        ns, declared = facts["namespace"], facts["declared"]
        name = declared[0] if declared else Path(path).stem
        nodes[path] = {"name": name, "qualified": f"{ns}\\{name}".lstrip("\\"), "role": role_of(path)}
        for declared_name in declared:
            by_name.setdefault(f"{ns}\\{declared_name}".lstrip("\\"), path)
            by_namespace[ns].setdefault(declared_name, path)
    services = {key: by_name[q] for key, q in service_classes(parsed).items() if q in by_name}
    uses, used_by = defaultdict(set), defaultdict(set)

    def link(source, target):
        if source and target and source != target:
            uses[source].add(target)
            used_by[target].add(source)

    for path, facts in parsed.items():
        ns = facts["namespace"]
        for q in facts["referenced"]:
            link(path, by_name.get(q))
        for word in facts["words"] & by_namespace.get(ns, {}).keys():
            link(path, by_namespace[ns][word])
        for key in facts["service_calls"]:
            link(path, services.get(key))
        for owner, classes, keys in facts["wiring"]:   # the container injects these into the owner class
            for target in [by_name.get(c) for c in classes] + [services.get(k) for k in keys]:
                link(by_name.get(owner), target)
        for abstract, concrete in facts["binds"]:      # whoever asks for the interface gets the concrete class
            link(by_name.get(abstract), by_name.get(concrete))
    for path, facts in python.items():
        for module in facts["imported"]:
            link(path, by_module.get(module))
    return {"nodes": nodes, "uses": dict(uses), "used_by": dict(used_by)}


LANGUAGE_GLOBS = {"php": "*.php", "python": "*.py"}


def read_checkout(root, include_dirs=None, languages=("php",)):
    """
    {repository path: text} of the code files under the indexed folders
    (src/ and app/ for Ushahidi unless the repository names its own) plus
    tests/, for every language the repository is indexed in. Vendored
    code, migrations and caches are left out.
    """

    files = {}
    folders = tuple(sorted(include_dirs)) if include_dirs else SOURCE_DIRS
    patterns = [LANGUAGE_GLOBS[lang] for lang in languages if lang in LANGUAGE_GLOBS]
    for folder in folders + (TEST_DIR,):
        base = Path(root) / folder
        for pattern in patterns:
            for path in sorted(base.rglob(pattern)) if base.is_dir() else []:
                relative = path.relative_to(root).as_posix()
                if "/vendor/" in path.as_posix() or "/migrations/" in "/" + relative or "__pycache__" in relative:
                    continue
                try:
                    files[relative] = path.read_text(encoding="utf-8", errors="replace")
                except OSError:
                    continue
    return files


def get_graph(root, concept_of=None, include_dirs=None, languages=("php",), python_root=""):
    """The checkout's graph, built once per process; concept_of(path) -> concept id or None tags each node."""

    key = str(root)
    with _LOCK:
        if key not in _GRAPHS:
            graph = build(read_checkout(root, include_dirs, languages), python_root)
            for path, node in graph["nodes"].items():
                node["concept"] = concept_of(path) if concept_of and node["role"] != "test" else None
            _GRAPHS[key] = graph
        return _GRAPHS[key]


def code_nodes(graph, paths):
    """The paths that are application code (not tests)."""

    return [p for p in paths if graph["nodes"].get(p, {}).get("role") != "test"]


def node_info(graph, path):
    node = graph["nodes"][path]
    return {"file": path, "name": node["name"], "area": area_of(path), "role": node["role"], "group": group_of(node["role"]), "concept": node.get("concept"),
            "used_by": len(code_nodes(graph, graph["used_by"].get(path, ()))), "uses": len(graph["uses"].get(path, ()))}


# ---- the three views ----------------------------------------------------------------------

def concept_view(graph, concepts):
    """Top-level concepts as nodes; edges {source, target, weight} = file dependencies from one concept to another."""

    files = Counter(n["concept"] for n in graph["nodes"].values() if n.get("concept"))
    weights = Counter()
    for path, targets in graph["uses"].items():
        source = graph["nodes"][path].get("concept")
        for target in targets:
            other = graph["nodes"][target].get("concept")
            if source and other and source != other:
                weights[(source, other)] += 1
    code = [n for n in graph["nodes"].values() if n["role"] != "test"]
    return {
        "nodes": [{"id": c["id"], "name": c["name"], "tagline": c.get("tagline", ""), "files": files.get(c["id"], 0)} for c in concepts],
        "edges": [{"source": s, "target": t, "weight": w} for (s, t), w in weights.most_common()],
        "files": len(code), "unassigned": sum(1 for n in code if not n.get("concept")),
        "edge_count": sum(len(v) for v in graph["uses"].values()),
    }


def concept_classes(graph, concept_id, limit=24):
    """The concept's most connected files (by links inside the whole code base), with the links among them."""

    members = [p for p, n in graph["nodes"].items() if n.get("concept") == concept_id]

    def degree(path):
        return len(code_nodes(graph, graph["used_by"].get(path, ()))) + len(graph["uses"].get(path, ()))

    shown = sorted(members, key=lambda p: (-degree(p), p))[:limit]
    chosen = set(shown)
    edges = [{"source": p, "target": t} for p in shown for t in sorted(graph["uses"].get(p, ())) if t in chosen]
    return {"concept": concept_id, "total": len(members), "nodes": [node_info(graph, p) for p in shown], "edges": edges}


def reach(graph, path, steps=2):
    """Files that depend on `path` within `steps` hops (tests left out), each with its distance."""

    found, frontier = {}, {path}
    for distance in range(1, steps + 1):
        nxt = set()
        for current in frontier:
            for dependent in code_nodes(graph, graph["used_by"].get(current, ())):
                if dependent != path and dependent not in found:
                    found[dependent] = distance
                    nxt.add(dependent)
        frontier = nxt
    return found


def assess(direct, endpoints, tests, side_effects):
    """("low" | "medium" | "high", reasons): a transparent rule of thumb over the counts, not a guarantee."""

    points, reasons = 0, []
    if direct:
        points += 3 if direct >= 15 else 2 if direct >= 5 else 1
        reasons.append(f"{direct} file{'s' if direct != 1 else ''} use it directly")
    if endpoints:
        points += 3 if endpoints >= 10 else 2 if endpoints >= 3 else 1
        reasons.append(f"{endpoints} API endpoint{'s' if endpoints != 1 else ''} lead to it within two steps")
    if side_effects:
        points += 1
        reasons.append(f"background work in reach ({len(side_effects)}: listeners, jobs, console commands)")
    if not tests:
        points += 1
        reasons.append("no test file refers to it")
    else:
        reasons.append(f"{tests} test file{'s' if tests != 1 else ''} refer to it")
    return ("high" if points >= 6 else "medium" if points >= 3 else "low"), reasons


def file_view(graph, path, catalog=None, limit=14):
    """One file: its users and dependencies (upstream / downstream) and the blast radius of changing it."""

    if path not in graph["nodes"]:
        return None
    upstream = code_nodes(graph, graph["used_by"].get(path, ()))
    downstream = sorted(graph["uses"].get(path, ()))
    tests = sorted(p for p in graph["used_by"].get(path, ()) if graph["nodes"][p]["role"] == "test")
    near = reach(graph, path)
    handlers = set(near) | {path}
    endpoints = [e for e in (catalog or {}).get("endpoints", []) if (e.get("handler") or {}).get("file") in handlers]
    roles = Counter(graph["nodes"][p]["role"] for p in near)
    side = sorted({graph["nodes"][p]["name"] for p in near if graph["nodes"][p]["role"] in SIDE_EFFECT_ROLES})
    risk, reasons = assess(len(upstream), len(endpoints), len(tests), side)

    def ordered(paths):
        return sorted(paths, key=lambda p: ([g for g, _, _ in GROUPS].index(group_of(graph["nodes"][p]["role"])), graph["nodes"][p]["name"]))

    return {
        "node": node_info(graph, path),
        "upstream": [node_info(graph, p) for p in ordered(upstream)[:limit]], "upstream_total": len(upstream),
        "downstream": [node_info(graph, p) for p in ordered(downstream)[:limit]], "downstream_total": len(downstream),
        "blast": {
            "risk": risk, "reasons": reasons,
            "direct": len(upstream), "two_steps": len(near),
            "by_role": [{"role": r, "label": ROLE_LABELS[r], "count": n} for r, n in roles.most_common()],
            "endpoints": [{k: e.get(k) for k in ("method", "path", "controller", "action")} for e in endpoints[:12]],
            "endpoint_total": len(endpoints),
            "tests": tests[:8], "test_total": len(tests),
            "side_effects": side[:10],
        },
    }


def search(graph, query, limit=12):
    """Files whose class name or path contains the query: exact name, then prefix, then anywhere; code before tests."""

    q = query.strip().lower()
    if len(q) < 2:
        return []
    hits = []
    for path, node in graph["nodes"].items():
        name = node["name"].lower()
        if q == name:
            rank = 0
        elif name.startswith(q):
            rank = 1
        elif q in name:
            rank = 2
        elif q in path.lower():
            rank = 3
        else:
            continue
        hits.append((rank, node["role"] == "test", len(name), path))
    return [node_info(graph, path) for *_, path in sorted(hits)[:limit]]
