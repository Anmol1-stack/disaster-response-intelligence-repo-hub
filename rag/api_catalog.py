"""
API catalog: every HTTP endpoint of the indexed Ushahidi code base, mapped
endpoint -> controller -> method -> the code that handles it.

Built by reading the Laravel/Lumen route files statically (no PHP runs and
no LLM is asked): `$router->group([...], function () { ... })` nests a
prefix, a controller namespace and middleware; `$router->get('/x',
'Controller@method')` (or ['uses' => ...]) declares a route; `require
__DIR__ . '/file.php'` pulls in more route files. Simple string variables
($apiBase = '/v' . $apiVersion) are resolved. Every handler is then located
in the vector index's chunk metadata (class + method -> file and lines), so
the catalog links straight to the code the hub already knows.

Comments are blanked (same length, newlines kept) before parsing, so a
commented-out route is not listed and every reported line number is the
line in the original file.
"""

import re
import threading
from pathlib import Path

import config

ROUTE_FILES = (
    "routes/api.php",
    "routes/web.php",
    "src/Ushahidi/Modules/V3/routes/api.php",
    "src/Ushahidi/Modules/V5/routes/api.php",
)

HTTP_METHODS = ("get", "post", "put", "patch", "delete", "options", "any")

_CALL = re.compile(r"(\$router|Route::[A-Za-z_]+\([^()]*\)|Route)\s*->\s*(" + "|".join(HTTP_METHODS) + r"|group)\s*\(|"
                   r"\bRoute::(" + "|".join(HTTP_METHODS) + r")\s*\(|\brequire(?:_once)?\b")
_ASSIGN = re.compile(r"\$(\w+)\s*=\s*([^;]+);")
_STRING = re.compile(r"'((?:[^'\\]|\\.)*)'|\"((?:[^\"\\]|\\.)*)\"")


# ---- text helpers ----------------------------------------------------------------

def blank_comments(text):
    """Replace // # and /* */ comments with spaces (newlines kept), leaving strings intact."""

    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            i = j + 1
        elif text.startswith("//", i) or c == "#":
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        elif text.startswith("/*", i):
            j = text.find("*/", i + 2)
            j = n if j < 0 else j + 2
            for k in range(i, j):
                if out[k] != "\n":
                    out[k] = " "
            i = j
        else:
            i += 1
    return "".join(out)


def matching(text, start, open_char="(", close_char=")"):
    """Index of the bracket closing the one at `start`, skipping strings; -1 when unbalanced."""

    depth, i, n = 0, start, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            i = j + 1
            continue
        if c == open_char:
            depth += 1
        elif c == close_char:
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def split_top_level(text):
    """Split an argument list on commas that are not inside brackets or strings."""

    parts, depth, current, i, n = [], 0, [], 0, len(text)
    while i < n:
        c = text[i]
        if c in "'\"":
            j = i + 1
            while j < n and text[j] != c:
                j += 2 if text[j] == "\\" else 1
            current.append(text[i:j + 1])
            i = j + 1
            continue
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        if c == "," and depth == 0:
            parts.append("".join(current).strip())
            current = []
        else:
            current.append(c)
        i += 1
    if "".join(current).strip():
        parts.append("".join(current).strip())
    return parts


def evaluate(expression, variables):
    """Value of a PHP string expression made of literals, known $variables and '.' concatenation, else None."""

    pieces = []
    for part in re.split(r"\s*\.\s*(?=(?:[^'\"]*['\"][^'\"]*['\"])*[^'\"]*$)", expression.strip()):
        part = part.strip()
        literal = _STRING.fullmatch(part)
        if literal:
            pieces.append(literal.group(1) if literal.group(1) is not None else literal.group(2))
        elif re.fullmatch(r"\$\w+", part) and part[1:] in variables:
            pieces.append(variables[part[1:]])
        elif part == "__DIR__":
            pieces.append(variables.get("__DIR__", ""))
        else:
            return None
    return "".join(pieces)


def parse_array(text, variables):
    """Key => value pairs of a PHP array literal; values are strings, lists of strings or None."""

    body = text.strip()
    if body.startswith("[") and body.endswith("]"):
        body = body[1:-1]
    elif body.lower().startswith("array(") and body.endswith(")"):
        body = body[6:-1]
    else:
        return {}
    result = {}
    for item in split_top_level(body):
        if "=>" not in item:
            continue
        key, value = item.split("=>", 1)
        key = evaluate(key, variables)
        value = value.strip()
        if value.startswith("[") or value.lower().startswith("array("):
            inner = value[1:-1] if value.startswith("[") else value[6:-1]
            result[key] = [v for v in (evaluate(x, variables) for x in split_top_level(inner)) if v is not None]
        else:
            result[key] = evaluate(value, variables)
    return result


