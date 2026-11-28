"""
The AI Assistants feature: hub_mcp.py (the MCP server Claude Code, Cursor
and Gemini CLI start), assistants.py (what the page shows) and the project
config files at the repository root. The hub's HTTP API is faked: no
network, no LLM.
"""

import io
import json
import urllib.error
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import app as app_module
import assistants
import hub_mcp

ROOT = Path(__file__).resolve().parents[2]

SEARCH_REPLY = {
    "query": "twilio sms", "repo": "ushahidi", "evidence": {"level": "strong"},
    "results": [{"file": "src/Ushahidi/DataSource/Twilio/TwilioController.php", "start_line": 27, "end_line": 83,
                 "class": "TwilioController", "method": "handleRequest", "type": "method", "score": 0.91,
                 "summary": "Handles an incoming Twilio request.", "content": "public function handleRequest()\n{\n}"}],
}


class FakeHub(hub_mcp.HubClient):
    """Records every request and answers from a table, or raises a HubError."""

    def __init__(self, replies=None, error=None):
        super().__init__(base_url="http://hub.test", token="", default_repo="")
        self.replies, self.error, self.calls = replies or {}, error, []

    def request(self, path, params=None, body=None, timeout=60):
        self.calls.append({"path": path, "params": params or {}, "body": body, "timeout": timeout})
        if self.error:
            raise hub_mcp.HubError(self.error)
        return self.replies.get(path, {})


def call(client, name, arguments, msg_id=7):
    return hub_mcp.handle({"jsonrpc": "2.0", "id": msg_id, "method": "tools/call",
                           "params": {"name": name, "arguments": arguments}}, client)


# ---- the MCP protocol ---------------------------------------------------------------------------

@pytest.mark.parametrize("asked, expected", [
    ("2025-06-18", "2025-06-18"), ("2024-11-05", "2024-11-05"), ("1999-01-01", hub_mcp.PROTOCOL_VERSIONS[0]),
])
def test_initialize_negotiates_the_protocol_version(asked, expected):
    reply = hub_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                            "params": {"protocolVersion": asked, "capabilities": {}}}, FakeHub())

    assert reply["id"] == 1
    assert reply["result"]["protocolVersion"] == expected
    assert reply["result"]["capabilities"] == {"tools": {"listChanged": False}}
    assert reply["result"]["serverInfo"]["name"] == "drih-hub"


def test_notifications_get_no_reply_and_ping_gets_an_empty_result():
    assert hub_mcp.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}, FakeHub()) is None
    assert hub_mcp.handle({"jsonrpc": "2.0", "id": 3, "method": "ping"}, FakeHub())["result"] == {}


def test_tools_list_describes_every_tool_without_the_private_flag():
    tools = hub_mcp.handle({"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, FakeHub())["result"]["tools"]

    assert [t["name"] for t in tools] == ["hub_search", "hub_ask", "hub_endpoints", "hub_impact", "hub_concept",
                                          "hub_sourcegraph", "hub_repos"]
    for tool in tools:
        assert "uses_ai" not in tool
        assert tool["inputSchema"]["type"] == "object"
        assert set(tool["inputSchema"].get("required", [])) <= set(tool["inputSchema"]["properties"])
        assert tool["annotations"]["readOnlyHint"] is True


def test_unknown_method_tool_and_missing_arguments_are_json_rpc_errors():
    hub = FakeHub()

    assert hub_mcp.handle({"jsonrpc": "2.0", "id": 4, "method": "resources/list"}, hub)["error"]["code"] == -32601
    assert call(hub, "hub_delete_everything", {})["error"]["code"] == -32602
    missing = call(hub, "hub_impact", {"file": "a.php"})
    assert missing["error"]["code"] == -32602 and "start_line" in missing["error"]["message"]
    assert hub.calls == []


def test_serve_reads_one_message_per_line_and_reports_parse_errors():
    lines = "\n".join([
        json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}}),
        json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}),
        "",
        "this is not json",
        json.dumps([{"jsonrpc": "2.0", "id": 2, "method": "ping"}, {"jsonrpc": "2.0", "method": "x"}]),
    ]) + "\n"
    out = io.StringIO()

    hub_mcp.serve(io.StringIO(lines), out, FakeHub())

    replies = [json.loads(line) for line in out.getvalue().splitlines()]
    assert [r.get("id") for r in replies[:2]] == [1, None]
    assert replies[1]["error"]["code"] == -32700
    assert replies[2] == [{"jsonrpc": "2.0", "id": 2, "result": {}}]


