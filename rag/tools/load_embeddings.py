"""
Install the retrieval setup measured in reports/embedding-variants-2026-10-25
(fine-tuned embedding model + one-line code summaries; hybrid MRR@10 0.727
vs 0.637 with question-type routing, no LLM) into the live vector database.

1. Copies the fine-tuned model to <CHROMA_PATH parent>/models/bge-ushahidi-ft
   (config.embedding_model_path: the model travels with the database).
2. Keeps the current collection under --backup (the instant way back:
   rename it to COLLECTION_NAME again).
3. Recreates COLLECTION_NAME, recording "models/bge-ushahidi-ft" as its
   embedding model: the Ushahidi chunks with the vectors and summaries from
   the Kaggle run (tools/kaggle/summaries_finetune.py, variant ft_B), this
   project's own chunks embedded here with the same fine-tuned model (its
   code never leaves this machine; no summaries for it).

    python tools/load_embeddings.py --export chunks.jsonl --generations generations.jsonl \\
        --embeddings emb_ft_B.npy --model /path/to/bge-ushahidi-ft
"""

import argparse
import json
import shutil
import sys
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402

MODEL_NAME = "models/bge-ushahidi-ft"
SUMMARY_MODEL = "Qwen/Qwen2.5-Coder-3B-Instruct"


def main():
    import chromadb
    import numpy as np

    from chunking import build_metadata
    from ingestion import collect_repo_chunks, embed_chunks, get_model, resolve_commit

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--export", required=True)
    parser.add_argument("--generations", required=True)
    parser.add_argument("--embeddings", required=True)
    parser.add_argument("--model", required=True, help="folder of the fine-tuned sentence-transformers model")
    parser.add_argument("--backup", default=f"{config.COLLECTION_NAME}_base")
    args = parser.parse_args()

    target = Path(config.embedding_model_path(MODEL_NAME))
    shutil.copytree(args.model, target, dirs_exist_ok=True)
    print(f"model copied to {target}")

    client = chromadb.PersistentClient(path=str(config.CHROMA_PATH))
    names = {c.name for c in client.list_collections()}
    if args.backup not in names:
        client.get_collection(config.COLLECTION_NAME).modify(name=args.backup)
        print(f"kept the previous collection as '{args.backup}'")
    elif config.COLLECTION_NAME in names:
        client.delete_collection(config.COLLECTION_NAME)
        print(f"'{args.backup}' already holds the previous collection; replacing '{config.COLLECTION_NAME}'")

    collection = client.create_collection(config.COLLECTION_NAME, metadata={
        "hnsw:space": "cosine",
        "embedding_model": MODEL_NAME,
        "ushahidi_commit": config.USHAHIDI_COMMIT,
        "summaries": SUMMARY_MODEL,
        "built": date.today().isoformat(),
    })

    rows = [json.loads(line) for line in open(args.export, encoding="utf-8")]
    summaries = {g["i"]: g.get("summary", "") for g in map(json.loads, open(args.generations, encoding="utf-8"))}
    vectors = np.load(args.embeddings)
    assert len(rows) == len(vectors), (len(rows), len(vectors))
    for start in range(0, len(rows), 500):
        part = rows[start:start + 500]
        collection.add(
            ids=[row["id"] for row in part],
            embeddings=[vectors[row["i"]].tolist() for row in part],
            documents=[row["document"] for row in part],
            metadatas=[{**row["metadata"], "summary": summaries.get(row["i"], "")} for row in part],
        )
    print(f"ushahidi: {len(rows)} chunks with summaries and fine-tuned vectors")

    if Path(config.REPOS["self"]["path"]).is_dir():
        repo = config.REPOS["self"]
        _, _, chunks = collect_repo_chunks("self", repo, resolve_commit(repo))
        model = get_model(MODEL_NAME)
        embeddings = embed_chunks(model, chunks, show_progress_bar=False)
        for start in range(0, len(chunks), 500):
            part = range(start, min(start + 500, len(chunks)))
            collection.add(
                ids=[f"self:{i}" for i in part],
                embeddings=[list(map(float, embeddings[i])) for i in part],
                documents=[chunks[i]["content"] for i in part],
                metadatas=[{**build_metadata(chunks[i]), "summary": ""} for i in part],
            )
        print(f"self: {len(chunks)} chunks embedded with the fine-tuned model")
    print(f"collection '{config.COLLECTION_NAME}' now holds {collection.count()} chunks")


if __name__ == "__main__":
    main()
