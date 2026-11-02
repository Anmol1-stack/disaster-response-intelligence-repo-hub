"""
Example requests for the API catalog (added 2026-10-28): what to send to
an endpoint and what comes back, without running Ushahidi. No LLM.

- Rules: the Laravel form request a V5 handler takes (PostRequest for
  PostController::store) is read statically: its rules for the endpoint's
  HTTP verb (an isMethod('post') branch of rules(), or the storeRules() /
  updateRules() it returns), one row per field. Rule::in([...]) values are
  resolved, class constants included (PostStatus::all() -> archived, draft,
  published); closures and rule objects are listed as custom checks.
- A real example: Ushahidi's own Behat tests send bodies to most endpoints
  ('Given that I want to make a new "Post"', 'that the request "data" is:'
  followed by a JSON block, 'When I request "/posts"'). The first scenario that expects
  success is the example, and every status code the tests expect for the
  endpoint is listed with the scenario that expects it.
- When no test sends a body, one is generated from the rules (required
  fields only, values chosen by field name and rule), and labelled so.
- cURL: verb, URL (/api + path), a bearer token when the route requires a
  login, the JSON body.

The response JSON is not predicted: V5 resources build it at run time from
the model's database row and its loaded relations. The resource class the
handler returns is linked instead, with the properties the tests check.
"""

import json
import re
import threading
from pathlib import Path

from api_catalog import _STRING, blank_comments, evaluate, matching, split_top_level

PSR4 = (("Ushahidi\\", "src/Ushahidi/"), ("App\\", "app/"))

BASE_URL = "https://your-deployment.example"

# Behat phrase -> HTTP verb, as in tests/Integration/Bootstrap/RestContext.php ("bulk operate on" posts to /bulk: left out)
VERBS = {
    "make a new": "POST", "submit a new": "POST", "import a": "POST",
    "get all": "GET", "find a": "GET", "find an": "GET", "update a": "PUT", "update an": "PUT",
    "delete a": "DELETE", "delete an": "DELETE", "patch a": "PATCH", "patch an": "PATCH",
}

TOKENS = {"testadminuser": "admin", "testbasicuser": "logged-in user", "testbasicuser2": "logged-in user",
          "testmanager": "manager", "testanon": "anonymous"}

_FEATURES = {}
_LOCK = threading.Lock()


# ---- reading PHP ---------------------------------------------------------------------------

def read(root, relative):
    try:
        return (Path(root) / relative).read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None


def uses(text):
    """{short name: fully qualified name} from the file's `use A\\B\\C;` and `use A\\B\\C as D;` lines."""

    found = {}
    for full, alias in re.findall(r"^\s*use\s+\\?([\w\\]+)(?:\s+as\s+(\w+))?\s*;", text or "", re.MULTILINE):
        found[alias or full.rsplit("\\", 1)[-1]] = full
    return found


def namespace(text):
    match = re.search(r"^\s*namespace\s+([\w\\]+)\s*;", text or "", re.MULTILINE)
    return match.group(1) if match else ""


def class_path(qualified):
    """Repository path of a class by the composer PSR-4 map, or None outside it."""

    qualified = qualified.lstrip("\\")
    for prefix, folder in PSR4:
        if qualified.startswith(prefix):
            return folder + qualified[len(prefix):].replace("\\", "/") + ".php"
    return None


def qualify(text, short):
    """Fully qualified name of `short` as written in `text` (imported, absolute or in the file's namespace)."""

    if short.startswith("\\"):
        return short[1:]
    head, _, rest = short.partition("\\")
    imported = uses(text).get(head)
    if imported:
        return imported + ("\\" + rest if rest else "")
    return f"{namespace(text)}\\{short}".lstrip("\\")


def method_span(text, name):
    """(parameters, body, line) of `function name(...) {...}` in `text`, or None."""

    match = re.search(rf"\bfunction\s+{re.escape(name)}\s*\(", text or "")
    if not match:
        return None
    close = matching(text, match.end() - 1)
    brace = text.find("{", close)
    end = matching(text, brace, "{", "}") if close > 0 and brace > 0 else -1
    if end < 0:
        return None
    return text[match.end():close], text[brace + 1:end], text.count("\n", 0, match.start()) + 1


def array_after(text, start=0):
    """The array literal of the first `return [` at or after `start`, or None."""

    match = re.compile(r"\breturn\s*\[").search(text, start)
    if not match:
        return None
    end = matching(text, match.end() - 1, "[", "]")
    return text[match.end() - 1:end + 1] if end > 0 else None


# ---- the form request and its rules ---------------------------------------------------------

def request_class(root, handler, action):
    """{name, qualified, file, line} of the form request the handler method takes (not Illuminate's Request), or None."""

    text = read(root, (handler or {}).get("file", ""))
    span = method_span(blank_comments(text or ""), action or "")
    if not span:
        return None
    for short in re.findall(r"([\\\w]*Request)\s+\$\w+", span[0]):
        if short.rsplit("\\", 1)[-1] == "Request":
            continue
        qualified = qualify(text, short)
        path = class_path(qualified)
        if path and read(root, path) is not None:
            return {"name": qualified.rsplit("\\", 1)[-1], "qualified": qualified, "file": path}
    return None


