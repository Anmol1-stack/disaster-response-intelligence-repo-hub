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


# ---- FastAPI (Python) route modules -------------------------------------------------------
# The Tasking Manager declares every endpoint as a decorator on a module-level
# function: `router = APIRouter(prefix="/projects")` in backend/api/<area>/<file>.py,
# `@router.post("/{project_id}/tasks/...")` above `async def lock_for_mapping(...)`.
# One registry file (backend/routes.py) builds `v2 = APIRouter(prefix="/api/v2")`
# and calls `v2.include_router(<module alias>.router)` for each module, the module
# aliases coming from `from backend.api.tasks import actions as task_actions`.
# Read statically, like the Laravel files: no Python is imported or run.

PY_HTTP_METHODS = ("get", "post", "put", "patch", "delete", "options", "head")

_PY_ROUTER = re.compile(r"^(\w+)\s*=\s*APIRouter\(", re.MULTILINE)
_PY_PREFIX = re.compile(r"\bprefix\s*=\s*(['\"])([^'\"]*)\1")
_PY_DECORATOR = re.compile(r"^\s*@(\w+)\.(" + "|".join(PY_HTTP_METHODS) + r"|api_route)\(", re.MULTILINE)
_PY_METHODS_KW = re.compile(r"\bmethods\s*=\s*\[([^\]]*)\]")
_PY_DEF = re.compile(r"(?:async\s+)?def\s+(\w+)\s*\(")
# `parent.include_router(alias.router, ...)` (Tasking Manager) or `app.include_router(public_router, ...)`
# (Drone TM imports some router objects directly)
_PY_INCLUDE = re.compile(r"(\w+)\.include_router\(\s*(\w+)(?:\.(\w+))?\s*(?:,([^)]*))?\)")
# `from pkg import a, b as c`, also parenthesised over several lines
_PY_FROM_IMPORT = re.compile(r"^from\s+([\w.]+)\s+import\s+(\([^)]*\)|[^\n]+)", re.MULTILINE)
_PY_PREFIX_NAME = re.compile(r"\bprefix\s*=\s*([A-Za-z_]\w*)")
_PY_DEPENDS = re.compile(r"Depends\(\s*(\w+)\s*\)")
_PY_STRING = re.compile(r"\"\"\"|'''")

# the auth dependencies the Tasking Manager puts in a handler's signature; shown as the route's middleware
PY_AUTH_DEPENDENCIES = ("login_required", "login_required_optional", "admin_only", "pm_only")


def blank_python_comments(text):
    """# comments replaced by spaces (newlines kept), strings and docstrings left intact."""

    out = list(text)
    i, n = 0, len(text)
    while i < n:
        c = text[i]
        triple = text[i:i + 3] if c in "'\"" else ""
        if triple in ('"""', "'''"):
            j = text.find(triple, i + 3)
            i = n if j < 0 else j + 3
        elif c in "'\"":
            j = i + 1
            while j < n and text[j] != c and text[j] != "\n":
                j += 2 if text[j] == "\\" else 1
            i = j + 1
        elif c == "#":
            j = text.find("\n", i)
            j = n if j < 0 else j
            for k in range(i, j):
                out[k] = " "
            i = j
        else:
            i += 1
    return "".join(out)


def module_name(relative):
    """"backend/api/tasks/resources.py" -> "backend.api.tasks.resources" (the chunks' Python namespace)."""

    path = str(relative)
    path = path[:-3] if path.endswith(".py") else path
    return path.replace("/", ".")


def controller_name(relative, python_root=""):
    """
    What the catalog shows as a Python route's "controller": the module,
    written as its own imports write it (relative to the package root) and
    without the framework's routing package ("tasks.actions",
    "projects.project_routes").
    """

    root = str(python_root or "").strip("/")
    path = str(relative)
    if root and path.startswith(root + "/"):
        path = path[len(root) + 1:]
    return module_name(path).removeprefix("backend.api.").removeprefix("app.")


def python_imports(text):
    """{local name: (module, imported name)} of every `from module import a, b as c` (parenthesised too)."""

    found = {}
    for module, names in _PY_FROM_IMPORT.findall(text):
        for item in names.strip().strip("()").replace("\n", " ").split(","):
            parts = item.split()
            if not parts or parts[0] in ("*", "\\"):
                continue
            alias = parts[2] if len(parts) == 3 and parts[1] == "as" else parts[0]
            found[alias] = (module, parts[0])
    return found


