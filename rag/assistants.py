"""
"AI Assistants" page (web and mobile): how Claude Code, Cursor and Gemini
CLI connect to the hub through its MCP server (hub_mcp.py), which tools they
get, and the project files that wire it up.

One source for three things: GET /api/assistants, the config files at the
repository root (.mcp.json, .cursor/mcp.json, .gemini/settings.json; a unit
test keeps them equal to config_files()) and the copy-paste snippets the page
shows. The files are not read at request time because the Docker image only
contains rag/.
"""

import hub_mcp

SERVER_KEY = hub_mcp.SERVER_NAME
SCRIPT = "rag/hub_mcp.py"
LOCAL_URL = hub_mcp.DEFAULT_URL

# Each client expands environment variables with its own syntax; hub_mcp.setting()
# also ignores a placeholder a client left unexpanded
CLIENTS = [
    {
        "id": "claude-code",
        "name": "Claude Code",
        "icon": "ph-terminal-window",
        "file": ".mcp.json",
        "server": {
            "type": "stdio",
            "command": "python3",
            "args": [SCRIPT],
            "env": {"HUB_URL": "${HUB_URL:-" + LOCAL_URL + "}", "HUB_TOKEN": "${HUB_TOKEN:-}"},
        },
        "steps": [
            "Start Claude Code in the project folder (the terminal `claude`, or the VS Code extension).",
            "Approve the project MCP server \"drih-hub\" when Claude Code asks (or run /mcp).",
            "Ask, for example: \"Use the hub to find where an incoming Twilio SMS is handled.\"",
        ],
        "manual": f"claude mcp add --scope project {SERVER_KEY} -- python3 {SCRIPT}",
    },
    {
        "id": "cursor",
        "name": "Cursor",
        "icon": "ph-cursor-click",
        "file": ".cursor/mcp.json",
        # A relative path: Cursor starts project servers in the project folder, and its agent CLI does not
        # expand ${workspaceFolder} (checked with cursor-agent 2026.10.22 on 2026-11-02)
        "server": {
            "command": "python3",
            "args": [SCRIPT],
            "env": {"HUB_URL": LOCAL_URL, "HUB_TOKEN": "${env:HUB_TOKEN}"},
        },
        "steps": [
            "Open the project folder in Cursor.",
            "Settings → MCP: switch on \"drih-hub\" (a green dot means it is connected).",
            "In Agent chat ask, for example: \"Which API endpoint updates a post? Use the hub.\"",
        ],
        "manual": "Cursor's command-line agent works the same way: `cursor-agent mcp enable drih-hub`, then "
                  "`cursor-agent mcp list-tools drih-hub`. If Cursor cannot find the script, put the project's full "
                  "path in args.",
    },
    {
        "id": "gemini-cli",
        "name": "Gemini CLI",
        "icon": "ph-sparkle",
        "file": ".gemini/settings.json",
        "server": {
            "command": "python3",
            "args": [SCRIPT],
            "env": {"HUB_URL": LOCAL_URL, "HUB_TOKEN": "$HUB_TOKEN"},
        },
        "steps": [
            "Run `gemini` in the project folder and trust the folder when asked (project settings load only then).",
            "Type /mcp to see \"drih-hub\" and its tools.",
            "Or use the two project commands: /hub:search <text> (no AI keys) and /hub:ask <question>.",
        ],
        "manual": "The commands live in .gemini/commands/hub/search.toml and ask.toml.",
    },
]

COMMANDS = [
    {"client": "gemini-cli", "name": "/hub:search", "file": ".gemini/commands/hub/search.toml",
     "description": "Instant code search through the hub (GET /api/search): no AI keys."},
    {"client": "gemini-cli", "name": "/hub:ask", "file": ".gemini/commands/hub/ask.toml",
     "description": "A grounded answer from the hub (POST /api/ask): spends Groq tokens."},
]


def config_files():
    """{repository-root path: JSON content} for every client's project config."""

    return {client["file"]: {"mcpServers": {SERVER_KEY: client["server"]}} for client in CLIENTS}


def describe():
    """Everything the AI Assistants page shows, for GET /api/assistants."""

    return {
        "server": {
            "name": SERVER_KEY,
            "version": hub_mcp.SERVER_VERSION,
            "script": SCRIPT,
            "transport": "stdio",
            "protocol_versions": list(hub_mcp.PROTOCOL_VERSIONS),
            "default_url": LOCAL_URL,
            "env": [
                {"name": "HUB_URL", "description": f"Address of the hub (default {LOCAL_URL})."},
                {"name": "HUB_TOKEN", "description": "The access code, only when the hub asks for one (the live site)."},
                {"name": "HUB_REPO", "description": "Code base used when a request names none (default: Ushahidi)."},
            ],
            "check": f"python3 {SCRIPT} --check",
        },
        "tools": [{"name": t["name"], "title": t["title"], "description": t["description"], "uses_ai": t["uses_ai"],
                   "parameters": sorted(t["inputSchema"].get("properties", {}))} for t in hub_mcp.TOOLS],
        "clients": [{**{key: client[key] for key in ("id", "name", "icon", "file", "steps", "manual")},
                     "config": {"mcpServers": {SERVER_KEY: client["server"]}}} for client in CLIENTS],
        "commands": COMMANDS,
    }
