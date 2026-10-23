#!/usr/bin/env bash
# Deploy the RAG assistant on a fresh Ubuntu 22.04/24.04 machine
# (AWS EC2, any cloud VM, or a local VM). Works both as EC2 "user data"
# and when run by hand over SSH. Run it from a clone of the repository
# (the repository is private, so the raw.githubusercontent.com one-liner
# only works if it is made public):
#
#   sudo -i
#   read -rs GROQ_API_KEYS && export GROQ_API_KEYS        # typed, not echoed, not in the shell history
#   export HUB_ACCESS_TOKEN=$(openssl rand -hex 32)       # needed by everyone who uses the LLM features
#   bash deploy/install_on_ubuntu.sh
#
# Environment (all optional). Values given here are written to $APP_DIR/.env
# (root-only); values not given keep what .env already has.
#   GROQ_API_KEY       Groq key; without one the service runs in search-only mode
#   GROQ_API_KEYS      several keys, comma-separated, tried in order (overrides GROQ_API_KEY)
#   OLLAMA_MODEL       local fallback model served by Ollama on this host
#   HUB_ACCESS_TOKEN   shared access token for the LLM endpoints (letters, digits, - _ . ~ + / =;
#                      e.g. `openssl rand -hex 32`); strongly recommended on any reachable machine
#   HUB_ACCESS_SCOPE   "api" to require the token on every /api/* endpoint (default: llm endpoints)
#   LLM_RATE_LIMIT     LLM requests per client IP, e.g. 20/minute (the app's default)
#   LLM_MAX_CONCURRENT LLM requests running at once (default 4)
#   BIND_ADDRESS       127.0.0.1 publishes the port on this machine only (TLS reverse proxy in front)
#   FORWARDED_ALLOW_IPS  with that proxy: whose X-Forwarded-For the app trusts (the proxy's address; * only behind a proxy that replaces X-Forwarded-For, see deploy/README.md)
#   IDLE_SHUTDOWN_MINUTES  power the machine off after this many minutes without anyone using the
#                      site (no /api/ request); on EC2 a power-off is a stop, so compute stops
#                      costing money. 0 or unset = never. deploy/aws-cloudformation.yml sets 60.
#   REPO_URL           git repository to deploy (default: the project repo over HTTPS).
#                      Never put a token in it (https://user:token@...): it would be stored in
#                      .git/config. Use GIT_TOKEN_FILE, or a deploy key with an SSH URL.
#   GIT_TOKEN_FILE     root-only file (chmod 600) holding a read-only GitHub token; git reads it
#                      through GIT_ASKPASS, so it never appears in .git/config or the process list
#   REPO_REF           branch or tag to deploy (default: main)
#   APP_DIR            install directory (default: /opt/disaster-response-rag)
#   PORT               public port (default: 8000)
set -euo pipefail

REPO_URL=${REPO_URL:-https://github.com/Anmol1-stack/disaster-response-intelligence-repo-hub.git}
REPO_REF=${REPO_REF:-main}
APP_DIR=${APP_DIR:-/opt/disaster-response-rag}
PORT_GIVEN=${PORT:-}
PORT=${PORT:-8000}

log() { echo "[deploy] $*"; }

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root (sudo)."; exit 1
fi

# ---- Docker -----------------------------------------------------------
if ! command -v docker >/dev/null 2>&1; then
    log "installing Docker"
    apt-get update -qq
    apt-get install -y -qq ca-certificates curl git
    install -m 0755 -d /etc/apt/keyrings
    curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
    chmod a+r /etc/apt/keyrings/docker.asc
    . /etc/os-release
    echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu ${VERSION_CODENAME} stable" \
        > /etc/apt/sources.list.d/docker.list
    apt-get update -qq
    apt-get install -y -qq docker-ce docker-ce-cli containerd.io docker-compose-plugin
    systemctl enable --now docker
fi

# ---- Git credentials (private repository) ---------------------------------
case "$REPO_URL" in
    https://*:*@*|http://*:*@*)
        log "WARNING: REPO_URL contains credentials; git stores them in $APP_DIR/.git/config."
        log "         Use GIT_TOKEN_FILE or a read-only deploy key instead (deploy/README.md)." ;;
esac

if [ -n "${GIT_TOKEN_FILE:-}" ]; then
    if [ ! -r "$GIT_TOKEN_FILE" ]; then
        echo "GIT_TOKEN_FILE=$GIT_TOKEN_FILE is not a readable file."; exit 1
    fi
    if [ -n "$(find "$GIT_TOKEN_FILE" -perm /077)" ]; then
        echo "GIT_TOKEN_FILE=$GIT_TOKEN_FILE is readable by other users: chmod 600 it first."; exit 1
    fi
    # git asks this helper for the user name and the password; the token
    # stays in its file and is never written to .git/config or a command line
    ASKPASS=$(mktemp)
    trap 'rm -f "$ASKPASS"' EXIT
    cat > "$ASKPASS" <<'HELPER'
#!/bin/sh
case "$1" in
    Username*) echo x-access-token ;;
    *) tr -d '\r\n' < "$GIT_TOKEN_FILE" ;;
