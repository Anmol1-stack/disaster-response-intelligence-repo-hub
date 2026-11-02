"""
Impact analysis: what could break if one method changes - asked before a
rushed fix during a crisis. No LLM; everything comes from the index's
chunk metadata, the API catalog, the test files and the git history.

- Callers: chunks whose recorded calls ("$entity->getId | Post::find")
  name the method. "certain" = a call on $this/self/static/parent inside
  the same class, or Class::method; "likely" = a call on a variable whose
  declared parameter type is the method's class; "possible" = the same
  method name on some other object (common names such as get or update
  give many of these, so they are counted separately).
- Endpoints: API catalog routes handled by the method, or by one of its
  certain / likely callers.
- Tests: Ushahidi test files that mention the class (and the method).
- History: how often the file changed and who changed it (git_history).
- Risk: a transparent rule of thumb over those counts; the reasons are
  returned with it.
"""

import json
import re
import threading
from pathlib import Path

DATA_DIR = Path(__file__).resolve().parent / "data"

# Methods so generic that a same-name call says nothing on its own
COMMON_METHODS = {
    "get", "set", "find", "first", "all", "create", "update", "delete", "save", "index", "show", "store", "destroy",
    "handle", "toarray", "getid", "execute", "run", "make", "fill", "count", "exists", "__construct", "__invoke",
}

_HISTORY = {}
_TESTS = {}
_RELATIONS = {}
_LOCK = threading.Lock()

_CLASS_DECL = re.compile(r"\b(?:abstract\s+|final\s+)?(?:class|trait|interface)\s+(\w+)"
                         r"(?:\s+extends\s+([\w\\, ]+?))?(?:\s+implements\s+[\w\\, ]+?)?\s*\{")
_TRAIT_USE = re.compile(r"^\s*use\s+([\w\\][\w\\, ]*?)\s*[;{]", re.MULTILINE)


def class_relations(root, sources):
    """
    {class: set of parent classes, implemented-by-inheritance traits} read
    from the PHP files: `class A extends B` and `use SomeTrait;` inside the
    class body (the index stores neither). Cached per repository root.
    """

    key = str(root)
    with _LOCK:
        if key in _RELATIONS:
            return _RELATIONS[key]
    relations = {}
    for source in sorted({s for s in sources if str(s).endswith(".php")}):
        try:
            text = (Path(root) / source).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in _CLASS_DECL.finditer(text):
            name = match.group(1)
            parents = {p.strip().rsplit("\\", 1)[-1] for p in (match.group(2) or "").split(",") if p.strip()}
            body = text[match.end():]
            traits = set()
            for used in _TRAIT_USE.findall(body[:4000]):
                traits |= {t.strip().rsplit("\\", 1)[-1] for t in used.split(",") if t.strip()}
            relations.setdefault(name, set()).update(parents | traits)
    with _LOCK:
        _RELATIONS[key] = relations
    return relations


def inherits(relations, name, ancestor, depth=6):
    """True when class `name` extends or uses `ancestor`, directly or through its parents."""

    seen, frontier = set(), {name}
    for _ in range(depth):
        frontier = {p for n in frontier for p in relations.get(n, ())} - seen
        if ancestor in frontier:
            return True
        if not frontier:
            return False
        seen |= frontier
    return False


# ---- history ---------------------------------------------------------------------------

def load_history(repo):
    """{path: summary} from data/git_history_<repo>.json (tools/build_git_history.py), {} when absent."""

    with _LOCK:
        if repo not in _HISTORY:
            path = DATA_DIR / f"git_history_{repo}.json"
            try:
                _HISTORY[repo] = json.loads(path.read_text(encoding="utf-8")).get("history", {})
            except (OSError, ValueError):
                _HISTORY[repo] = {}
        return _HISTORY[repo]


def file_history(repo, path):
    return load_history(repo).get(path)


# ---- calls -------------------------------------------------------------------------------

def split_calls(text):
    """[(object, method)] from the "calls" metadata ("$a->b | C::d | f")."""

    calls = []
    for part in str(text or "").split(" | "):
        part = part.strip()
        if not part:
            continue
        if "->" in part:
            obj, method = part.rsplit("->", 1)
        elif "::" in part:
            obj, method = part.rsplit("::", 1)
        else:
            obj, method = "", part
        calls.append((obj.strip(), method.strip()))
    return calls


