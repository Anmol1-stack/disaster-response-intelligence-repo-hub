"""
Backfill the "repo" / "commit" metadata on legacy chunks.

The collection built before 2026-10-21 (ids "0".."5697", 35 min of
embedding) has no "repo" key, and a Chroma where-filter can never match
a missing key, so no repo filter works until every row carries one.
This tool sets repo="ushahidi" (config.LEGACY_REPO: those rows are all
Ushahidi chunks, whatever DEFAULT_REPO says) and commit=the pinned
Ushahidi SHA on every row that lacks "repo", with
collection.update(ids, metadatas) in batches of 500 - metadata only, the
embeddings are untouched. Running it again changes nothing.

Retriever.connect() and ingestion.ingest_repo() call tag_legacy_rows()
themselves (since 2026-10-22), so a legacy database works without this
command; it stays for inspection (--dry-run) and manual runs.

    python tools/tag_repo.py            # tag
    python tools/tag_repo.py --dry-run  # count only
"""

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402


BATCH_SIZE = 500


# ============================================================
# 1. Backfill
# ============================================================

def untagged_rows(collection):
    """(ids, metadatas) of every chunk without a "repo" key."""

    rows = collection.get(include=["metadatas"])

    ids, metadatas = [], []

    for chunk_id, metadata in zip(rows["ids"], rows["metadatas"], strict=True):

        if not (metadata or {}).get("repo"):

            ids.append(chunk_id)

            metadatas.append(dict(metadata or {}))

    return ids, metadatas


def tag_legacy_rows(collection, repo=None, commit=None, dry_run=False, batch_size=BATCH_SIZE, progress=print):
    """
    Stamp repo + commit on untagged rows. Returns
    {"total", "untagged_before", "updated", "untagged_after"}.
    The check afterwards (a second metadata pass) only runs when
    something was written, so the call is cheap on a tagged collection.
    """

    repo = repo or config.LEGACY_REPO

    commit = commit or config.USHAHIDI_COMMIT

    total = collection.count()

    ids, metadatas = untagged_rows(collection)

    progress(f"Chunks: {total}; without 'repo': {len(ids)}")

    updated = 0

    if not dry_run:

        for start in range(0, len(ids), batch_size):

            batch_ids = ids[start:start + batch_size]

            batch_metadata = [
                {**metadata, "repo": repo, "commit": commit}
                for metadata in metadatas[start:start + batch_size]
            ]

            collection.update(ids=batch_ids, metadatas=batch_metadata)

            updated += len(batch_ids)

            progress(f"  tagged {updated}/{len(ids)}")

    remaining = len(untagged_rows(collection)[0]) if updated else len(ids)

    progress(f"Without 'repo' afterwards: {remaining}" + (" (dry run, nothing written)" if dry_run else ""))

    return {"total": total, "untagged_before": len(ids), "updated": updated, "untagged_after": remaining}


# ============================================================
# 2. Command Line
# ============================================================

def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--repo", default=config.LEGACY_REPO, help="repo name to stamp (default: %(default)s)")

    parser.add_argument("--commit", default=config.USHAHIDI_COMMIT, help="commit SHA to stamp (default: pinned Ushahidi)")

    parser.add_argument("--dry-run", action="store_true", help="only count, write nothing")

    args = parser.parse_args(argv)

    import chromadb

    client = chromadb.PersistentClient(path=str(config.CHROMA_PATH))

    collection = client.get_collection(name=config.COLLECTION_NAME)

    result = tag_legacy_rows(collection, repo=args.repo, commit=args.commit, dry_run=args.dry_run)

    print(result)

    return result


if __name__ == "__main__":

    main()