def import_target(root, python_root, module, name):
    """
    (repo-relative file, attribute) that `from module import name` refers to:
    the module file <module>/<name>.py (attribute None), or <module>.py when
    `name` is something defined inside that module (a router, a handler, a list).
    """

    prefix = (str(python_root).strip("/") + "/") if python_root else ""
    base = prefix + module.replace(".", "/")
    as_module = f"{base}/{name}.py"
    if (Path(root) / as_module).is_file():
        return as_module, None
    if (Path(root) / f"{base}.py").is_file():
        return f"{base}.py", name
    return as_module, None      # not on disk (a partial checkout): the module reading, as before


def python_routers(text):
    """{variable: prefix} of every `name = APIRouter(...)` in a module."""

    routers = {}
    for match in _PY_ROUTER.finditer(text):
        close = matching(text, match.end() - 1)
        inside = text[match.end():close] if close > 0 else ""
        prefix = _PY_PREFIX.search(inside)
        routers[match.group(1)] = prefix.group(2) if prefix else ""
    return routers


def python_routes_in(root, relative, prefix_of_router, python_root=""):
    """
    Routes declared in one Python module: method, path (parent prefix +
    router prefix + decorator path), the handling function and the auth
    dependencies in its signature. prefix_of_router(variable) gives the
    prefix the registry put in front of that router (None = not registered).
    """

    path = Path(root) / relative
    if not path.is_file():
        return []
    raw = path.read_text(encoding="utf-8", errors="replace")
    text = blank_python_comments(raw)
    routers = python_routers(text)
    routes = []
    for match in _PY_DECORATOR.finditer(text):
        variable, verb = match.group(1), match.group(2)
        if variable not in routers:
            continue
        close = matching(text, match.end() - 1)
        if close < 0:
            continue
        args = split_top_level(text[match.end():close])
        first = _STRING.fullmatch(args[0].strip()) if args else None
        if not first:
            continue
        uri = first.group(1) if first.group(1) is not None else first.group(2)
        if verb == "api_route":
            kw = _PY_METHODS_KW.search(text[match.end():close])
            verbs = [v.strip(" '\"").lower() for v in kw.group(1).split(",") if v.strip()] if kw else []
        else:
            verbs = [verb]
        definition = _PY_DEF.search(text, close + 1)
        if not definition:
            continue
        signature_end = matching(text, definition.end() - 1)
        signature = text[definition.end():signature_end] if signature_end > 0 else ""
        auth = [d for d in _PY_DEPENDS.findall(signature) if d in PY_AUTH_DEPENDENCIES]
        outer = prefix_of_router(variable)
        full = join_path(join_path(outer or "", routers[variable]), uri)
        if uri.endswith("/") and full != "/":
            full += "/"   # FastAPI treats the trailing slash as part of the address: keep it as declared
        for v in verbs:
            routes.append({
                "method": v.upper(),
                "path": full,
                "controller": controller_name(relative, python_root),
                "namespace": module_name(relative),
                "action": definition.group(1),
                "middleware": auth,
                "route_file": str(relative),
                "route_line": line_of(text, match.start() + match.group(0).index("@")),
                "registered": outer is not None,
            })
    return routes


def include_prefix(arguments, prefix_vars=None):
    """The prefix= of an include_router call: a string, or a variable the repository's config names ("api_prefix")."""

    literal = _PY_PREFIX.search(arguments or "")
    if literal:
        return literal.group(2)
    named = _PY_PREFIX_NAME.search(arguments or "")
    return str((prefix_vars or {}).get(named.group(1), "")) if named else ""


def python_registry(root, relative, python_root="", prefix_vars=None):
    """
    {module file: prefix} from a FastAPI registry file: the prefix of the
    router each `parent.include_router(alias.router)` call adds (the parent's
    own APIRouter prefix plus an include_router prefix= argument), with
    `from pkg import module as alias` imports resolving the aliases. Imports
    are resolved against `python_root` (the folder the code's own imports
    start from); a router imported directly (`include_router(public_router)`)
    registers the module that defines it.
    """

    path = Path(root) / relative
    if not path.is_file():
        return {}
    text = blank_python_comments(path.read_text(encoding="utf-8", errors="replace"))
    routers = python_routers(text)
    imports = python_imports(text)
    registry = {}
    for parent, alias, _attribute, extra in _PY_INCLUDE.findall(text):
        if alias not in imports:
            continue
        module_file, _name = import_target(root, python_root, *imports[alias])
        registry[module_file] = join_path(routers.get(parent, ""), include_prefix(extra, prefix_vars))
    return registry