def parameter_types(text):
    """{"$entity": "Entity"} from the "parameter_types" metadata ("$entity->Entity | $repo->PostRepository")."""

    types = {}
    for part in str(text or "").split(" | "):
        if "->" in part:
            name, kind = part.split("->", 1)
            types[name.strip()] = kind.strip().lstrip("?\\").rsplit("\\", 1)[-1]
    return types


def certainty(caller, obj, target, relations=None):
    own = obj in ("$this", "self", "static", "parent")
    if own and caller.get("class") == target.get("class"):
        return "certain"
    # $this->method() in a class that extends the target class or uses it as a trait
    if own and relations and inherits(relations, caller.get("class"), target.get("class")):
        return "certain"
    if obj and obj.rsplit("\\", 1)[-1] == target.get("class"):
        return "certain"
    base = obj.split("->", 1)[0] if obj else ""
    if base and parameter_types(caller.get("parameter_types")).get(base) == target.get("class"):
        return "likely"
    return "possible"


def find_callers(target, chunks, relations=None):
    """Chunks that call target["method"], best evidence first (one entry per calling chunk)."""

    method = target.get("method")
    if not method:
        return []
    order = {"certain": 0, "likely": 1, "possible": 2}
    found = {}
    for chunk in chunks:
        if (chunk.get("source"), chunk.get("start_line")) == (target.get("source"), target.get("start_line")):
            continue
        for obj, called in split_calls(chunk.get("calls")):
            if called != method:
                continue
            level = certainty(chunk, obj, target, relations)
            key = (chunk.get("source"), chunk.get("start_line"))
            if key not in found or order[level] < order[found[key]["certainty"]]:
                found[key] = {
                    "class": chunk.get("class", ""), "method": chunk.get("method", ""), "file": chunk.get("source"),
                    "start_line": chunk.get("start_line"), "end_line": chunk.get("end_line"),
                    "certainty": level, "call": f"{obj}->{called}" if obj else called,
                }
    return sorted(found.values(), key=lambda c: (order[c["certainty"]], c["file"], c["start_line"] or 0))


# ---- endpoints + tests -------------------------------------------------------------------

def endpoints_reaching(catalog, target, callers):
    """Routes handled by the method itself or by one of its certain / likely callers."""

    def handles(endpoint, file, method):
        handler = endpoint.get("handler") or {}
        return handler.get("file") == file and endpoint.get("action") == method

    direct = [e for e in catalog.get("endpoints", []) if handles(e, target.get("source"), target.get("method"))]
    via = []
    strong = [c for c in callers if c["certainty"] != "possible"]
    for endpoint in catalog.get("endpoints", []):
        for caller in strong:
            if handles(endpoint, caller["file"], caller["method"]) and endpoint not in direct:
                via.append({**endpoint, "via": f"{caller['class']}::{caller['method']}"})
                break
    return [{**e, "via": ""} for e in direct] + via


def test_texts(root, pattern="*.php", dirs=("tests",)):
    """
    {relative path: text} of the repository's test files matching `pattern` (PHP unit tests, Behat
    .feature files), read once. `dirs`: the repository's test folders (config "test_dirs"; tests/ by
    default, src/backend/tests for the Drone and Field Tasking Managers).
    """

    key = (str(root), pattern, tuple(dirs))
    with _LOCK:
        if key not in _TESTS:
            texts = {}
            for folder in dirs:
                tests = Path(root) / folder
                if not tests.is_dir():
                    continue
                for path in sorted(tests.rglob(pattern)):
                    try:
                        texts[str(path.relative_to(root))] = path.read_text(encoding="utf-8", errors="replace")
                    except OSError:
                        continue
            _TESTS[key] = texts
        return _TESTS[key]


def tests_mentioning(root, class_name, method, pattern="*.php", dirs=("tests",)):
    """
    Test files naming the class; "both" when they also name the method. A
    class-less target (a Python module-level function) is looked up by its
    name alone ("method"). `pattern` picks the test files' language.
    """

    if not class_name and not method:
        return []
    class_word = re.compile(r"\b" + re.escape(class_name) + r"\b") if class_name else None
    method_word = re.compile(r"\b" + re.escape(method) + r"\b") if method else None
    found = []
    for path, text in test_texts(root, pattern, dirs).items():
        if class_word and class_word.search(text):
            found.append({"file": path, "mentions": "both" if method_word and method_word.search(text) else "class"})
        elif not class_word and method_word.search(text):
            found.append({"file": path, "mentions": "method"})
    return sorted(found, key=lambda t: (t["mentions"] != "both", t["file"]))