esac
HELPER
    chmod 700 "$ASKPASS"
    export GIT_ASKPASS="$ASKPASS" GIT_TERMINAL_PROMPT=0 GIT_TOKEN_FILE
fi

# ---- Code ---------------------------------------------------------------
if [ -d "$APP_DIR/.git" ]; then
    log "updating $APP_DIR"
    if git -C "$APP_DIR" remote get-url origin | grep -Eq '^https?://[^/]*:[^/]*@'; then
        log "WARNING: the origin URL in $APP_DIR/.git/config contains credentials; replace it with"
        log "         git -C $APP_DIR remote set-url origin <URL without credentials>, then use GIT_TOKEN_FILE."
    fi
    git -C "$APP_DIR" fetch -q origin "$REPO_REF"
    git -C "$APP_DIR" checkout -q FETCH_HEAD
else
    log "cloning $REPO_URL ($REPO_REF) into $APP_DIR"
    git clone -q --branch "$REPO_REF" --depth 1 "$REPO_URL" "$APP_DIR"
fi

# ---- Settings and secrets (.env, root-only) --------------------------------
ENV_FILE="$APP_DIR/.env"
umask 077
touch "$ENV_FILE"
chmod 600 "$ENV_FILE"

# set_env KEY VALUE: replace KEY's line in .env, or add it; other lines stay
set_env() {
    local tmp
    tmp=$(mktemp "$APP_DIR/.env.XXXXXX")
    grep -v "^$1=" "$ENV_FILE" > "$tmp" || true
    printf '%s=%s\n' "$1" "$2" >> "$tmp"
    mv "$tmp" "$ENV_FILE"
}

if [ -n "${GROQ_API_KEYS:-}" ] || [ -n "${GROQ_API_KEY:-}" ]; then
    KEYS=${GROQ_API_KEYS:-$GROQ_API_KEY}
    set_env GROQ_API_KEYS "$KEYS"           # tried in order per request
    set_env GROQ_API_KEY "${KEYS%%,*}"      # first key, for tools that read one
    log "Groq key(s) written to $ENV_FILE"
elif ! grep -q '^GROQ_API_KEYS\?=.' "$ENV_FILE"; then
    log "no GROQ_API_KEY given: service will run in search-only mode (edit $ENV_FILE later)"
fi

if [ -n "${HUB_ACCESS_TOKEN:-}" ]; then
    case "$HUB_ACCESS_TOKEN" in
        *[!A-Za-z0-9._~+/=-]*)
            echo "HUB_ACCESS_TOKEN may only contain letters, digits and - _ . ~ + / = (try: openssl rand -hex 32)."; exit 1 ;;
    esac
    set_env HUB_ACCESS_TOKEN "$HUB_ACCESS_TOKEN"
    log "access token written to $ENV_FILE (the web page asks for it once per browser)"
fi

for name in OLLAMA_MODEL HUB_ACCESS_SCOPE LLM_RATE_LIMIT LLM_MAX_CONCURRENT BIND_ADDRESS FORWARDED_ALLOW_IPS IDLE_SHUTDOWN_MINUTES; do
    if [ -n "${!name:-}" ]; then
        set_env "$name" "${!name}"
    fi
