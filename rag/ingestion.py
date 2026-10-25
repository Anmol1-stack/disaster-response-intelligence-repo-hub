"""
Build or extend the vector database.

    python ingestion.py                    # every repo in config.REPOS whose path exists
    python ingestion.py --all              # the same, said explicitly
    python ingestion.py --repo self        # add/replace ONE repository (minutes)
    python ingestion.py --repo a --repo b  # several
    python ingestion.py --rebuild          # delete the collection and start over (35 min)

One ChromaDB collection holds every repository; each chunk carries a
"repo" metadata key and the id "<repo>:<n>". Re-ingesting a repository
first deletes its own rows (delete(where={"repo": name})) and then adds
the new ones, so the other repositories are never touched and running
the same command twice leaves the same count. Rows of a collection built
before the key existed are tagged first (config.LEGACY_REPO), otherwise
the delete would miss them and the same chunks would be stored twice.
The full rebuild (the old behaviour, 35 min for Ushahidi on this VM) is
only done on an explicit --rebuild.
"""

import argparse
import subprocess
import sys

import config
from chunking import build_embedding_text, build_metadata, collect_chunks
from tools.tag_repo import tag_legacy_rows


BATCH_SIZE = 500


# ============================================================
# 1. Repository Helpers
# ============================================================

def resolve_commit(repo):
    """
    The commit recorded on every chunk: the pinned SHA from config, or
    for "HEAD" the short SHA of the checked-out working tree (git).
    "unknown" when git or the .git folder is not available (for example
    inside the Docker image, which only carries rag/).
    """

    commit = str(repo.get("commit") or "")

    if commit != "HEAD":

        return commit

    try:

        return subprocess.run(
            ["git", "-C", str(repo["path"]), "rev-parse", "--short", "HEAD"],
            capture_output=True, text=True, check=True, timeout=20,
        ).stdout.strip() or "unknown"

    except (OSError, subprocess.SubprocessError):

        return "unknown"


def collect_repo_chunks(name, repo, commit):
    """Chunks of one configured repository, stamped with repo + commit."""

    code_files, doc_files, chunks = collect_chunks(
        repo["path"],
        repo["include_dirs"],
        repo["doc_dirs"],
        languages=tuple(repo.get("languages") or ("php", "markdown")),
        exclude_dirs=repo.get("exclude_dirs") or (),
        repo=name,
    )

    for chunk in chunks:

        chunk["repo"] = name

        chunk["commit"] = commit

    return code_files, doc_files, chunks


def collection_metadata():

    return {
        "hnsw:space": "cosine",
        "embedding_model": config.EMBEDDING_MODEL,
        "ushahidi_commit": config.USHAHIDI_COMMIT,
    }


def get_client():

    import chromadb

    return chromadb.PersistentClient(path=str(config.CHROMA_PATH))


def recorded_model(client):
    """The embedding model the existing collection was built with (its metadata), else config.EMBEDDING_MODEL."""

    try:

        return (client.get_collection(name=config.COLLECTION_NAME).metadata or {}).get("embedding_model") or config.EMBEDDING_MODEL

    except Exception:

        return config.EMBEDDING_MODEL


def get_model(name=None):

    # Heavy import kept here so the module can be imported (tests, API)
    # without loading torch.
    from sentence_transformers import SentenceTransformer

    return SentenceTransformer(config.embedding_model_path(name or config.EMBEDDING_MODEL))


def embed_chunks(model, chunks, show_progress_bar=True):

    return model.encode(
        [build_embedding_text(chunk) for chunk in chunks],
        batch_size=32,
        show_progress_bar=show_progress_bar,
        normalize_embeddings=True,
    )


def delete_repo_rows(collection, name):
    """
    Remove every chunk of one repository; a no-op when it has none (an
    empty result, not an exception). A failing lookup is NOT swallowed:
    skipping the delete would make the following add store the same
    "<repo>:<n>" ids again (an error at best, duplicates at worst), so
    the error stops the ingestion before anything is written.
    """

    existing = collection.get(where={"repo": name}, include=[])["ids"]

    for start in range(0, len(existing), BATCH_SIZE):

        collection.delete(ids=existing[start:start + BATCH_SIZE])

    return len(existing)


# ============================================================
# 2. Add or Replace one Repository
# ============================================================