# ---- the tools against a fake hub ---------------------------------------------------------------

def test_search_formats_locations_symbols_and_code_and_caps_k():
    hub = FakeHub({"/api/search": SEARCH_REPLY})

    reply = call(hub, "hub_search", {"query": "twilio sms", "k": 99, "repo": "ushahidi"})

    text = reply["result"]["content"][0]["text"]
    assert reply["result"]["isError"] is False
    assert "src/Ushahidi/DataSource/Twilio/TwilioController.php:27-83" in text
    assert "TwilioController::handleRequest" in text and "public function handleRequest()" in text
    assert hub.calls[0]["params"] == {"q": "twilio sms", "k": 20, "repo": "ushahidi"}


def test_ask_posts_the_question_and_lists_sources_and_trust_signals():
    hub = FakeHub({"/api/ask": {
        "answer": {"simple": "Twilio posts to a webhook.", "technical": "See (SOURCE 1).",
                   "citations": {"grounded": True, "invalid": []}},
        "sources": SEARCH_REPLY["results"], "llm_model": "qwen/qwen3.8-27b", "prompt_version": "answer@v5",
        "evidence": {"level": "moderate"}, "timings": {"total_ms": 8300}, "warning": None,
    }})

    text = call(hub, "hub_ask", {"question": "How does an SMS become a report?", "repo": "ushahidi"})["result"]["content"][0]["text"]

    assert hub.calls[0]["body"] == {"question": "How does an SMS become a report?", "repo": "ushahidi"}
    assert hub.calls[0]["timeout"] >= 120
    assert "SOURCE 1: src/Ushahidi/DataSource/Twilio/TwilioController.php:27-83" in text
    assert "grounded: True" in text and "answer@v5" in text


def test_endpoints_filter_and_list_limit():
    endpoints = [{"method": "GET", "path": f"/v5/posts/{n}", "controller": "PostController", "action": "show",
                  "handler": {"file": "PostController.php", "start_line": 10, "end_line": 20}} for n in range(60)]
    endpoints.append({"method": "POST", "path": "/sms/twilio", "controller": "TwilioController", "action": "handleRequest"})
    hub = FakeHub({"/api/catalog": {"repo": "ushahidi", "count": len(endpoints), "endpoints": endpoints}})

    twilio = call(hub, "hub_endpoints", {"filter": "twilio"})["result"]["content"][0]["text"]
    everything = call(hub, "hub_endpoints", {})["result"]["content"][0]["text"]

    assert "1 of 61 endpoints" in twilio and "TwilioController::handleRequest" in twilio
    assert f"{61 - hub_mcp.LIST_LIMIT} more" in everything