done
# an update run without PORT keeps the port chosen at the first install
if [ -n "$PORT_GIVEN" ] || ! grep -q '^PORT=' "$ENV_FILE"; then
    set_env PORT "$PORT"
fi
PORT=$(sed -n 's/^PORT=//p' "$ENV_FILE" | tail -n 1)

if ! grep -q '^HUB_ACCESS_TOKEN=.' "$ENV_FILE"; then
    log "WARNING: no HUB_ACCESS_TOKEN: anyone who can reach port $PORT can spend the Groq keys"
    log "         (up to LLM_RATE_LIMIT per address). Set one before opening the port: deploy/README.md."
fi

# ---- Run -----------------------------------------------------------------
log "building and starting (first start builds the vector DB, 20-40 min)"
cd "$APP_DIR"
docker compose up -d --build

# ---- Idle shutdown (optional) ------------------------------------------------
IDLE=$(sed -n 's/^IDLE_SHUTDOWN_MINUTES=//p' "$ENV_FILE" | tail -n 1)
case "$IDLE" in ''|0) IDLE= ;; *[!0-9]*) echo "IDLE_SHUTDOWN_MINUTES must be a number of minutes."; exit 1 ;; esac
if [ -n "$IDLE" ]; then
    log "idle shutdown: power off after $IDLE minutes without a request to /api/"
    cat > /usr/local/sbin/drih-idle-shutdown <<'CHECK'
#!/bin/sh
# drih-idle-shutdown MINUTES APP_DIR - written by deploy/install_on_ubuntu.sh.
# Powers the machine off when nobody used the site for MINUTES: no /api/
# request in the app's access log (the page calls /api/* as soon as a person
# opens it; health checks and bots that do not run the page are ignored).
# On EC2 a power-off is a stop. DRY_RUN=1 only prints the decision.
IDLE=$1; APP_DIR=$2
up=$(cut -d. -f1 /proc/uptime)
if [ "$up" -lt $((IDLE * 60)) ]; then echo "up ${up}s < ${IDLE} min: keep running"; exit 0; fi
used=$(docker compose -f "$APP_DIR/docker-compose.yml" logs --since "${IDLE}m" rag 2>/dev/null | grep -cE '"(GET|POST) /api/')
if [ "$used" -gt 0 ]; then echo "$used /api/ requests in the last $IDLE min: keep running"; exit 0; fi
if [ "${DRY_RUN:-0}" = 1 ]; then echo "idle for $IDLE min: would power off"; exit 0; fi
logger -t drih-idle "no /api/ request for $IDLE minutes: powering off"
systemctl poweroff
CHECK
    chmod 755 /usr/local/sbin/drih-idle-shutdown
    printf '[Unit]\nDescription=Power off when the hub has been idle\n[Service]\nType=oneshot\nExecStart=/usr/local/sbin/drih-idle-shutdown %s %s\n' \
        "$IDLE" "$APP_DIR" > /etc/systemd/system/drih-idle-shutdown.service
    printf '[Unit]\nDescription=Check every 5 minutes whether the hub is idle\n[Timer]\nOnBootSec=10min\nOnUnitActiveSec=5min\n[Install]\nWantedBy=timers.target\n' \
        > /etc/systemd/system/drih-idle-shutdown.timer
    systemctl daemon-reload
    systemctl enable --now drih-idle-shutdown.timer
elif [ -f /etc/systemd/system/drih-idle-shutdown.timer ]; then
    systemctl disable --now drih-idle-shutdown.timer
    rm -f /etc/systemd/system/drih-idle-shutdown.timer /etc/systemd/system/drih-idle-shutdown.service /usr/local/sbin/drih-idle-shutdown
    systemctl daemon-reload
    log "idle shutdown removed"
fi

cat <<EOF

[deploy] started. Check progress with:
    docker compose -f $APP_DIR/docker-compose.yml logs -f
    curl http://localhost:$PORT/healthz      -> {"database_ready": true} when ready
Open http://<this-machine-ip>:$PORT (open port $PORT in the firewall / security group, for your
own address only; anything public needs a TLS reverse proxy in front: deploy/README.md).
EOF