def ingest_repo(name, client=None, model=None, progress=print):
    """
    Index one repository from config.REPOS into the shared collection,
    replacing its previous rows. Returns a summary dict:
    {"repo", "commit", "code_files", "doc_files", "chunks", "replaced",
    "legacy_tagged", "total"}.
    """

    repo = config.REPOS[name]

    if not repo["path"].is_dir():

        raise FileNotFoundError(f"Repository '{name}' not found at {repo['path']}")

    commit = resolve_commit(repo)

    code_files, doc_files, chunks = collect_repo_chunks(name, repo, commit)

    progress(f"[{name}] commit {commit}: {len(code_files)} code files, {len(doc_files)} markdown files, {len(chunks)} chunks")

    if not chunks:

        raise ValueError(f"Repository '{name}' produced no chunks (check include_dirs / doc_dirs)")

    if client is None:

        client = get_client()

    if model is None:

        progress("Loading embedding model...")

        # Rows added to an existing collection must use the model that built it
        model = get_model(recorded_model(client))

    progress(f"[{name}] creating embeddings...")

    embeddings = embed_chunks(model, chunks)

    collection = client.get_or_create_collection(name=config.COLLECTION_NAME, metadata=collection_metadata())

    # A collection built before 2026-10-21 has rows without "repo": a
    # where={"repo": name} delete never matches them, so re-ingesting
    # Ushahidi used to keep all 5,698 old rows and add 5,698 new ones
    legacy = tag_legacy_rows(collection, progress=lambda *_: None)

    if legacy["updated"]:

        progress(f"Tagged {legacy['updated']} legacy chunk(s) without a 'repo' key as repo={config.LEGACY_REPO!r}")

    replaced = delete_repo_rows(collection, name)

    for start in range(0, len(chunks), BATCH_SIZE):

        end = min(start + BATCH_SIZE, len(chunks))

        collection.add(
            ids=[f"{name}:{i}" for i in range(start, end)],
            embeddings=[list(map(float, vector)) for vector in embeddings[start:end]],
            documents=[chunk["content"] for chunk in chunks[start:end]],
            metadatas=[build_metadata(chunk) for chunk in chunks[start:end]],
        )

    summary = {
        "repo": name,
        "commit": commit,
        "code_files": len(code_files),
        "doc_files": len(doc_files),
        "chunks": len(chunks),
        "replaced": replaced,
        "legacy_tagged": legacy["updated"],
        "total": collection.count(),
    }

    progress(f"[{name}] stored {summary['chunks']} chunks (replaced {replaced}); collection now holds {summary['total']}")

    return summary


# ============================================================
# 3. Command Line
# ============================================================

def available_repos():
    """Names of the configured repositories whose path exists on disk."""

    return [name for name, repo in config.REPOS.items() if repo["path"].is_dir()]


def drop_collection(client):

    names = [c if isinstance(c, str) else c.name for c in client.list_collections()]

    if config.COLLECTION_NAME in names:

        client.delete_collection(config.COLLECTION_NAME)

        return True

    return False


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    scope = parser.add_mutually_exclusive_group()

    scope.add_argument("--repo", action="append", default=[], metavar="NAME",
                       help="add/replace this repository (repeatable); default: every configured repo that exists")

    scope.add_argument("--all", action="store_true", help="every repository in config.REPOS whose path exists (the default)")

    parser.add_argument("--rebuild", action="store_true",
                        help="delete the whole collection first (the old full rebuild; 35 min for Ushahidi)")

    args = parser.parse_args(argv)

    names = available_repos() if args.all or not args.repo else args.repo

    unknown = [name for name in names if name not in config.REPOS]

    if unknown:

        print(f"Unknown repository: {', '.join(unknown)} (configured: {', '.join(config.REPOS)})")

        sys.exit(2)

    if not names:

        print("No configured repository found on disk:")

        for name, repo in config.REPOS.items():

            print(f"  {name}: {repo['path']}")

        print("Clone Ushahidi first (pinned commit), or set USHAHIDI_PATH to its location:")
        print(f"  git clone {config.USHAHIDI_REPO_URL} {config.REPO_PATH}")
        print(f"  git -C {config.REPO_PATH} checkout {config.USHAHIDI_COMMIT}")

        sys.exit(1)

    if not args.repo:

        skipped = [name for name in config.REPOS if name not in names]

        if skipped:

            print(f"Not on disk, skipped: {', '.join(skipped)}")

    missing = [name for name in names if not config.REPOS[name]["path"].is_dir()]

    if missing:

        for name in missing:

            print(f"Repository '{name}' not found at {config.REPOS[name]['path']}")

        sys.exit(1)

    client = get_client()

    if args.rebuild:

        print("Rebuilding: dropping the existing collection" if drop_collection(client) else "Rebuilding: no existing collection")

    print("Loading embedding model...")

    # After --rebuild there is no collection: the default model; otherwise
    # the one the collection was built with (e.g. the fine-tuned model)
    model = get_model(recorded_model(client))

    summaries = [ingest_repo(name, client=client, model=model) for name in names]

    print("\n" + "-" * 50)
    print("INGESTION COMPLETE")
    print("-" * 50)

    for summary in summaries:

        print(f"{summary['repo']:<10} commit {summary['commit']:<12} code files {summary['code_files']:>5}  "
              f"docs {summary['doc_files']:>4}  chunks {summary['chunks']:>6}  (replaced {summary['replaced']})")

    print("ChromaDB documents:", summaries[-1]["total"])
    print("Database path:", config.CHROMA_PATH)
    print("-" * 50)

    return summaries


if __name__ == "__main__":

    main()