def test_impact_concept_sourcegraph_and_repos_reach_the_right_endpoints():
    hub = FakeHub({
        "/api/impact": {"repo": "ushahidi", "target": {"class": "A", "method": "b"}, "risk": "high",
                        "reasons": ["called from 3 endpoints"], "callers": [{"file": "x.php", "start_line": 4}],
                        "endpoints": [{"method": "POST", "path": "/v5/posts"}], "tests": [], "history": {"commits": 2}},
        "/api/concepts": {"repo": "ushahidi", "concepts": [{"id": "reports", "name": "Reports", "tagline": "t",
                                                            "children": [{"id": "fields", "name": "Fields"}]}]},
        "/api/concepts/data%20sources": {"repo": "ushahidi", "id": "data sources", "name": "Data sources",
                                          "briefing": {"what": "Where reports come from.", "start_here": ["Twilio.php"]}},
        "/api/sourcegraph": {"query": "twilio", "results": [{"file": "T.php", "start_line": 3, "end_line": 9,
                                                              "content": "3: class T"}]},
        "/api/repos": {"repos": [{"name": "ushahidi", "label": "Ushahidi", "languages": ["php"], "chunks": 5, "default": True},
                                 {"name": "self", "label": "hub", "hidden": True}]},
    })

    impact = call(hub, "hub_impact", {"file": "x.php", "start_line": "12"})["result"]["content"][0]["text"]
    outline = call(hub, "hub_concept", {})["result"]["content"][0]["text"]
    detail = call(hub, "hub_concept", {"concept_id": "data sources"})["result"]["content"][0]["text"]
    sourcegraph = call(hub, "hub_sourcegraph", {"query": "twilio", "k": 0})["result"]["content"][0]["text"]
    repos = call(hub, "hub_repos", {})["result"]["content"][0]["text"]

    assert "risk HIGH" in impact and "POST /v5/posts" in impact
    assert hub.calls[0]["params"]["start_line"] == 12
    assert "- reports: Reports" in outline and "  - fields: Fields" in outline
    assert "Where reports come from." in detail and "- Twilio.php" in detail
    assert "T.php:3-9" in sourcegraph and hub.calls[3]["params"]["k"] == 8
    assert "ushahidi: Ushahidi" in repos and "self" not in repos


def test_hub_errors_come_back_as_tool_errors_not_protocol_errors():
    reply = call(FakeHub(error="Could not reach the hub"), "hub_search", {"query": "x"})

    assert reply["result"]["isError"] is True
    assert "Could not reach the hub" in reply["result"]["content"][0]["text"]


def test_bad_argument_types_are_tool_errors():
    reply = call(FakeHub({"/api/impact": {}}), "hub_impact", {"file": "x.php", "start_line": "line ten"})

    assert reply["result"]["isError"] is True and "Invalid arguments" in reply["result"]["content"][0]["text"]


def test_default_repo_comes_from_the_environment_setting():
    hub = FakeHub({"/api/search": SEARCH_REPLY})
    hub.default_repo = "tasking_manager"

    call(hub, "hub_search", {"query": "lock a task"})

    assert hub.calls[0]["params"]["repo"] == "tasking_manager"


# ---- HTTP details -------------------------------------------------------------------------------

@pytest.mark.parametrize("raw, expected", [
    ("http://hub:8080", "http://hub:8080"), ("", "default"), ("$HUB_URL", "default"),
    ("${env:HUB_URL}", "default"), ("  ", "default"),
])
def test_setting_ignores_unexpanded_placeholders(monkeypatch, raw, expected):
    monkeypatch.setenv("HUB_URL", raw)

    assert hub_mcp.setting("HUB_URL", "default") == expected


