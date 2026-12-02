#!/bin/bash
# Update a running server to the latest main, run ON the server as root:
#
#   ssh -i ~/.ssh/drih-aws.pem ubuntu@<server> 'sudo -n bash -s' < deploy/update_server.sh
#
# The old container keeps serving while the new image builds; a smoke test of
# the new image runs before the switch. Page switches (optional, written to
# .env): UI_REPO_PICKER=1 shows the code-base picker, UI_HIDDEN_FEATURES=none
# shows every tab - pass them as `sudo -n env UI_REPO_PICKER=1 ... bash -s`.
# Prints no secrets: of .env only the page-switch lines are shown.
# Then copy this machine's vector database with deploy/seed_database.sh when
# the server's index lacks repositories.
set -euo pipefail
APP=${APP_DIR:-/opt/disaster-response-rag}
cd "$APP"

echo "== before"
git -c safe.directory="$APP" log --oneline -1
df -h / | tail -1
docker ps --format '{{.Names}} {{.Status}} {{.Image}}'

echo "== update"
git -c safe.directory="$APP" fetch -q origin main
git -c safe.directory="$APP" checkout -q FETCH_HEAD
git -c safe.directory="$APP" log --oneline -1

echo "== page switches in .env"
for name in UI_REPO_PICKER UI_HIDDEN_FEATURES; do
    value=${!name:-}
    [ -n "$value" ] || continue
    if grep -q "^$name=" .env; then sed -i "s|^$name=.*|$name=$value|" .env; else printf '%s=%s\n' "$name" "$value" >> .env; fi
done
grep -E '^UI_(REPO_PICKER|HIDDEN_FEATURES)=' .env || echo "(none set: picker off, the default tabs hidden)"

echo "== build (the old container keeps serving)"
docker compose build 2>&1 | tail -2

echo "== smoke test of the new image"
docker run --rm --entrypoint "" disaster-response-rag python -c \
    "import app, assistants, hub_mcp, config; print('ok:', len(assistants.describe()['tools']), 'MCP tools,', len(config.REPOS), 'repositories configured')"

echo "== switch over"
docker compose up -d 2>&1 | tail -3
for i in $(seq 1 120); do
    if docker compose exec -T rag python -c "import urllib.request; urllib.request.urlopen('http://localhost:8000/healthz', timeout=5)" >/dev/null 2>&1; then
        echo "healthy after about $((i * 5)) s"; break
    fi
    sleep 5
done

echo "== checkouts the entrypoint fetched"
docker compose exec -T rag sh -c 'for d in ushahidi tasking-manager drone-tm field-tm; do printf "%-16s %s\n" $d "$(git -c safe.directory=/data/$d -C /data/$d rev-parse --short HEAD 2>&1 | tail -1)"; done'

docker image prune -f >/dev/null 2>&1 || true
# old build layers filled the 19 GB disk on 2026-12-02 (a build failed with "no space left on device")
docker builder prune -af >/dev/null 2>&1 || true
echo "== done"
df -h / | tail -1
docker ps --format '{{.Names}} {{.Status}}'