def rules_array(text, verb):
    """
    (array literal, method name, line) of the rules that apply to `verb`:
    the isMethod('post') / ('put') branch of rules(), a storeRules() /
    updateRules() it returns, or rules()'s own return. None when not found.
    """

    clean = blank_comments(text or "")
    verb = verb.lower()
    span = method_span(clean, "rules")
    if span:
        params, body, line = span
        branches = {}
        for match in re.finditer(r"isMethod\(\s*['\"](\w+)['\"]\s*\)", body):
            brace = body.find("{", match.end())
            end = matching(body, brace, "{", "}") if brace > 0 else -1
            if end > 0:
                branches.setdefault(match.group(1).lower(), body[brace + 1:end])
        block = branches.get(verb) or (branches.get("put") if verb == "patch" else None)
        if branches and block is None:
            return None
        block = body if block is None else block
        literal = array_after(block)
        if literal:
            return literal, "rules", line
        called = re.search(r"return\s+\$this->(\w+)\(", block)
        if called:
            target = method_span(clean, called.group(1))
            if target and array_after(target[1]):
                return array_after(target[1]), called.group(1), target[2]
    fallback = {"post": "storeRules", "put": "updateRules", "patch": "updateRules"}.get(verb)
    target = method_span(clean, fallback) if fallback else None
    if target and array_after(target[1]):
        return array_after(target[1]), fallback, target[2]
    return None


def constant_value(root, text, expression, depth=0):
    """Value(s) of `Class::CONST` or of a `Class::all()` that returns constants, read from the class file; None if unknown."""

    match = re.fullmatch(r"\\?([\w\\]+)::(\w+)(\(\))?", expression.strip())
    if not match or depth > 2:
        return None
    short, member, call = match.groups()
    source = text if short in ("self", "static") else read(root, class_path(qualify(text, short)) or "")
    if source is None:
        return None
    if not call:
        found = re.search(rf"\bconst\s+{re.escape(member)}\s*=\s*('[^']*'|\"[^\"]*\"|-?\d+)", source)
        if not found:
            return None
        literal = _STRING.fullmatch(found.group(1))
        return (literal.group(1) if literal.group(1) is not None else literal.group(2)) if literal else int(found.group(1))
    span = method_span(source, member)
    literal = array_after(span[1]) if span else None
    if not literal:
        return None
    return [v for v in (literal_value(root, source, item, depth + 1) for item in split_top_level(literal[1:-1])) if v is not None]


def literal_value(root, text, item, depth=0):
    item = item.strip()
    string = _STRING.fullmatch(item)
    if string:
        return string.group(1) if string.group(1) is not None else string.group(2)
    if re.fullmatch(r"-?\d+", item):
        return int(item)
    value = constant_value(root, text, item, depth)
    return None if isinstance(value, list) else value


def rule_items(value, root, text):
    """(rules, allowed values or None, custom checks) of one field's rule definition."""

    value = value.strip()
    rules, allowed, custom = [], None, []
    items = split_top_level(value[1:-1]) if value.startswith("[") else [value]
    for item in items:
        item = item.strip()
        if not item:
            continue
        if item.startswith("function") or item.startswith("fn"):
            custom.append("custom check (closure)")
            continue
        new = re.match(r"new\s+\\?([\w\\]+)", item)
        if new:
            custom.append(new.group(1).rsplit("\\", 1)[-1])
            continue
        rule_in = re.match(r"Rule::in\((.*)\)$", item, re.DOTALL)
        if rule_in:
            inner = rule_in.group(1).strip()
            if inner.startswith("["):
                values = [literal_value(root, text, x) for x in split_top_level(inner[1:-1])]
            else:
                values = constant_value(root, text, inner)
            if values is not None and all(v is not None for v in values):
                allowed = list(values)
                rules.append("in:" + ",".join(str(v) for v in allowed))
            else:
                rules.append("in: (decided at run time)")
            continue
        other = re.match(r"Rule::(\w+)\(\s*['\"]?(\w*)", item)
        if other:
            rules.append(f"{other.group(1)}:{other.group(2)}" if other.group(2) else other.group(1))
            continue
        text_value = evaluate(item, {})
        if text_value is None:   # 'unique:sets,name,' . $id: keep the literal part
            literal = _STRING.match(item)
            text_value = (literal.group(1) or literal.group(2) or "").rstrip(",") if literal else None
        if text_value:
            rules += [r for r in text_value.split("|") if r]
    for rule in rules:
        if rule.startswith("in:") and allowed is None and "(" not in rule:
            allowed = rule[3:].split(",")
    return rules, allowed, custom


def parse_rules(literal, root, text):
    """[{field, rules, required, allowed, custom}] of a rules array literal."""

    fields = []
    for item in split_top_level(literal.strip()[1:-1]):
        if "=>" not in item:
            continue
        key, value = item.split("=>", 1)
        field = evaluate(key.strip(), {})
        if not field:
            continue
        rules, allowed, custom = rule_items(value, root, text)
        required = "required" in rules and "sometimes" not in rules
        fields.append({"field": field, "rules": rules, "required": required, "allowed": allowed, "custom": custom})
    return fields