def python_files(root, include_dirs):
    """Repo-relative paths of every .py file under the indexed folders (the indexable ones: no migrations, no caches)."""

    found = []
    for folder in sorted(include_dirs or ()):
        base = Path(root) / folder
        if not base.is_dir():
            continue
        for path in sorted(base.rglob("*.py")):
            relative = path.relative_to(root).as_posix()
            if "/migrations/" in "/" + relative or "/tests/" in "/" + relative or "__pycache__" in relative:
                continue
            found.append(relative)
    return found


def parse_fastapi_routes(root, route_files, include_dirs, python_root="", prefix_vars=None):
    """
    Every FastAPI route of a checkout: the registry files say which module
    routers are mounted where; modules with a decorated router that no
    registry mounts are still listed (registered: false) under their own
    prefix, so nothing declared is hidden.
    """

    registry = {}
    for relative in route_files:
        registry.update(python_registry(root, relative, python_root, prefix_vars))
    routes = []
    for relative in python_files(root, include_dirs):
        mounted = registry.get(relative)
        found = python_routes_in(root, relative, lambda _variable, mounted=mounted: mounted, python_root)
        routes += found
    return routes


# ---- Litestar (Python) route modules ------------------------------------------------------
# The Field Tasking Manager declares handlers as decorated module-level functions,
# `@get(path="/projects/{project_id:int}")` above `async def project_details(...)`,
# and collects them in `Router(path="/api/v1/central", route_handlers=[...])` objects,
# sometimes through module-level lists (`ROUTE_HANDLERS = [...]`, spread with
# `*BASEMAP_HANDLERS` after `import ROUTE_HANDLERS as BASEMAP_HANDLERS`). main.py
# hands the routers to `Litestar(route_handlers=[...])`. A handler is served at
# its routers' paths + its own path. Read statically, like the other readers.

LITESTAR_VERBS = ("get", "post", "put", "patch", "delete", "head")
_LS_DECORATOR = re.compile(r"^@(?:litestar\.)?(get|post|put|patch|delete|head|route)\(", re.MULTILINE)
_LS_ROUTER = re.compile(r"\bRouter\(")
_LS_LIST = re.compile(r"^([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*\[", re.MULTILINE)
_LS_ASSIGNED = re.compile(r"([A-Za-z_]\w*)\s*(?::[^=\n]+)?=\s*$")
_LS_KEYWORD = re.compile(r"^\s*(\w+)\s*=\s*(.*)$", re.DOTALL)
_LS_PROVIDE = re.compile(r"Provide\(\s*([\w.]+)")
_LS_GUARDS = re.compile(r"\bguards\s*=\s*\[([^\]]*)\]")
_LS_TYPED_PARAMETER = re.compile(r"\{(\w+):[^}]+\}")

# the auth dependencies / guards the Field TM puts on a handler; shown as the route's middleware
LS_AUTH_DEPENDENCIES = PY_AUTH_DEPENDENCIES + ("project_manager", "mapper", "get_optional_auth_user", "super_admin")


def litestar_path(path):
    """"/projects/{project_id:int}" -> "/projects/{project_id}": the parameter, as the other repositories show it."""

    return _LS_TYPED_PARAMETER.sub(r"{\1}", path)


def call_arguments(text, start):
    """(positional arguments, {keyword: expression}) of the call whose "(" is at text[start - 1]."""

    close = matching(text, start - 1)
    if close < 0:
        return [], {}, start
    positional, keywords = [], {}
    for argument in split_top_level(text[start:close]):
        keyword = _LS_KEYWORD.match(argument)
        if keyword and not argument.lstrip().startswith(("'", '"')):
            keywords[keyword.group(1)] = keyword.group(2).strip()
        else:
            positional.append(argument)
    return positional, keywords, close


def strings_in(expression):
    return [m.group(1) if m.group(1) is not None else m.group(2) for m in _STRING.finditer(expression or "")]


def list_items(expression):
    """The items of a `[a, *B, c]` expression (empty for anything that is not a list literal)."""

    expression = (expression or "").strip()
    if not (expression.startswith("[") and expression.endswith("]")):
        return []
    return [item for item in split_top_level(expression[1:-1]) if item]


