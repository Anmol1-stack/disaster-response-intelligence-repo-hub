#!/usr/bin/env python3
"""
MCP server that gives AI coding assistants (Claude Code, Cursor, Gemini CLI)
the Repo Hub as tools: code search, grounded questions, the API catalog,
change impact, the concept map, Sourcegraph and the list of code bases.

It is a thin client of the running hub's HTTP API, so the assistant gets
exactly what the web page shows, from the same index, and no model or
database is loaded here. Standard library only, so it runs with any
python3 (3.8+) on the developer's machine, outside Docker and without the
project's virtualenv.

Transport: MCP over stdio, one JSON-RPC 2.0 message per line on stdin and
stdout (https://modelcontextprotocol.io/specification). Logs go to stderr,
because anything else on stdout would corrupt the protocol stream.

Environment (set in the assistant's MCP config, see assistants.py):
    HUB_URL    base URL of the hub (default http://localhost:8080)
    HUB_TOKEN  the access code, sent as X-Hub-Token (only needed when the
               server sets HUB_ACCESS_TOKEN, as the live site does)
    HUB_REPO   code base the tools use when a call names none

Run by hand to check it: `python3 rag/hub_mcp.py --check` prints the tool
list and the hub's /healthz answer instead of waiting for a client.
"""

import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

SERVER_NAME = "drih-hub"
SERVER_VERSION = "1.0.0"
# Newest first: a client asking for one of these gets it back, any other
# version gets the newest (the spec's negotiation rule)
PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
DEFAULT_URL = "http://localhost:8080"
TOKEN_HEADER = "X-Hub-Token"
CODE_LINES = 30        # lines of code shown per search result; the assistant can open the file for more
LIST_LIMIT = 40        # endpoints listed at most, so one call cannot flood the assistant's context

INSTRUCTIONS = (
    "Tools of the Disaster Response Intelligence Repo Hub, a code-intelligence service over the Ushahidi "
    "crisis-mapping platform (PHP) and the HOT Tasking Manager (Python). Prefer hub_search, hub_endpoints, "
    "hub_impact and hub_concept: they are instant and use no AI keys. hub_ask writes a grounded answer with "
    "an LLM and spends the hub's scarce Groq tokens: use it for 'how does ... work' questions, not lookups. "
    "Every file and line number in the results comes from the indexed code; quote them, never invent them."
)

REPO_PROPERTY = {
    "type": "string",
    "description": "Code base: 'ushahidi' (default), 'tasking_manager', 'drone_tm', 'field_tm' or 'self' (this hub). "
                   "hub_repos lists them.",
}