# ---- a body from the rules ------------------------------------------------------------------

SAMPLES = {
    "title": "Flooded road near the central market", "content": "Water is knee-deep; two families need to move to the school.",
    "description": "Field reports from the flood response", "name": "Flood response 2026", "realname": "Amina Odhiambo",
    "author_realname": "Amina Odhiambo", "email": "volunteer@example.org", "author_email": "volunteer@example.org",
    "password": "a-long-passphrase", "tag": "Flood damage", "slug": "flood-damage", "color": "#2563eb", "icon": "tag",
    "message": "Flash flood on Mombasa Road, 3 cars stuck", "contact": "+254712345678", "url": "https://partner.example.org/hook",
    "shared_secret": "change-me", "language": "en", "base_language": "en", "locale": "en_US", "lat": -1.2921, "lon": 36.8219,
}

PREFERRED = ("report", "draft", "post", "sms", "en")


def sample_value(field, rules, allowed):
    """A value that passes the field's rules: allowed values first, then the field's name, then its type."""

    if allowed:
        return next((v for v in PREFERRED if v in allowed), allowed[0])
    leaf = field.rsplit(".", 1)[-1]
    kinds = {r.split(":", 1)[0] for r in rules}
    if "array" in kinds:
        return []
    if "boolean" in kinds:
        return True
    if kinds & {"integer", "numeric", "exists"} or leaf == "id" or leaf.endswith("_id"):
        return 1
    if leaf in SAMPLES:
        return SAMPLES[leaf]
    if "email" in kinds:
        return SAMPLES["email"]
    if "date" in kinds:
        return "2026-10-28 09:30:00"
    if "url" in kinds:
        return SAMPLES["url"]
    return "example"


def generated_body(fields):
    """Required top-level fields with sample values (nested `a.*.b` rules stay in the table)."""

    return {f["field"]: sample_value(f["field"], f["rules"], f["allowed"]) for f in fields if f["required"] and "." not in f["field"]}


# ---- Ushahidi's own tests -------------------------------------------------------------------

def parse_feature(path, text):
    """One dict per Behat scenario: verb, path, id, api_url, token, data, query, status, checks, line."""

    scenarios, current, background_url = [], None, None
    lines = text.splitlines()
    i = 0
    while i < len(lines):
        line = lines[i].strip()
        if line.startswith("#"):
            i += 1
            continue
        if line.startswith("Background:"):
            current = {"background": True}
        elif line.startswith("Scenario"):
            current = {"file": path, "line": i + 1, "scenario": line.split(":", 1)[-1].strip(), "checks": [], "api_url": background_url}
            scenarios.append(current)
        elif current is not None:
            want = re.search(r'I want to ([a-z ]+?) "', line)
            docstring = re.search(r'the request "(data|query string)" is:', line)
            if want:
                current["verb"] = VERBS.get(want.group(1))
            elif re.search(r'the api_url is "([^"]*)"', line):
                url = re.search(r'the api_url is "([^"]*)"', line).group(1)
                if current.get("background"):
                    background_url = url
                current["api_url"] = url
            elif re.search(r'the oauth token is "([^"]+)"', line):
                current["token"] = re.search(r'the oauth token is "([^"]+)"', line).group(1)
            elif re.search(r'its "id" is "([^"]+)"', line):
                current["id"] = re.search(r'its "id" is "([^"]+)"', line).group(1)
            elif docstring and i + 1 < len(lines) and lines[i + 1].strip() == '"""':
                end = next((j for j in range(i + 2, len(lines)) if lines[j].strip() == '"""'), len(lines))
                block = "\n".join(lines[i + 2:end])
                current["data" if docstring.group(1) == "data" else "query"] = block.strip()
                i = end
            elif re.search(r'When I request "([^"]+)"', line):
                current["path"] = re.search(r'When I request "([^"]+)"', line).group(1)
            elif re.search(r"status code should be (\d+)", line):
                current.setdefault("status", int(re.search(r"status code should be (\d+)", line).group(1)))
            elif re.search(r'response has an? "([^"]+)" property', line):
                current["checks"].append(re.search(r'response has an? "([^"]+)" property', line).group(1))
        i += 1
    return [s for s in scenarios if s.get("verb") and s.get("path")]


def feature_scenarios(root):
    """Every Behat scenario of the checkout's tests/, parsed once per process."""

    key = str(root)
    with _LOCK:
        if key not in _FEATURES:
            found = []
            tests = Path(root) / "tests"
            for path in sorted(tests.rglob("*.feature")) if tests.is_dir() else []:
                try:
                    found += parse_feature(str(path.relative_to(root)), path.read_text(encoding="utf-8", errors="replace"))
                except OSError:
                    continue
            _FEATURES[key] = found
        return _FEATURES[key]


