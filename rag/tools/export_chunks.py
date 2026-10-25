"""
Export one repository's chunks exactly as ingestion builds them, without
embedding them: one JSON line per chunk with the id ingestion would give it,
the text ingestion embeds (chunking.build_embedding_text), the stored
document and the Chroma metadata.

Used to move the slow, GPU-friendly steps off the CPU-only dev VM: the
Kaggle notebook in tools/kaggle/ reads this file, writes a one-line summary
per chunk, fine-tunes the embedding model and embeds every variant; the
results come back as .npy arrays (tools/load_embeddings.py).

    python tools/export_chunks.py --repo ushahidi --out /tmp/chunks.jsonl
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from chunking import build_embedding_text, build_metadata  # noqa: E402
from ingestion import collect_repo_chunks, resolve_commit  # noqa: E402


def export(name, out):
    repo = config.REPOS[name]
    commit = resolve_commit(repo)
    code_files, doc_files, chunks = collect_repo_chunks(name, repo, commit)
    with open(out, "w", encoding="utf-8") as handle:
        for i, chunk in enumerate(chunks):
            handle.write(json.dumps({
                "i": i,
                "id": f"{name}:{i}",
                "text": build_embedding_text(chunk),
                "document": chunk["content"],
                "metadata": build_metadata(chunk),
            }, ensure_ascii=False) + "\n")
    return {"repo": name, "commit": commit, "code_files": len(code_files), "doc_files": len(doc_files), "chunks": len(chunks)}


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=config.DEFAULT_REPO, choices=sorted(config.REPOS))
    parser.add_argument("--out", required=True)
    args = parser.parse_args()
    print(json.dumps(export(args.repo, args.out)))


if __name__ == "__main__":
    main()