def litestar_module(root, relative):
    """Handlers, routers, handler lists and imports of one module (an empty record when unreadable)."""

    record = {"handlers": {}, "routers": [], "lists": {}, "imports": {}}
    path = Path(root) / relative
    if not path.is_file():
        return record
    text = blank_python_comments(path.read_text(encoding="utf-8", errors="replace"))
    record["imports"] = python_imports(text)
    for match in _LS_DECORATOR.finditer(text):
        positional, keywords, close = call_arguments(text, match.end())
        definition = _PY_DEF.search(text, close + 1)
        if not definition:
            continue
        paths = strings_in(keywords.get("path") or (positional[0] if positional else "")) or ["/"]
        if match.group(1) == "route":
            verbs = [v.lower() for v in re.findall(r"\b(GET|POST|PUT|PATCH|DELETE|HEAD)\b",
                                                   keywords.get("http_method") or (positional[1] if len(positional) > 1 else ""))]
        else:
            verbs = [match.group(1)]
        decorator = text[match.end():close]
        auth = [name.rsplit(".", 1)[-1] for name in _LS_PROVIDE.findall(decorator)]
        for guards in _LS_GUARDS.findall(decorator):
            auth += [g.strip().rsplit(".", 1)[-1] for g in guards.split(",") if g.strip()]
        record["handlers"][definition.group(1)] = {
            "verbs": verbs, "paths": paths, "line": line_of(text, match.start()),
            "auth": [a for a in dict.fromkeys(auth) if a in LS_AUTH_DEPENDENCIES],
        }
    for match in _LS_ROUTER.finditer(text):
        line_start = text.rfind("\n", 0, match.start()) + 1
        before = text[line_start:match.start()]
        if before.lstrip().startswith(("class ", "def ", "from ", "import ")):
            continue
        positional, keywords, _close = call_arguments(text, match.end())
        assigned = _LS_ASSIGNED.search(before.removesuffix("litestar."))
        handlers = keywords.get("route_handlers") or (positional[1] if len(positional) > 1 else "")
        record["routers"].append({
            "variable": assigned.group(1) if assigned else None,
            "path": (strings_in(keywords.get("path") or (positional[0] if positional else "")) or ["/"])[0],
            # a list written out, or the name of one (route_handlers=ROUTE_HANDLERS)
            "items": ["*" + handlers] if re.fullmatch(r"[A-Za-z_][\w.]*", handlers.strip()) else list_items(handlers),
            "line": line_of(text, match.start()),
        })
    for match in _LS_LIST.finditer(text):
        close = matching(text, match.end() - 1, "[", "]")
        if close > 0:
            record["lists"][match.group(1)] = list_items(text[match.end() - 1:close + 1])
    return record


def parse_litestar_routes(root, include_dirs, python_root=""):
    """
    Every Litestar route of a checkout: routers are followed through their
    route_handlers (handler functions, lists of them, nested routers, across
    imports); a router no other router contains is mounted at the app's root.
    Handlers no router reaches are still listed (registered: false) under
    their own path, so nothing declared is hidden.
    """

    modules = {relative: litestar_module(root, relative) for relative in python_files(root, include_dirs)}
    routers = [(relative, index) for relative, record in modules.items() for index in range(len(record["routers"]))]

    def resolve(relative, item, seen):
        """[("handler", (file, name)) | ("router", (file, index))] that one route_handlers item stands for."""

        item = item.strip()
        spread = item.startswith("*")
        name = item.lstrip("*").strip()
        if not re.fullmatch(r"[A-Za-z_][\w.]*", name) or (relative, name) in seen or relative not in modules:
            return []
        seen = seen | {(relative, name)}
        record = modules[relative]
        if "." in name:                                    # module.attribute after `from pkg import module`
            alias, attribute = name.split(".", 1)
            if alias in record["imports"]:
                target, _ = import_target(root, python_root, *record["imports"][alias])
                return resolve(target, attribute, seen)
            return []
        if name in record["handlers"] and not spread:
            return [("handler", (relative, name))]
        if name in record["lists"]:
            found = []
            for entry in record["lists"][name]:
                found += resolve(relative, entry, seen)
            return found
        for index, router in enumerate(record["routers"]):
            if router["variable"] == name:
                return [("router", (relative, index))]
        if name in record["imports"]:
            target, attribute = import_target(root, python_root, *record["imports"][name])
            return resolve(target, attribute or name, seen)
        return []

    children = {}
    for relative, index in routers:
        found = []
        for item in modules[relative]["routers"][index]["items"]:
            found += resolve(relative, item, frozenset())
        children[(relative, index)] = found
    nested = {target for found in children.values() for kind, target in found if kind == "router"}

    routes, reached = [], set()

    def add(relative, name, prefix, registered):
        handler = modules[relative]["handlers"][name]
        for verb in handler["verbs"]:
            for path in handler["paths"]:
                full = join_path(prefix, litestar_path(path))
                routes.append({
                    "method": verb.upper(), "path": full, "controller": controller_name(relative, python_root),
                    "namespace": module_name(relative), "action": name, "middleware": handler["auth"],
                    "route_file": relative, "route_line": handler["line"], "registered": registered,
                })

    def mount(router, prefix, depth=0):
        relative, index = router
        prefix = join_path(prefix, modules[relative]["routers"][index]["path"])
        for kind, target in children[router]:
            if kind == "handler":
                reached.add(target)
                add(*target, prefix, True)
            elif depth < 8:
                mount(target, prefix, depth + 1)

    for router in routers:
        if router not in nested:
            mount(router, "")
    for relative, record in modules.items():
        for name in record["handlers"]:
            if (relative, name) not in reached:
                add(relative, name, "", False)
    return routes