TOOLS = [
    {
        "name": "hub_search",
        "title": "Search the code",
        "uses_ai": False,
        "description": "Find code by meaning and by name (classes, methods, files) in the indexed code base. "
                       "Instant, no AI keys. Returns file:lines, Class::method, a one-line summary and the code.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to find, in plain words or identifiers."},
                "k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8,
                      "description": "Number of results."},
                "repo": REPO_PROPERTY,
            },
            "required": ["query"],
        },
    },
    {
        "name": "hub_ask",
        "title": "Ask a grounded question",
        "uses_ai": True,
        "description": "Ask how something in the code works. The hub retrieves the code, reranks it and an LLM "
                       "writes an answer that cites its sources. Takes 5-60 s and spends the hub's Groq tokens: "
                       "use hub_search for plain lookups.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "question": {"type": "string", "description": "The question, in plain English."},
                "repo": REPO_PROPERTY,
            },
            "required": ["question"],
        },
    },
    {
        "name": "hub_endpoints",
        "title": "List API endpoints",
        "uses_ai": False,
        "description": "The code base's REST API catalog: HTTP method, path, controller and method that handles it, "
                       "and the route file. Filter by any part of the path or handler name. No AI keys.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "filter": {"type": "string", "description": "Text the path, controller or method must contain."},
                "repo": REPO_PROPERTY,
            },
        },
    },
    {
        "name": "hub_impact",
        "title": "Change impact of a method",
        "uses_ai": False,
        "description": "Before changing a method: who calls it, which API endpoints reach it, which tests cover it, "
                       "its git history and a risk level. Give the file and a line inside the method. No AI keys.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "file": {"type": "string", "description": "Path inside the code base, as hub_search shows it."},
                "start_line": {"type": "integer", "minimum": 1, "description": "A line inside the method."},
                "repo": REPO_PROPERTY,
            },
            "required": ["file", "start_line"],
        },
    },
    {
        "name": "hub_concept",
        "title": "Explain an area of the code base",
        "uses_ai": False,
        "description": "The concept map: without an id, the list of areas (reports, data sources, ...); with an id, "
                       "a plain-English briefing of that area and where to start reading. No AI keys.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "concept_id": {"type": "string", "description": "An id from the list; omit it to get the list."},
                "repo": REPO_PROPERTY,
            },
        },
    },
    {
        "name": "hub_sourcegraph",
        "title": "Exact search on Sourcegraph",
        "uses_ai": False,
        "description": "Exact keyword, symbol or path search on sourcegraph.com at the indexed commit (the hub's own "
                       "index for code bases sourcegraph.com does not have). Best when you know the exact name. "
                       "No AI keys (Sourcegraph may throttle bursts).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Words, an identifier or a path."},
                "k": {"type": "integer", "minimum": 1, "maximum": 20, "default": 8,
                      "description": "Number of files."},
                "repo": REPO_PROPERTY,
            },
            "required": ["query"],
        },
    },
    {
        "name": "hub_repos",
        "title": "List the code bases",
        "uses_ai": False,
        "description": "The code bases the hub has indexed: name, label, pinned commit, languages and size.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


class HubError(Exception):
    """The hub could not answer; the message is meant for the assistant (and its user)."""


def setting(name, default=""):
    """
    An environment value, treating an unexpanded placeholder as unset:
    an MCP client that does not expand "$HUB_TOKEN" or "${env:HUB_TOKEN}"
    would otherwise send the placeholder itself as the access code.
    """

    value = (os.environ.get(name) or "").strip()
    if not value or value.startswith("$"):
        return default
    return value


class HubClient:
    """The hub's HTTP API: GET / POST JSON with the access code and the server's own error messages."""

    def __init__(self, base_url=None, token=None, default_repo=None):
        self.base_url = (base_url or setting("HUB_URL", DEFAULT_URL)).rstrip("/")
        self.token = token if token is not None else setting("HUB_TOKEN")
        self.default_repo = default_repo if default_repo is not None else setting("HUB_REPO")

    def repo(self, args):
        return str(args.get("repo") or self.default_repo or "").strip() or None

    def request(self, path, params=None, body=None, timeout=60):
        query = {key: value for key, value in (params or {}).items() if value not in (None, "")}
        url = self.base_url + path + ("?" + urllib.parse.urlencode(query) if query else "")
        data = json.dumps(body).encode() if body is not None else None
        headers = {"Accept": "application/json", "User-Agent": f"{SERVER_NAME}/{SERVER_VERSION}"}
        if data is not None:
            headers["Content-Type"] = "application/json"
        if self.token:
            headers[TOKEN_HEADER] = self.token
        try:
            with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=headers), timeout=timeout) as reply:
                return json.loads(reply.read().decode("utf-8") or "{}")
        except urllib.error.HTTPError as error:
            raise HubError(http_error_message(error)) from None
        except (urllib.error.URLError, OSError) as error:
            reason = getattr(error, "reason", error)
            raise HubError(f"Could not reach the hub at {self.base_url} ({reason}). Is it running? "
                           f"Set HUB_URL to its address.") from None
        except ValueError:
            raise HubError(f"The hub at {self.base_url} did not answer with JSON: is HUB_URL right?") from None


def http_error_message(error):
    """The server's own message for an HTTP error, plus what to do for the two that need the user."""

    try:
        payload = json.loads(error.read().decode("utf-8") or "{}")
    except (ValueError, OSError):
        payload = {}
    detail = payload.get("error") or payload.get("detail") or error.reason
    message = f"The hub answered HTTP {error.code}: {detail if isinstance(detail, str) else json.dumps(detail)}"
    if error.code == 401:
        message += " Set HUB_TOKEN to the hub's access code in this MCP server's config."
    elif error.code == 429:
        message += f" Try again in {error.headers.get('Retry-After') or 'a few'} s."
    elif error.code == 404:
        message += " This hub version may not offer that feature."
    return message