def join_path(prefix, path):
    joined = "/".join(p.strip("/") for p in (prefix, path) if p and p.strip("/"))
    return "/" + joined if joined else "/"


def line_of(text, offset):
    return text.count("\n", 0, offset) + 1


# ---- parsing -----------------------------------------------------------------------

def parse_routes(root, relative, context=None, seen=None):
    """Routes declared in one route file (and the files it requires)."""

    root = Path(root)
    path = root / relative
    seen = set() if seen is None else seen
    if path in seen or not path.is_file():
        return []
    seen.add(path)
    raw = path.read_text(encoding="utf-8", errors="replace")
    text = blank_comments(raw)
    variables = {"__DIR__": str(path.parent.relative_to(root))}
    for name, expression in _ASSIGN.findall(text):
        value = evaluate(expression, variables)
        if value is not None:
            variables[name] = value
    context = context or {"prefix": "", "namespace": "", "middleware": []}
    return _parse_block(root, relative, text, 0, len(text), context, variables, seen)


def _parse_block(root, relative, text, start, end, context, variables, seen):
    routes = []
    position = start
    while True:
        match = _CALL.search(text, position, end)
        if not match:
            break
        if match.group(0).startswith("require"):
            stop = text.find(";", match.end(), end)
            stop = end if stop < 0 else stop
            target = evaluate(text[match.end():stop].strip().strip("()"), variables)
            if target:
                included = str(Path(target)).lstrip("/")
                routes += parse_routes(root, included, dict(context), seen)
            position = stop + 1
            continue
        verb = (match.group(2) or match.group(3) or "").lower()
        open_paren = match.end() - 1
        close = matching(text, open_paren)
        if close < 0:
            break
        args = split_top_level(text[open_paren + 1:close])
        if verb == "group":
            attributes = parse_array(args[0], variables) if args else {}
            inner = dict(context)
            inner["prefix"] = join_path(context["prefix"], attributes.get("prefix") or "") if attributes.get("prefix") else context["prefix"]
            namespace = attributes.get("namespace")
            inner["namespace"] = "\\".join(p for p in (context["namespace"], namespace) if p) if namespace else context["namespace"]
            middleware = attributes.get("middleware")
            inner["middleware"] = context["middleware"] + ([middleware] if isinstance(middleware, str) else list(middleware or []))
            body_start = text.find("{", text.find("function", open_paren, close) if "function" in text[open_paren:close] else open_paren, close)
            body_end = matching(text, body_start, "{", "}") if body_start >= 0 else -1
            if body_start >= 0 and body_end > 0:
                routes += _parse_block(root, relative, text, body_start + 1, body_end, inner, variables, seen)
        elif len(args) >= 2:
            uri = evaluate(args[0], variables)
            action = args[1].strip()
            controller, method, extra_middleware = "", "", []
            if _STRING.fullmatch(action):
                handler = evaluate(action, variables) or ""
            elif action.startswith("[") or action.lower().startswith("array("):
                attributes = parse_array(action, variables)
                handler = attributes.get("uses") or ""
                extra = attributes.get("middleware")
                extra_middleware = [extra] if isinstance(extra, str) else list(extra or [])
            else:
                handler = "closure" if "function" in action else ""
            if "@" in handler:
                controller, method = handler.split("@", 1)
            elif handler:
                controller = handler
            prefix_mw = []
            prefix_call = match.group(1) or ""
            mw_match = re.search(r"middleware\(\s*(['\"])(.+?)\1", prefix_call)
            if mw_match:
                prefix_mw = [mw_match.group(2)]
            if uri is not None:
                short = controller.rsplit("\\", 1)[-1]
                namespace = "\\".join(p for p in (context["namespace"], controller.rsplit("\\", 1)[0] if "\\" in controller else "") if p)
                routes.append({
                    "method": "ANY" if verb == "any" else verb.upper(),
                    "path": join_path(context["prefix"], uri),
                    "controller": short,
                    "namespace": namespace,
                    "action": method,
                    "middleware": context["middleware"] + prefix_mw + extra_middleware,
                    "route_file": relative,
                    "route_line": line_of(text, match.start()),
                })
        position = close + 1
    return routes


# ---- handler resolution --------------------------------------------------------------

def module_of(path):
    """"V3" / "V5" for files under Modules/V3|V5, else ""."""

    found = re.search(r"/Modules/(V\d+)/", "/" + str(path))
    return found.group(1) if found else ""


_EXTENDS = re.compile(r"\bclass\s+(\w+)\s+extends\s+\\?([\w\\]+)")