def scenario_url(s):
    """
    (version, path) a scenario requests, built the way Behat's RestContext
    does: api_url (default "api/v3") + path, plus "/<its id>" for GET when
    an id is set and always for PUT, PATCH and DELETE.
    """

    api_url = "api/v3" if s.get("api_url") is None else s["api_url"]
    match = re.search(r"\bv\d+\b", api_url)
    path = s["path"].split("?", 1)[0]
    if s.get("id") and s["verb"] in ("GET", "PUT", "PATCH", "DELETE"):
        path = path.rstrip("/") + "/" + s["id"]
    return (match.group(0) if match else ""), path


def endpoint_regex(endpoint):
    """(version, regex) for an endpoint path like /v5/posts/{id}: {param} matches one path segment."""

    match = re.match(r"/(v\d+)(/.*)?$", endpoint.get("path") or "")
    version, rest = (match.group(1), match.group(2) or "/") if match else ("", endpoint.get("path") or "/")
    parts = [r"[^/]+" if re.fullmatch(r"\{[^}]+\}", p) else re.escape(p) for p in rest.strip("/").split("/") if p]
    return version, re.compile("^/" + "/".join(parts) + "/?$")


def scenarios_for(endpoint, scenarios):
    """The scenarios that call this endpoint: same verb, same API version, a path its pattern matches."""

    version, pattern = endpoint_regex(endpoint)
    found = []
    for s in scenarios:
        s_version, s_path = scenario_url(s)
        if s["verb"] == endpoint.get("method") and s_version == version and pattern.match(s_path):
            found.append(s)
    return found


def parse_json(block):
    try:
        return json.loads(block)
    except (TypeError, ValueError):
        return None


# ---- putting it together --------------------------------------------------------------------

def curl_command(method, url, body, needs_login, auth_header="Authorization: Bearer YOUR_ACCESS_TOKEN"):
    """A copy-paste cURL command; single quotes in the JSON are escaped for the shell."""

    # HEAD: `curl -I` (with -X HEAD curl waits for a body that never comes)
    parts = [f"curl -I '{url}'" if method == "HEAD" else f"curl -X {method} '{url}'"]
    if needs_login:
        parts.append(f"-H '{auth_header}'")
    parts.append("-H 'Accept: application/json'")
    if body is not None:
        parts.append("-H 'Content-Type: application/json'")
        parts.append("-d '" + json.dumps(body, indent=2, ensure_ascii=False).replace("'", "'\\''") + "'")
    return " \\\n  ".join(parts)


def resource_class(root, handler, action):
    """{name, file} of the first `new XResource(` / `XCollection(` the handler method returns, or None."""

    text = read(root, (handler or {}).get("file", ""))
    span = method_span(blank_comments(text or ""), action or "")
    match = re.search(r"new\s+([\\\w]+(?:Resource|Collection))\s*\(", span[1]) if span else None
    if not match:
        return None
    path = class_path(qualify(text, match.group(1)))
    return {"name": match.group(1).rsplit("\\", 1)[-1], "file": path} if path and read(root, path) is not None else None


# ---- FastAPI handlers (the Tasking Manager) ---------------------------------------------------
# Every Tasking Manager handler carries a Swagger-style block in its docstring
# after a "---" line: tags, the parameters (path, query, header and one "body"
# parameter with a schema of properties, each with type / default / description)
# and the responses (status code -> description). The example is built from
# that block: the body from the properties' defaults (a sample value when a
# property has none), the status codes from "responses", the login requirement
# from the Depends(login_required / admin_only) the catalog recorded as
# middleware. No test bodies: the Tasking Manager's API tests build requests
# in Python helpers, not in readable fixtures.

_PY_DEF_LINE = re.compile(r"^(\s*)(?:async\s+)?def\s+(\w+)\s*\(", re.MULTILINE)
_DOCSTRING = re.compile(r"^\s*(?:[rRuU]{0,2})(\"\"\"|''')(.*?)\1", re.DOTALL)

AUTH_LABELS = {"login_required": "a logged-in user", "admin_only": "an administrator",
               "login_required_optional": "anyone (a login adds more)", "pm_only": "a project manager"}


def handler_docstring(text, function):
    """(docstring, 1-based line of the def) of a module-level function, ("", None) when it has none."""

    for match in _PY_DEF_LINE.finditer(text):
        if match.group(2) != function:
            continue
        close = matching(text, match.end() - 1)
        if close < 0:
            return "", None
        colon = text.find(":", close)
        body = text[colon + 1:] if colon >= 0 else ""
        found = _DOCSTRING.match(body)
        return (found.group(2) if found else ""), text.count("\n", 0, match.start()) + 1
    return "", None


def _scalar(text):
    """A YAML-ish scalar: quotes dropped, true/false/null and integers converted."""

    value = text.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        return value[1:-1]
    lowered = value.lower()
    if lowered in ("true", "yes"):
        return True
    if lowered in ("false", "no"):
        return False
    if lowered in ("null", "~", ""):
        return None
    if re.fullmatch(r"-?\d+", value):
        return int(value)
    return value