# ---- formatting: compact text an assistant can read and quote ------------------------------------

def location(item):
    """file:start-end, the form editors and assistants open directly."""

    start, end = item.get("start_line"), item.get("end_line")
    if start and end and end != start:
        return f"{item.get('file')}:{start}-{end}"
    return f"{item.get('file')}:{start}" if start else str(item.get("file"))


def symbol(item):
    cls, method = item.get("class") or "", item.get("method") or ""
    return f"{cls}::{method}" if cls and method else (cls or method)


def clip_code(text, lines=CODE_LINES):
    rows = str(text or "").rstrip().splitlines()
    shown = "\n".join(rows[:lines])
    return shown + (f"\n... ({len(rows) - lines} more lines)" if len(rows) > lines else "")


def format_search(data):
    results = data.get("results") or []
    if not results:
        return f"No code found for {data.get('query')!r} in {data.get('repo') or 'the default code base'}."
    lines = [f"{len(results)} results for {data.get('query')!r} in {data.get('repo')} "
             f"(evidence: {(data.get('evidence') or {}).get('level', 'n/a')}):"]
    for rank, item in enumerate(results, start=1):
        head = f"{rank}. {location(item)}"
        if symbol(item):
            head += f"  {symbol(item)}"
        lines.append(f"{head}  ({item.get('type') or 'code'}, score {float(item.get('score') or 0):.3f})")
        if item.get("summary"):
            lines.append(f"   {item['summary']}")
        lines.append("```\n" + clip_code(item.get("content")) + "\n```")
    return "\n".join(lines)


def format_ask(data):
    lines = []
    if data.get("warning"):
        lines.append(f"Note from the hub: {data['warning']}")
    answer = data.get("answer") or {}
    if answer:
        lines += [answer.get("simple") or "", "", answer.get("technical") or ""]
    else:
        lines.append("No AI answer was produced; the sources below are the search results.")
    sources = data.get("sources") or []
    if sources:
        lines += ["", "Sources (SOURCE n = item n):"]
        lines += [f"SOURCE {n}: {location(item)}  {symbol(item)}".rstrip() for n, item in enumerate(sources, start=1)]
    citations = answer.get("citations") or {}
    trust = [f"grounded: {citations.get('grounded')}"] if citations else []
    if citations.get("invalid"):
        trust.append(f"invalid citations: {citations['invalid']}")
    trust += [f"evidence: {(data.get('evidence') or {}).get('level', 'n/a')}", f"model: {data.get('llm_model')}",
              f"prompt: {data.get('prompt_version')}", f"{(data.get('timings') or {}).get('total_ms', '?')} ms"]
    lines += ["", " · ".join(trust)]
    return "\n".join(lines).strip()


def format_endpoints(data, text_filter):
    endpoints = data.get("endpoints") or []
    wanted = (text_filter or "").strip().lower()
    if wanted:
        endpoints = [e for e in endpoints if wanted in " ".join(
            str(e.get(key) or "") for key in ("method", "path", "controller", "action")).lower()]
    head = f"{len(endpoints)} of {data.get('count', len(data.get('endpoints') or []))} endpoints in {data.get('repo')}"
    lines = [head + (f" matching {text_filter!r}" if wanted else "") + ":"]
    for item in endpoints[:LIST_LIMIT]:
        handler = item.get("handler") or {}
        target = f"{item.get('controller')}::{item.get('action')}" if item.get("controller") else item.get("action")
        where = location(handler) if isinstance(handler, dict) and handler.get("file") else item.get("route_file")
        lines.append(f"{item.get('method'):<6} {item.get('path')}  ->  {target}  ({where})")
    if len(endpoints) > LIST_LIMIT:
        lines.append(f"... {len(endpoints) - LIST_LIMIT} more; give a filter to narrow the list.")
    return "\n".join(lines)


