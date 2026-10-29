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

def curl_command(method, url, body, needs_login):
    """A copy-paste cURL command; single quotes in the JSON are escaped for the shell."""

    parts = [f"curl -X {method} '{url}'"]
    if needs_login:
        parts.append("-H 'Authorization: Bearer YOUR_ACCESS_TOKEN'")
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


def example_for(endpoint, root, framework="laravel"):
    """
    Everything the catalog's "Example request" panel shows for one endpoint.
    `framework` is the repository's ("laravel": Ushahidi, read below;
    "fastapi": the Tasking Manager, whose example from the handler's
    documentation block is still to be written, 2026-10-29).
    """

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
    }