def _parse_block(lines):
    """
    A nested dict / list / scalar from (indent, text) lines. Indentation
    defines nesting as in YAML, but leniently: the keys of a "- key: value"
    list item may be indented deeper than the item's first key (the Tasking
    Manager's docstrings do that), and a key without children is None.
    """

    if not lines:
        return None
    if lines[0][1].startswith("- "):
        items = []
        position = 0
        while position < len(lines):
            dash_col, text = lines[position]
            if not text.startswith("- "):
                position += 1
                continue
            children = []
            position += 1
            while position < len(lines) and lines[position][0] > dash_col:
                children.append(lines[position])
                position += 1
            head = text[2:].strip()
            if head:
                base = min((indent for indent, _ in children), default=dash_col + 2)
                children.insert(0, (base, head))
            items.append(_parse_block(children) if any(":" in t for _, t in children) else _scalar(head))
        return items
    level = min(indent for indent, _ in lines)
    mapping = {}
    position = 0
    while position < len(lines):
        indent, text = lines[position]
        position += 1
        if indent != level or ":" not in text:
            continue
        key, _, rest = text.partition(":")
        children = []
        while position < len(lines) and lines[position][0] > level:
            children.append(lines[position])
            position += 1
        if rest.strip():
            mapping[_scalar(key)] = _scalar(rest)
        else:
            mapping[_scalar(key)] = _parse_block(children) if children else None
    return mapping