def format_impact(data):
    target = data.get("target") or {}
    lines = [f"Impact of changing {symbol(target) or target.get('source')} ({data.get('repo')}): "
             f"risk {str(data.get('risk', 'n/a')).upper()}"]
    lines += [f"- {reason}" for reason in data.get("reasons") or []]
    for label, key in (("Callers", "callers"), ("Endpoints that reach it", "endpoints"), ("Tests", "tests")):
        items = data.get(key) or []
        lines.append(f"{label}: {len(items)}")
        for item in items[:15]:
            if isinstance(item, dict):
                text = item.get("path") and f"{item.get('method', '')} {item['path']}".strip() or location(item)
                lines.append(f"  - {text}  {symbol(item)}".rstrip())
            else:
                lines.append(f"  - {item}")
    if data.get("possible_callers"):
        lines.append(f"Possible callers by name only: {data['possible_callers']}")
    history = data.get("history") or {}
    if history:
        lines.append(f"Git history: {history.get('commits', 0)} commits, last {history.get('last', 'n/a')}")
    return "\n".join(lines)


def format_concepts(data):
    lines = [f"Areas of {data.get('repo')} (use hub_concept with an id for its briefing):"]

    def walk(items, depth):
        for item in items or []:
            lines.append(f"{'  ' * depth}- {item.get('id')}: {item.get('name')} — {item.get('tagline', '')}".rstrip(" —"))
            walk(item.get("children"), depth + 1)

    walk(data.get("concepts"), 0)
    return "\n".join(lines)


def format_concept(data):
    lines = [f"{data.get('name')} ({data.get('id')}, {data.get('repo')}): {data.get('tagline', '')}",
             f"{data.get('files', 0)} files, {data.get('chunks', 0)} indexed pieces of code."]
    briefing = data.get("briefing") or {}
    for label, key in (("What it is", "what"), ("How it works", "how_it_works"), ("Start here", "start_here"),
                       ("Connects to", "connects_to"), ("Questions to ask next", "questions")):
        value = briefing.get(key)
        if not value:
            continue
        if isinstance(value, list):
            value = "\n".join(f"- {v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)}" for v in value)
        lines += ["", f"{label}:", str(value)]
    for item in (data.get("candidates") or [])[:8]:
        lines.append(f"- read: {item.get('file')}  {item.get('symbol') or ''}".rstrip())
    return "\n".join(lines)


def format_sourcegraph(data):
    results = data.get("results") or []
    engine = "Index search" if data.get("engine") == "index" else "Sourcegraph query"
    lines = [f"{engine} {data.get('query')!r}: {len(results)} files"
             + (" (more matched)" if data.get("limit_hit") else "")]
    if data.get("warning"):
        lines.append(f"Note: {data['warning']}")
    for rank, item in enumerate(results, start=1):
        matches = item.get("matches") or 0      # symbol and path hits have no matching lines
        lines.append(f"{rank}. {location(item)}  {symbol(item)}".rstrip() + (f"  ({matches} matching lines)" if matches else ""))
        lines.append("```\n" + clip_code(item.get("content"), 12) + "\n```")
    return "\n".join(lines)


def format_repos(data):
    lines = ["Code bases indexed by the hub:"]
    for repo in data.get("repos") or []:
        if repo.get("hidden"):
            continue
        lines.append(f"- {repo.get('name')}: {repo.get('label')} ({', '.join(repo.get('languages') or [])}), "
                     f"{repo.get('chunks', 0)} indexed pieces, commit {str(repo.get('commit', ''))[:10]}"
                     + (" [default]" if repo.get("default") else ""))
    return "\n".join(lines)


# ---- tools ---------------------------------------------------------------------------------------

def run_tool(client, name, args):
    """One tool call -> text; HubError for anything the hub could not answer."""

    repo = client.repo(args)
    if name == "hub_search":
        k = int(args.get("k") or 8)
        return format_search(client.request("/api/search", {"q": args["query"], "k": max(1, min(k, 20)), "repo": repo}))
    if name == "hub_ask":
        body = {"question": args["question"]}
        if repo:
            body["repo"] = repo
        return format_ask(client.request("/api/ask", body=body, timeout=300))
    if name == "hub_endpoints":
        return format_endpoints(client.request("/api/catalog", {"repo": repo}), args.get("filter"))
    if name == "hub_impact":
        params = {"file": args["file"], "start_line": int(args["start_line"]), "repo": repo}
        return format_impact(client.request("/api/impact", params))
    if name == "hub_concept":
        concept_id = str(args.get("concept_id") or "").strip()
        if concept_id:
            path = "/api/concepts/" + urllib.parse.quote(concept_id, safe="")
            return format_concept(client.request(path, {"repo": repo}))
        return format_concepts(client.request("/api/concepts", {"repo": repo}))
    if name == "hub_sourcegraph":
        k = int(args.get("k") or 8)
        return format_sourcegraph(client.request("/api/sourcegraph", {"q": args["query"], "k": max(1, min(k, 20)),
                                                                        "repo": repo}, timeout=120))
    if name == "hub_repos":
        return format_repos(client.request("/api/repos"))
    raise KeyError(name)