def test_client_reads_its_settings_and_sends_the_access_code(monkeypatch):
    monkeypatch.setenv("HUB_URL", "http://hub.example:9000/")
    monkeypatch.setenv("HUB_TOKEN", "secret-code")
    sent = {}

    class Reply(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

    def fake_urlopen(request, timeout):
        sent.update(url=request.full_url, token=request.get_header("X-hub-token"), timeout=timeout)
        return Reply(b'{"status": "ok"}')

    monkeypatch.setattr(hub_mcp.urllib.request, "urlopen", fake_urlopen)

    client = hub_mcp.HubClient()
    assert client.request("/api/search", {"q": "a b", "repo": None}) == {"status": "ok"}
    assert sent == {"url": "http://hub.example:9000/api/search?q=a+b", "token": "secret-code", "timeout": 60}


@pytest.mark.parametrize("code, body, hint", [
    (401, b'{"error": "An access token is required"}', "HUB_TOKEN"),
    (429, b'{"error": "Too many requests"}', "Try again in 7 s"),
    (404, b'{"detail": "Not Found"}', "may not offer"),
    (502, b"not json", "HTTP 502"),
])
def test_http_errors_keep_the_server_message_and_say_what_to_do(code, body, hint):
    headers = {"Retry-After": "7"} if code == 429 else {}
    error = urllib.error.HTTPError("http://hub/api/x", code, "reason", headers, io.BytesIO(body))

    message = hub_mcp.http_error_message(error)

    assert f"HTTP {code}" in message and hint in message


def test_unreachable_hub_is_a_hub_error(monkeypatch):
    def refuse(request, timeout):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(hub_mcp.urllib.request, "urlopen", refuse)

    with pytest.raises(hub_mcp.HubError, match="Could not reach the hub at http://nowhere"):
        hub_mcp.HubClient(base_url="http://nowhere", token="").request("/healthz")


# ---- the page data and the project config files -------------------------------------------------

def test_describe_lists_tools_clients_and_commands():
    data = assistants.describe()

    assert [t["name"] for t in data["tools"]] == [t["name"] for t in hub_mcp.TOOLS]
    assert [t["name"] for t in data["tools"] if t["uses_ai"]] == ["hub_ask"]
    assert [c["id"] for c in data["clients"]] == ["claude-code", "cursor", "gemini-cli"]
    for client in data["clients"]:
        server = client["config"]["mcpServers"]["drih-hub"]
        assert server["command"] == "python3" and server["args"][-1].endswith("rag/hub_mcp.py")
        assert set(server["env"]) == {"HUB_URL", "HUB_TOKEN"}
        assert client["steps"]
    assert {c["name"] for c in data["commands"]} == {"/hub:search", "/hub:ask"}
    json.dumps(data)


@pytest.mark.skipif(not (ROOT / ".mcp.json").exists(), reason="repository root not available (Docker image has rag/ only)")
def test_project_config_files_match_the_page():
    for path, content in assistants.config_files().items():
        assert json.loads((ROOT / path).read_text()) == content, path
    for command in assistants.COMMANDS:
        assert (ROOT / command["file"]).exists(), command["file"]


def test_api_assistants_answers_without_database_or_llm():
    reply = TestClient(app_module.app).get("/api/assistants")

    assert reply.status_code == 200
    assert reply.json() == json.loads(json.dumps(assistants.describe()))


# ---- "Try it live" on the AI Assistants page -----------------------------------------------------

def test_try_tool_runs_the_mcp_handshake_and_the_call(monkeypatch):
    hub = FakeHub({"/api/search": SEARCH_REPLY})
    monkeypatch.setattr(hub_mcp, "HubClient", lambda **kwargs: hub)
    result = assistants.try_tool("hub_search", {"query": "twilio sms", "repo": "ushahidi"})
    methods = [ex["request"]["method"] for ex in result["exchanges"]]
    assert methods == ["initialize", "tools/list", "tools/call"]
    assert result["exchanges"][1]["response"]["result"]["tools"] == [t["name"] for t in hub_mcp.TOOLS]
    assert "TwilioController" in result["text"] and not result["is_error"]
    assert hub.calls[0]["path"] == "/api/search" and hub.calls[0]["params"]["repo"] == "ushahidi"


def test_try_tool_reports_a_hub_error_as_the_assistant_sees_it(monkeypatch):
    monkeypatch.setattr(hub_mcp, "HubClient", lambda **kwargs: FakeHub(error="Could not reach the hub"))
    result = assistants.try_tool("hub_repos", {})
    assert result["is_error"] and "Could not reach the hub" in result["text"]


def test_try_endpoint_checks_the_tool_and_the_token_for_hub_ask(monkeypatch):
    monkeypatch.setattr(hub_mcp, "HubClient", lambda **kwargs: FakeHub({"/api/repos": {"repos": []}}))
    client = TestClient(app_module.app)
    assert client.post("/api/assistants/try", json={"tool": "nope"}).status_code == 400
    ok = client.post("/api/assistants/try", json={"tool": "hub_repos", "arguments": {}})
    assert ok.status_code == 200 and len(ok.json()["exchanges"]) == 3
    app_module.configure_guard(token="secret-code")
    try:
        denied = client.post("/api/assistants/try", json={"tool": "hub_ask", "arguments": {"question": "q"}})
        assert denied.status_code == 401
    finally:
        app_module.configure_guard()


def test_describe_gives_the_page_each_tool_schema():
    tools = assistants.describe()["tools"]
    assert all(t["input_schema"] == next(x for x in hub_mcp.TOOLS if x["name"] == t["name"])["inputSchema"] for t in tools)
