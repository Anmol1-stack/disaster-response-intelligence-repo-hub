"""
Quick sanity check of the vector database: size, settings, per-repo
and per-type counts, one sample chunk.

    python check_db.py                 # first chunk as the sample
    python check_db.py --id self:12    # a specific chunk id
"""

import argparse
import collections

import config


# ============================================================
# 1. Summary
# ============================================================

def summarize_collection(collection):
    """Counts per repo and per type, from one metadata pass."""

    metadatas = collection.get(include=["metadatas"])["metadatas"]

    by_repo = collections.Counter((m or {}).get("repo") or "(untagged)" for m in metadatas)

    by_type = collections.Counter((m or {}).get("type", "?") for m in metadatas)

    commits = {}

    for metadata in metadatas:

        metadata = metadata or {}

        if metadata.get("repo") and metadata.get("repo") not in commits:

            commits[metadata["repo"]] = metadata.get("commit", "")

    return {
        "chunks": len(metadatas),
        "by_repo": dict(by_repo),
        "by_type": dict(by_type),
        "commits": commits,
    }


# ============================================================
# 2. Command Line
# ============================================================

def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--id", help="chunk id to print (default: the first stored chunk)")

    args = parser.parse_args(argv)

    import chromadb

    client = chromadb.PersistentClient(path=str(config.CHROMA_PATH))

    collection = client.get_collection(name=config.COLLECTION_NAME)

    print("Database path:", config.CHROMA_PATH)
    print("Collection:", collection.name)
    print("Settings:", collection.metadata)
    print("Chunks stored:", collection.count())

    summary = summarize_collection(collection)

    print("Chunks by repo:", summary["by_repo"])
    print("Commits by repo:", summary["commits"])
    print("Chunks by type:", summary["by_type"])

    if args.id:

        result = collection.get(ids=[args.id], include=["documents", "metadatas"])

    else:

        result = collection.get(limit=1, include=["documents", "metadatas"])

    if not result["ids"]:

        print(f"\nNo chunk with id {args.id!r}")

        return summary

    metadata = result["metadatas"][0]

    print("\nSample chunk ID:", result["ids"][0])
    print("Repo:", metadata.get("repo", "(untagged)"), "commit", metadata.get("commit", ""))
    print("Source:", metadata["source"])
    print("Lines:", metadata["start_line"], "-", metadata["end_line"])
    print("\nCode:")
    print(result["documents"][0])

    return summary


if __name__ == "__main__":

    main()