def swagger_block(docstring):
    """The documentation block after the "---" separator of a handler docstring, {} when there is none."""

    if "---" not in docstring:
        return {}
    lines = []
    for raw in docstring.split("---", 1)[1].splitlines():
        if raw.strip() and not raw.strip().startswith("#"):
            lines.append((len(raw) - len(raw.lstrip()), raw.strip()))
    try:
        parsed = _parse_block(lines)
    except (ValueError, TypeError, RecursionError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def swagger_fields(block):
    """[{field, rules, required, allowed, custom}] from the body parameter's schema properties (the panel's rules table)."""

    body = next((p for p in block.get("parameters") or [] if isinstance(p, dict) and p.get("in") == "body"), None)
    if not body:
        return []
    schema = body.get("schema") if isinstance(body.get("schema"), dict) else {}
    properties = schema.get("properties") or body.get("properties") or {}
    required = set(schema.get("required") or body.get("required_fields") or [])
    if isinstance(body.get("required"), list):
        required |= set(body["required"])
    fields = []
    for name, spec in (properties.items() if isinstance(properties, dict) else []):
        spec = spec if isinstance(spec, dict) else {}
        rules = [str(spec.get("type") or "string")]
        if spec.get("description"):
            rules.append(f"description: {spec['description']}")
        if "default" in spec:
            rules.append(f"default: {spec['default']}")
        fields.append({"field": str(name), "rules": rules, "required": str(name) in required, "allowed": [],
                       "custom": [], "default": spec.get("default")})
    return fields


def swagger_body(fields):
    """A request body from the documented properties: the documented default of each, else a sample value."""

    body = {}
    for f in fields:
        if f.get("default") is not None:
            body[f["field"]] = f["default"]
        else:
            body[f["field"]] = sample_value(f["field"], [r for r in f["rules"] if ":" not in r], [])
    return body


def swagger_outcomes(block, file, line):
    """[{status, scenario, as, file, line}] from the responses block (the handler's own documentation)."""

    outcomes = []
    for code, spec in sorted((block.get("responses") or {}).items(), key=lambda item: str(item[0])):
        try:
            status = int(code)
        except (TypeError, ValueError):
            continue
        description = spec.get("description") if isinstance(spec, dict) else str(spec or "")
        outcomes.append({"status": status, "scenario": str(description or "").strip() or f"HTTP {status}", "as": "documented",
                         "file": file, "line": line})
    return outcomes


def swagger_path_defaults(block):
    """{parameter name: documented default} of the path parameters, for a URL with real-looking ids."""

    return {str(p.get("name")): p.get("default") for p in block.get("parameters") or []
            if isinstance(p, dict) and p.get("in") == "path" and p.get("default") is not None}


def dto_class(root, handler_file, text, function):
    """The DTO the handler builds from the body (`LockTaskDTO(...)` in its code), with the module it is imported from."""

    span = method_span_python(text, function)
    if not span:
        return None
    body = text[span[0]:span[1]]
    names = [n for n in re.findall(r"\b([A-Z]\w+DTO)\s*\(", body) if n != "AuthUserDTO"]
    if not names:
        return None
    name = names[0]
    module = next((m for m, imported in re.findall(r"^from\s+([\w.]+)\s+import\s+\(?([^)]*?)\)?\s*$", text, re.MULTILINE | re.DOTALL)
                   if re.search(r"\b" + re.escape(name) + r"\b", imported)), None)
    path = module.replace(".", "/") + ".py" if module else None
    return {"name": name, "file": path if path and read(root, path) is not None else handler_file}


def method_span_python(text, function):
    """(start, end) offsets of a module-level function's text (to the next top-level statement), or None."""

    match = next((m for m in _PY_DEF_LINE.finditer(text) if m.group(2) == function and not m.group(1)), None)
    if not match:
        return None
    nxt = re.compile(r"^(?:@|async\s+def\s|def\s|class\s)", re.MULTILINE).search(text, match.end())
    return match.start(), nxt.start() if nxt else len(text)


# ---- request bodies from the handler's request model (Drone / Field Tasking Managers) -------------
# They document no Swagger block; the body is a Pydantic (or msgspec) model in the
# handler's signature: `data: Annotated[ProjectCreate, Body(...)]` (Litestar) or
# `event: project_schemas.TaskEventIn` (FastAPI). The model's fields, with example
# values chosen from their types, make the example body; read statically.

_PY_CLASS_LINE = re.compile(r"^class\s+(\w+)\s*(?:\(([^)]*)\))?\s*:", re.MULTILINE)
MODEL_BASES = {"BaseModel", "Struct", "SQLModel", "TypedDict"}
ENUM_BASES = {"Enum", "IntEnum", "StrEnum"}
NOT_A_BODY = re.compile(r"\b(Depends|Provide|Security|Query|Path|Header|Cookie|File|Form|UploadFile|Request|Response|"
                        r"BackgroundTasks|WebSocket|State)\b")
_MODELS = {}


def model_index(root):
    """{class name: {file, line, bases, body}} of every class in the checkout's Python code (tests left out), read once."""

    key = str(root)
    if key in _MODELS:
        return _MODELS[key]
    index = {}
    for path in sorted(Path(root).rglob("*.py")):
        relative = path.relative_to(root).as_posix()
        if any(part in ("tests", "migrations", "node_modules", "__pycache__") or part.startswith(".") for part in relative.split("/")[:-1]):
            continue
        try:
            text = path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            continue
        for match in _PY_CLASS_LINE.finditer(text):
            end = re.compile(r"^\S", re.MULTILINE).search(text, match.end())
            bases = [b.strip().rsplit(".", 1)[-1] for b in (match.group(2) or "").split(",") if b.strip() and "=" not in b]
            index.setdefault(match.group(1), {"file": relative, "line": text.count("\n", 0, match.start()) + 1,
                                              "bases": bases, "body": text[match.end():end.start() if end else len(text)]})
    _MODELS[key] = index
    return index


def is_model(index, name, depth=0):
    info = index.get(name)
    if not info or depth > 5:
        return False
    return any(b in MODEL_BASES or is_model(index, b, depth + 1) for b in info["bases"])


def is_enum(index, name):
    info = index.get(name)
    return bool(info) and any(b in ENUM_BASES for b in info["bases"])


def model_fields(index, name, depth=0):
    """[(field, annotation, default text or None)] of a model, its base models' fields first."""

    info = index.get(name)
    if not info or depth > 5:
        return []
    fields = {}
    for base in info["bases"]:
        if is_model(index, base) or base in index and base not in MODEL_BASES:
            for field in model_fields(index, base, depth + 1):
                fields[field[0]] = field
    body = info["body"]
    indent = re.search(r"^([ \t]+)\S", body, re.MULTILINE)
    if indent:
        pattern = re.compile(r"^" + indent.group(1) + r"([a-z_]\w*)\s*:\s*([^=\n]+?)\s*(?:=\s*(.+?))?\s*$", re.MULTILINE)
        for field, annotation, default in pattern.findall(body):
            if field.startswith("_") or field == "model_config" or "ClassVar" in annotation:
                continue
            fields[field] = (field, annotation.strip(), default or None)
    return list(fields.values())


def enum_first_value(index, name):
    body = index[name]["body"]
    member = re.search(r"^[ \t]+([A-Z_][A-Z0-9_]*)\s*=\s*(.+?)\s*$", body, re.MULTILINE)
    if not member:
        return name
    literal = _literal(member.group(2))
    return member.group(1) if literal is _NO_LITERAL or literal is None else literal


_NO_LITERAL = object()


def _literal(text):
    """A Python literal (string, number, True/False/None) as JSON, or _NO_LITERAL."""

    text = (text or "").strip()
    try:
        import ast
        value = ast.literal_eval(text)
    except (ValueError, SyntaxError):
        return _NO_LITERAL
    return value if isinstance(value, (str, int, float, bool)) or value is None else _NO_LITERAL


def _inner(annotation):
    """The first type argument of X[...] (Annotated keeps its first; Optional / list / ... their element)."""

    start, end = annotation.find("["), annotation.rfind("]")
    if not 0 <= start < end:
        return ""       # an annotation cut at a line break ("Annotated[" ...): no element type to read
    inner = split_args(annotation[start + 1:end])
    return inner[0] if inner else ""


def split_args(text):
    parts, depth, current = [], 0, ""
    for c in text:
        if c in "[(":
            depth += 1
        elif c in "])":
            depth -= 1
        if c == "," and depth == 0:
            parts.append(current.strip())
            current = ""
        else:
            current += c
    return parts + ([current.strip()] if current.strip() else [])


def type_sample(index, annotation, depth=0):
    """(example value, words for the rules pane, allowed values) for a type annotation."""

    a = annotation.strip().strip("'\"")
    if not a or depth > 6:
        return "string", "value", []
    head = a.split("[", 1)[0].rsplit(".", 1)[-1]
    if head == "Annotated":
        return type_sample(index, _inner(a), depth)
    options = [p for p in split_args(a.replace("|", ",")) if p and p != "None"] if "|" in a else None
    if options:
        return type_sample(index, options[0], depth)
    if head == "Optional":
        return type_sample(index, _inner(a), depth)
    if head == "Literal":
        values = [v for v in (_literal(x) for x in split_args(a[a.find("[") + 1:a.rfind("]")])) if v is not _NO_LITERAL]
        return (values[0] if values else None), "one of the listed values", values
    if head in ("list", "List", "Sequence", "set", "Set", "tuple", "Tuple", "conlist"):
        value, words, _ = type_sample(index, _inner(a), depth + 1) if "[" in a else (None, "", [])
        return ([value] if value is not None else []), f"list of {words or 'values'}", []
    if head in ("dict", "Dict", "Mapping", "Any", "Json", "object"):
        return {}, "object", []
    if "FeatureCollection" in head:
        return {"type": "FeatureCollection", "features": []}, "GeoJSON FeatureCollection", []
    if head in ("Feature",):
        return {"type": "Feature", "geometry": None, "properties": {}}, "GeoJSON Feature", []
    if head in ("Polygon", "MultiPolygon", "Geometry", "Point", "LineString"):
        return {"type": head if head != "Geometry" else "Polygon", "coordinates": []}, f"GeoJSON {head}", []
    simple = {
        "str": ("string", "text"), "constr": ("string", "text"), "EmailStr": ("user@example.org", "e-mail address"),
        "HttpUrl": ("https://example.org", "URL"), "AnyUrl": ("https://example.org", "URL"), "AnyHttpUrl": ("https://example.org", "URL"),
        "int": (1, "whole number"), "conint": (1, "whole number"), "PositiveInt": (1, "positive whole number"),
        "float": (1.0, "number"), "Decimal": (1.0, "number"), "confloat": (1.0, "number"), "bool": (True, "true / false"),
        "UUID": ("3fa85f64-5717-4562-b3fc-2c963f66afa6", "UUID"), "datetime": ("2026-11-02T09:00:00Z", "date and time"),
        "date": ("2026-11-02", "date"), "bytes": ("", "bytes"),
    }
    if head in simple:
        value, words = simple[head]
        return value, words, []
    if is_enum(index, head):
        members = re.findall(r"^[ \t]+[A-Z_][A-Z0-9_]*\s*=\s*(.+?)\s*$", index[head]["body"], re.MULTILINE)
        allowed = [v for v in (_literal(m) for m in members) if v is not _NO_LITERAL and v is not None][:12]
        return enum_first_value(index, head), f"one of {head}", allowed
    if is_model(index, head) and depth < 2:
        return model_body(index, head, depth + 1)[0], f"object ({head})", []
    return "string", head or "value", []


def model_body(index, name, depth=0):
    """(example body, rules-pane fields) of a request model."""

    body, fields = {}, []
    for field, annotation, default in model_fields(index, name)[:30]:
        value, words, allowed = type_sample(index, annotation, depth)
        required = default is None or default.startswith("Field(...") or default.startswith("Field(default=...")
        literal = _literal(default) if default and not default.startswith("Field(") else _NO_LITERAL
        if literal is not _NO_LITERAL and literal is not None:
            value = literal
        body[field] = value
        fields.append({"field": field, "rules": [words] if words else [], "required": required, "allowed": allowed,
                       "custom": [], "default": None if literal is _NO_LITERAL else literal})
    return body, fields


def body_model(root, text, function, framework):
    """{name, file, line} of the request model a handler takes as its body, or None."""

    match = re.search(r"^(?:async\s+)?def\s+" + re.escape(function) + r"\s*\(", text or "", re.MULTILINE)
    if not match:
        return None
    depth, i = 1, match.end()
    while i < len(text) and depth:
        depth += {"(": 1, ")": -1}.get(text[i], 0)
        i += 1
    index = model_index(root)
    for parameter in split_args(text[match.end():i - 1]):
        name, _, rest = parameter.partition(":")
        name = name.strip().lstrip("*")
        if not rest or name in ("self", "cls", "request", "db", "current_user", "auth_user", "user", "state"):
            continue
        if framework == "litestar" and name != "data":     # Litestar: the body is always the `data` parameter
            continue
        if NOT_A_BODY.search(rest):
            continue
        for candidate in re.findall(r"\b([A-Z]\w*)\b", rest.split("=", 1)[0]):
            if is_model(index, candidate):
                info = index[candidate]
                return {"name": candidate, "file": info["file"], "line": info["line"]}
    return None


def fastapi_example(endpoint, root, framework="fastapi"):
    """The example panel for a FastAPI endpoint, from the handler's documentation block (see above)."""

    method = endpoint.get("method", "GET")
    handler = endpoint.get("handler") or {}
    file = handler.get("file") or endpoint.get("route_file")
    text = read(root, file) if file else None
    docstring, line = handler_docstring(text or "", endpoint.get("action") or "")
    block = swagger_block(docstring)
    fields = swagger_fields(block)
    middleware = [str(m) for m in endpoint.get("middleware") or []]
    needs_login = any(m in ("login_required", "admin_only", "pm_only") for m in middleware)
    body = swagger_body(fields) if method in ("POST", "PUT", "PATCH") and fields else None

    path = endpoint.get("path") or "/"
    defaults = swagger_path_defaults(block)
    url_path = re.sub(r"\{([^}]+)\}", lambda m: str(defaults.get(m.group(1), "1")), path)
    outcomes = swagger_outcomes(block, file, line)
    per_status = {o["status"]: 1 for o in outcomes}
    request = dto_class(root, file, text, endpoint.get("action") or "") if text else None
    source = "docs" if body is not None else None
    if body is None and method in ("POST", "PUT", "PATCH") and text and root:
        model = body_model(root, text, endpoint.get("action") or "", framework)
        if model:
            body, fields = model_body(model_index(root), model["name"])
            request, source = {"name": model["name"], "file": model["file"], "line_hint": model["line"]}, "model"

    return {
        "endpoint": {k: endpoint.get(k) for k in ("method", "path", "controller", "action", "version")},
        "url": BASE_URL + url_path, "needs_login": needs_login,
        "as": next((AUTH_LABELS[m] for m in middleware if m in AUTH_LABELS), "anyone"),
        "request_class": ({"name": request["name"], "file": request["file"], "rules_method": None,
                           "line": request.get("line_hint")} if request else None),
        "rules": fields,
        "body": body, "body_source": source,
        "test_example": None,
        "outcomes": outcomes[:10],
        "status_counts": per_status,
        "curl": curl_command(method, BASE_URL + url_path, body, needs_login, auth_header="Authorization: Token YOUR_SESSION_TOKEN"),
        "resource": None,
        "source": "docs",
        "documented": bool(block),
        "doc_line": line,
    }


def example_for(endpoint, root, framework="laravel"):
    """
    Everything the catalog's "Example request" panel shows for one endpoint.
    `framework` is the repository's: "laravel" (Ushahidi: form requests and
    Behat tests, below) or "fastapi" (the Tasking Manager: the handler's
    documentation block, fastapi_example).
    """

    if framework in ("fastapi", "litestar"):     # a Python handler: its documentation block or its request model
        return fastapi_example(endpoint, root, framework)

    method = endpoint.get("method", "GET")
    handler, action = endpoint.get("handler") or {}, endpoint.get("action")
    needs_login = any(str(m).startswith("auth") for m in endpoint.get("middleware") or [])

    request = request_class(root, handler, action) if handler else None
    fields, rules_from = [], None
    if request:
        text = read(root, request["file"])
        found = rules_array(text, method)
        if found:
            fields = parse_rules(found[0], root, text)
            rules_from = {"method": found[1], "line": found[2]}

    tested = scenarios_for(endpoint, feature_scenarios(root)) if root else []
    outcomes, per_status = [], {}
    for s in sorted((s for s in tested if s.get("status")), key=lambda s: (s["status"], s["file"], s["line"])):
        per_status[s["status"]] = per_status.get(s["status"], 0) + 1
        if per_status[s["status"]] <= 2:   # a few per status code: the variety matters more than the count
            outcomes.append(s)
    success = [s for s in tested if s.get("status") in (200, 201)]
    example = next((s for s in success if parse_json(s.get("data")) is not None), None) or (success[0] if success else None)

    body, body_source = None, None
    if method in ("POST", "PUT", "PATCH"):
        if example and parse_json(example.get("data")) is not None:
            body, body_source = parse_json(example["data"]), "test"
        elif fields:
            body, body_source = generated_body(fields), "rules"

    path = endpoint.get("path") or "/"
    sample_id = (example or {}).get("id") or "1"
    url_path = re.sub(r"\{[^}]+\}", sample_id, path)
    url = BASE_URL + ("/api" if re.match(r"/v\d+/", path + "/") else "") + url_path
    query = (example or {}).get("query")
    if method == "GET" and query and "\n" not in query:
        url += "?" + query.lstrip("?")

    return {
        "endpoint": {k: endpoint.get(k) for k in ("method", "path", "controller", "action", "version")},
        "url": url, "needs_login": needs_login,
        "request_class": {**request, "rules_method": (rules_from or {}).get("method"), "line": (rules_from or {}).get("line")} if request else None,
        "rules": fields,
        "body": body, "body_source": body_source,
        "test_example": {"file": example["file"], "line": example["line"], "scenario": example["scenario"],
                         "as": TOKENS.get(example.get("token"), example.get("token") or "anonymous"),
                         "status": example.get("status"), "checks": example.get("checks", [])[:12]} if example else None,
        "outcomes": [{"status": s["status"], "scenario": s["scenario"], "as": TOKENS.get(s.get("token"), s.get("token") or "anonymous"),
                      "file": s["file"], "line": s["line"]} for s in outcomes][:10],
        "status_counts": per_status,
        "curl": curl_command(method, url, body, needs_login),
        "resource": resource_class(root, handler, action) if handler else None,
        "source": "tests",
    }