def feature_pattern(path):
    """(version, regex) matching a Behat 'When I request "/posts/12"' line for an endpoint path like /v5/posts/{id}."""

    match = re.match(r"/(v\d+)(/.*)?$", path or "")
    version, rest = (match.group(1), match.group(2) or "/") if match else ("", path or "/")
    parts = [r"[^\"/]+" if re.fullmatch(r"\{[^}]+\}", part) else re.escape(part) for part in rest.strip("/").split("/") if part]
    body = "/" + "/".join(parts) if parts else "/"
    return version, re.compile(r'request "' + body + r'(\?[^"]*)?"')


def features_requesting(root, endpoints):
    """Behat feature files that request one of the endpoints' paths (with the same API version where it can tell)."""

    found = {}
    texts = test_texts(root, "*.feature")
    for endpoint in endpoints:
        version, pattern = feature_pattern(endpoint.get("path"))
        for path, text in texts.items():
            if path in found or not pattern.search(text):
                continue
            versioned = f'api_url is "api/{version}"' in text
            # v5 scenarios set the api_url; files without one exercise the older default API
            if version in ("v4", "v5") and not versioned:
                continue
            found[path] = {"file": path, "mentions": "endpoint", "endpoint": f"{endpoint.get('method')} {endpoint.get('path')}"}
    return sorted(found.values(), key=lambda t: t["file"])


# ---- risk ---------------------------------------------------------------------------------

def assess_risk(callers, endpoints, tests, history):
    """("low" | "medium" | "high", reasons): a rule of thumb, not a guarantee."""

    strong = sum(1 for c in callers if c["certainty"] != "possible")
    points, reasons = 0, []
    if strong:
        points += min(strong, 4)
        reasons.append(f"{strong} certain or likely caller{'s' if strong != 1 else ''}")
    if endpoints:
        points += 2 + min(len(endpoints), 3)
        reasons.append(f"reached from {len(endpoints)} API endpoint{'s' if len(endpoints) != 1 else ''}")
    if not tests:
        points += 2
        reasons.append("no test file mentions the class or requests its endpoints")
    else:
        reasons.append(f"{len(tests)} test file{'s' if len(tests) != 1 else ''} cover it (by class name or by endpoint)")
    if history and history.get("commits", 0) >= 20:
        points += 1
        reasons.append(f"a frequently changed file ({history['commits']} commits)")
    level = "high" if points >= 7 else "medium" if points >= 4 else "low"
    return level, reasons


def analyze(target, chunks, catalog, root, repo, languages=("php",), test_dirs=("tests",)):
    """The impact report for one chunk (its metadata as stored in the index). `languages` / `test_dirs`: the repository's, for its test files."""

    relations = class_relations(root, (c.get("source") for c in chunks)) if root and Path(root).is_dir() else {}
    callers = find_callers(target, chunks, relations)
    endpoints = endpoints_reaching(catalog, target, callers)
    tests = []
    if root and Path(root).is_dir():
        pattern = "*.py" if "python" in (languages or ()) and "php" not in (languages or ()) else "*.php"
        tests = tests_mentioning(root, target.get("class"), target.get("method"), pattern, tuple(test_dirs)) + features_requesting(root, endpoints)
    history = file_history(repo, target.get("source"))
    level, reasons = assess_risk(callers, endpoints, tests, history)
    possible = [c for c in callers if c["certainty"] == "possible"]
    common = str(target.get("method") or "").lower() in COMMON_METHODS
    return {
        "target": {k: target.get(k) for k in ("class", "method", "source", "start_line", "end_line", "type")},
        "risk": level,
        "reasons": reasons,
        "callers": [c for c in callers if c["certainty"] != "possible"][:25],
        "possible_callers": len(possible),
        "possible_sample": possible[:8],
        "common_name": common,
        "endpoints": [{k: e.get(k) for k in ("method", "path", "controller", "action", "via", "handler")} for e in endpoints[:15]],
        "tests": tests[:12],
        "history": history,
    }
