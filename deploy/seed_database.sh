#!/usr/bin/env bash
# Copy this machine's vector database to a deployed server instead of
# rebuilding it there (about an hour on 2 vCPU). The server must have
# finished its install (/var/log/rag-install.log ends with "[deploy] done"
# or the container is running). Same ChromaDB version on both sides (same
# requirements.txt), so the files are compatible across x86 and ARM.
#
#   deploy/seed_database.sh <server-ip> [ssh-key.pem]
#
# Run from the repository root. The Ushahidi checkout is fetched by the
# container itself (rag/docker-entrypoint.sh).
#
# MODELS_SRC=<folder> also uploads the local embedding models the database
# was built with (e.g. MODELS_SRC=~/drih-cache/models for bge-ushahidi-ft):
# a collection that records "models/<name>" as its embedding model loads it
# from /data/models/<name> (config.embedding_model_path).
set -euo pipefail

HOST=${1:?usage: $0 <server-ip> [ssh-key.pem]}
KEY=${2:-$HOME/.ssh/drih-aws.pem}
SRC=${CHROMA_SRC:-rag/chroma_db}
APP_DIR=${APP_DIR:-/opt/disaster-response-rag}
SSH=(ssh -i "$KEY" -o StrictHostKeyChecking=accept-new "ubuntu@$HOST")

[ -f "$SRC/chroma.sqlite3" ] || { echo "no database at $SRC"; exit 1; }

echo "[seed] uploading $SRC ($(du -sh "$SRC" | cut -f1))"
tar -C "$(dirname "$SRC")" -czf - "$(basename "$SRC")" | "${SSH[@]}" "cat > /tmp/chroma_db.tgz"

MODELS=0
if [ -n "${MODELS_SRC:-}" ]; then
    [ -d "$MODELS_SRC" ] || { echo "MODELS_SRC=$MODELS_SRC is not a folder"; exit 1; }
    echo "[seed] uploading the embedding models in $MODELS_SRC ($(du -sh "$MODELS_SRC" | cut -f1))"
    tar -C "$MODELS_SRC" -czf - . | "${SSH[@]}" "cat > /tmp/models.tgz"
    MODELS=1
fi

echo "[seed] replacing the server's database"
"${SSH[@]}" sudo bash -s -- "$APP_DIR" "$MODELS" <<'REMOTE'
set -euo pipefail
cd "$1"
docker compose stop rag
# -T and </dev/null: this script itself arrives on stdin, which docker would otherwise swallow
docker compose run -T --rm --no-deps --entrypoint "" -u root -v /tmp/chroma_db.tgz:/seed.tgz:ro rag \
    sh -c 'rm -rf /data/chroma_db && tar -xzf /seed.tgz -C /data && chown -R app:app /data/chroma_db' </dev/null
rm -f /tmp/chroma_db.tgz
if [ "$2" = 1 ]; then
    docker compose run -T --rm --no-deps --entrypoint "" -u root -v /tmp/models.tgz:/models.tgz:ro rag \
        sh -c 'mkdir -p /data/models && tar -xzf /models.tgz -C /data/models && chown -R app:app /data/models' </dev/null
    rm -f /tmp/models.tgz
    echo "[seed] models installed in /data/models"
fi
docker compose start rag
for _ in $(seq 1 60); do
    if curl -s "localhost:$(sed -n 's/^PORT=//p' .env | tail -n 1)/healthz" | grep -q '"database_ready": *true'; then
        echo "[seed] database ready"; exit 0
    fi
    sleep 5
done
echo "[seed] the app did not report database_ready within 5 minutes: docker compose logs rag"; exit 1
REMOTE
