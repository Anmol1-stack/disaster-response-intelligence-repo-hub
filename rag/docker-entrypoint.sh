#!/bin/sh
# Container start-up: make sure the vector database exists before
# serving. Only runs for the web server command, so one-off commands
# like "docker run <image> pytest" are not affected.
set -e

# The web server command: "uvicorn ..." (the image's CMD) or "python app.py"
# (how the dev VM's container runs it); one-off commands skip both steps below
case "$1 ${2:-}" in
    "uvicorn "*|"python app.py") SERVER=1 ;;
    *) SERVER=0 ;;
esac

# The Ushahidi checkout is needed even when the database already exists:
# the answers quote code lines read from it, and a database copied in by
# deploy/seed_database.sh arrives without it. A checkout of ours that was
# interrupted before its last step (.git but no HEAD) is started again; a
# non-empty folder without .git (a mounted copy) is left alone.
if [ "$SERVER" = 1 ] && ! git -C "$USHAHIDI_PATH" rev-parse -q --verify HEAD >/dev/null 2>&1 \
        && { [ -d "$USHAHIDI_PATH/.git" ] || [ -z "$(ls -A "$USHAHIDI_PATH" 2>/dev/null)" ]; }; then
    COMMIT=$(python -c "import config; print(config.USHAHIDI_COMMIT)")
    URL=$(python -c "import config; print(config.USHAHIDI_REPO_URL)")

    echo "Fetching Ushahidi $COMMIT into $USHAHIDI_PATH ..."
    rm -rf "$USHAHIDI_PATH/.git"
    git init -q "$USHAHIDI_PATH"
    git -C "$USHAHIDI_PATH" remote add origin "$URL"
    git -C "$USHAHIDI_PATH" fetch -q --depth 1 origin "$COMMIT"
    git -C "$USHAHIDI_PATH" checkout -q FETCH_HEAD
fi

if [ "$SERVER" = 1 ] && [ ! -f "$CHROMA_PATH/chroma.sqlite3" ]; then
    echo "Building vector database (first start only) ..."
    python ingestion.py
fi

exec "$@"
