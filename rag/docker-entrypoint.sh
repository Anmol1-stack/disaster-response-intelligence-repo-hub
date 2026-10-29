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

# The source checkouts are needed even when the database already exists:
# the answers quote code lines read from them, and a database copied in by
# deploy/seed_database.sh arrives without them. Every repository with a
# pinned commit is fetched (config.clone_targets(): Ushahidi at
# $USHAHIDI_PATH, the Tasking Manager at /data/tasking-manager, ...). A
# checkout of ours that was interrupted before its last step (.git but no
# HEAD) is started again; a non-empty folder without .git (a mounted copy)
# is left alone.
if [ "$SERVER" = 1 ]; then
    python -c "import config; print('\n'.join(' '.join(t) for t in config.clone_targets()))" | while read -r NAME TARGET URL COMMIT; do
        [ -n "$TARGET" ] || continue
        if ! git -C "$TARGET" rev-parse -q --verify HEAD >/dev/null 2>&1 \
                && { [ -d "$TARGET/.git" ] || [ -z "$(ls -A "$TARGET" 2>/dev/null)" ]; }; then
            echo "Fetching $NAME $COMMIT into $TARGET ..."
            rm -rf "$TARGET/.git"
            git init -q "$TARGET"
            git -C "$TARGET" remote add origin "$URL"
            git -C "$TARGET" fetch -q --depth 1 origin "$COMMIT"
            git -C "$TARGET" checkout -q FETCH_HEAD
        fi
    done
fi

if [ "$SERVER" = 1 ] && [ ! -f "$CHROMA_PATH/chroma.sqlite3" ]; then
    echo "Building vector database (first start only) ..."
    python ingestion.py
fi

exec "$@"