def resolve_python_handlers(routes, chunks):
    """
    Attach the handling function's {"file", "start_line", "end_line"} from
    the index: a module-level function chunk whose namespace is the route
    module and whose name is the route's action (the route file + name is
    the fallback, for a module the index stores under another namespace).
    """

    by_namespace, by_file = {}, {}
    for chunk in chunks:
        if chunk.get("type") not in ("function", "method") or not chunk.get("method"):
            continue
        by_namespace.setdefault((str(chunk.get("namespace") or ""), chunk["method"]), chunk)
        by_file.setdefault((str(chunk.get("source") or ""), chunk["method"]), chunk)
    for route in routes:
        chunk = by_namespace.get((route["namespace"], route["action"])) or by_file.get((route["route_file"], route["action"]))
        route["handler"] = ({"file": chunk["source"], "start_line": chunk.get("start_line"), "end_line": chunk.get("end_line")}
                            if chunk else None)
        route["version"] = (re.match(r"/api/(v\d+)\b", route["path"]) or re.match(r"/(v\d+)\b", route["path"]) or [None, ""])[1]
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


def unique_routes(routes):
    unique, seen = [], set()
    for route in routes:
        key = (route["method"], route["path"], route["controller"], route["action"])
        if key not in seen:
            seen.add(key)
            unique.append(route)
    unique.sort(key=lambda r: (r["path"], r["method"]))
    return unique


def build_catalog(root, chunks, info=None):
    """
    The endpoints of one checkout. `info` is the repository's config.REPOS
    entry: its "framework" picks the reader ("laravel", the default, reads
    ROUTE_FILES or the entry's own "route_files"; "fastapi" reads the
    registry in "route_files" and every module under "include_dirs").
    """

    info = info or {}
    framework = str(info.get("framework") or "laravel")
    route_files = tuple(info.get("route_files") or ())
    python_root = info.get("python_root") or ""
    if framework == "fastapi":
        routes = parse_fastapi_routes(root, route_files, info.get("include_dirs") or (), python_root, info.get("route_prefixes"))
        return resolve_python_handlers(unique_routes(routes), chunks)
    if framework == "litestar":
        routes = parse_litestar_routes(root, info.get("include_dirs") or (), python_root)
        return resolve_python_handlers(unique_routes(routes), chunks)
    routes = []
    for relative in route_files or ROUTE_FILES:
        routes += parse_routes(root, relative)
    return resolve_handlers(unique_routes(routes), chunks, root)


_CACHE = {}
_LOCK = threading.Lock()


def get_catalog(chunks_loader, repo=None):
    """The catalog of `repo` (default config.DEFAULT_REPO), built once per process."""

    repo = repo or config.DEFAULT_REPO
    with _LOCK:
        if repo not in _CACHE:
            info = config.REPOS[repo]
            root = info["path"]
            endpoints = build_catalog(root, chunks_loader(repo), info) if Path(root).is_dir() else []
            _CACHE[repo] = {
                "repo": repo,
                "framework": str(info.get("framework") or "laravel"),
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