def class_parents(root, chunks):
    """{class name: parent class name} read from the class files (the index has no `extends`)."""

    parents, files = {}, {c.get("source") for c in chunks if c.get("source", "").endswith(".php")}
    for source in files:
        try:
            text = (Path(root) / source).read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for name, parent in _EXTENDS.findall(text):
            parents.setdefault(name, parent.rsplit("\\", 1)[-1])
    return parents


def resolve_handlers(routes, chunks, root=None):
    """
    Attach {"file", "start_line", "end_line"} of the handling method to every
    route, from the index's chunk metadata. Several classes may share a name
    (V3 and V5 controllers): the one in the route file's module and whose
    namespace ends with the route's namespace wins. A method the controller
    inherits (V3's RESTController::index ...) is looked up in its parent
    classes, and the handler says "inherited_from"; a method found nowhere
    links to the controller's own file ("class_only").
    """

    by_method, by_class = {}, {}
    for chunk in chunks:
        if chunk.get("class") and chunk.get("method"):
            by_method.setdefault((chunk["class"], chunk["method"]), []).append(chunk)
        if chunk.get("class"):
            by_class.setdefault(chunk["class"], []).append(chunk)
    parents = class_parents(root, chunks) if root else {}

    def rank_for(route):
        def rank(chunk):
            return (
                module_of(chunk.get("source")) == module_of(route["route_file"]),
                str(chunk.get("namespace") or "").endswith(route["namespace"]) if route["namespace"] else False,
                -int(chunk.get("start_line") or 0),
            )
        return rank

    for route in routes:
        rank = rank_for(route)
        owner, inherited, best = route["controller"], None, None
        for _ in range(5):
            candidates = by_method.get((owner, route["action"])) or []
            if candidates:
                best = max(candidates, key=rank)
                break
            owner = parents.get(owner)
            if not owner:
                break
            inherited = owner
        if best:
            route["handler"] = {"file": best["source"], "start_line": best["start_line"], "end_line": best["end_line"]}
            if inherited:
                route["handler"]["inherited_from"] = inherited
        else:
            own = by_class.get(route["controller"]) or []
            first = max(own, key=rank) if own else None
            route["handler"] = ({"file": first["source"], "start_line": 1, "end_line": first["end_line"], "class_only": True}
                                if first else None)
        route["version"] = (re.match(r"/(v\d+)\b", route["path"]) or [None, ""])[1] or module_of(route["route_file"]).lower()
    return routes


def build_catalog(root, chunks):
    routes = []
    for relative in ROUTE_FILES:
        routes += parse_routes(root, relative)
    unique, seen = [], set()
    for route in routes:
        key = (route["method"], route["path"], route["controller"], route["action"])
        if key not in seen:
            seen.add(key)
            unique.append(route)
    unique.sort(key=lambda r: (r["path"], r["method"]))
    return resolve_handlers(unique, chunks, root)


_CACHE = {}
_LOCK = threading.Lock()


def get_catalog(chunks_loader, repo=None):
    """The catalog of `repo` (default config.DEFAULT_REPO), built once per process."""

    repo = repo or config.DEFAULT_REPO
    with _LOCK:
        if repo not in _CACHE:
            root = config.REPOS[repo]["path"]
            endpoints = build_catalog(root, chunks_loader(repo)) if Path(root).is_dir() else []
            _CACHE[repo] = {
                "repo": repo,
                "count": len(endpoints),
                "resolved": sum(1 for e in endpoints if e.get("handler")),
                "route_files": sorted({e["route_file"] for e in endpoints}),
                "endpoints": endpoints,
            }
        return _CACHE[repo]


_WORD = re.compile(r"[a-z]{3,}")
_STOP = {"the", "where", "which", "what", "how", "does", "are", "for", "with", "and", "api", "route", "routes", "endpoint",
         "endpoints", "defined", "define", "handled", "handle", "request", "requests", "url", "urls", "http", "rest"}


def match_endpoints(catalog, question, limit=8):
    """Endpoints whose path / controller / action share words with the question (for API questions)."""

    words = {w.rstrip("s") for w in _WORD.findall(question.lower())} - _STOP
    if not words:
        return []
    scored = []
    for endpoint in catalog["endpoints"]:
        haystack = f"{endpoint['path']} {endpoint['controller']} {endpoint['action']}".lower()
        tokens = {w.rstrip("s") for w in _WORD.findall(re.sub(r"([a-z])([A-Z])", r"\1 \2", haystack))}
        score = len(words & tokens) + sum(0.5 for w in words if w in haystack)
        if score:
            scored.append((score, endpoint))
    scored.sort(key=lambda item: (-item[0], item[1]["path"]))
    return [endpoint for _, endpoint in scored[:limit]]