def tool_listing():
    """The tools as MCP describes them (our own "uses_ai" flag stays out of the protocol)."""

    listed = []
    for tool in TOOLS:
        item = {key: value for key, value in tool.items() if key != "uses_ai"}
        item["annotations"] = {"title": tool["title"], "readOnlyHint": True, "openWorldHint": False}
        listed.append(item)
    return listed


# ---- JSON-RPC over stdio -------------------------------------------------------------------------

def error_response(msg_id, code, message):
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def handle(message, client):
    """One JSON-RPC message -> the response, or None for a notification (nothing is sent back)."""

    if not isinstance(message, dict):
        return error_response(None, -32600, "Invalid request")
    method, msg_id, params = message.get("method"), message.get("id"), message.get("params") or {}
    if msg_id is None:
        return None     # notifications (initialized, cancelled, ...) need no answer
    if method == "initialize":
        asked = params.get("protocolVersion")
        return {"jsonrpc": "2.0", "id": msg_id, "result": {
            "protocolVersion": asked if asked in PROTOCOL_VERSIONS else PROTOCOL_VERSIONS[0],
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "title": "Disaster Response Repo Hub", "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
    if method == "tools/list":
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"tools": tool_listing()}}
    if method == "tools/call":
        name, args = params.get("name"), params.get("arguments") or {}
        tool = next((t for t in TOOLS if t["name"] == name), None)
        if tool is None:
            return error_response(msg_id, -32602, f"Unknown tool: {name}")
        missing = [key for key in tool["inputSchema"].get("required", []) if args.get(key) in (None, "")]
        if missing:
            return error_response(msg_id, -32602, f"{name} needs: {', '.join(missing)}")
        try:
            text, failed = run_tool(client, name, args), False
        except HubError as error:
            text, failed = str(error), True
        except (TypeError, ValueError) as error:
            text, failed = f"Invalid arguments for {name}: {error}", True
        return {"jsonrpc": "2.0", "id": msg_id,
                "result": {"content": [{"type": "text", "text": text}], "isError": failed}}
    return error_response(msg_id, -32601, f"Method not found: {method}")


def serve(stdin=sys.stdin, stdout=sys.stdout, client=None):
    """Read one JSON-RPC message per line until the client closes stdin."""

    client = client or HubClient()
    print(f"{SERVER_NAME} {SERVER_VERSION}: hub at {client.base_url}", file=sys.stderr, flush=True)
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            reply = error_response(None, -32700, "Parse error")
        else:
            if isinstance(message, list):       # a JSON-RPC batch (2025-03-26 clients may send one)
                replies = [r for r in (handle(m, client) for m in message) if r is not None]
                reply = replies or None
            else:
                reply = handle(message, client)
        if reply is not None:
            stdout.write(json.dumps(reply, ensure_ascii=False) + "\n")
            stdout.flush()


def check():
    """`--check`: show the configuration and whether the hub answers, for a person setting it up."""

    client = HubClient()
    print(f"{SERVER_NAME} {SERVER_VERSION}, hub {client.base_url}, access code {'set' if client.token else 'not set'}")
    for tool in TOOLS:
        print(f"  {tool['name']:<16} {'AI, uses tokens' if tool['uses_ai'] else 'no AI'}  {tool['title']}")
    try:
        health = client.request("/healthz", timeout=10)
        print(f"hub answers: {json.dumps(health)[:200]}")
        return 0
    except HubError as error:
        print(f"hub check failed: {error}")
        return 1


if __name__ == "__main__":
    if "--check" in sys.argv[1:]:
        sys.exit(check())
    try:
        serve()
    except KeyboardInterrupt:
        pass
