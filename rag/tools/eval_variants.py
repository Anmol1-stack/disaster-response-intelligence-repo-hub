"""
Score the retrieval variants built on Kaggle (tools/kaggle/summaries_finetune.py)
with the app's own hybrid ranking - not only the cosine ranking Kaggle reports.

Variants: base or fine-tuned embedding model x chunk text without (A) or with
(B) the one-line code summary prepended. Each variant is loaded into a
scratch Chroma collection (--scratch, never the live database) with the
same documents and metadata as the live index; the 33 benchmark questions
are embedded on Kaggle by the matching model (q_base.npy / q_ft.npy), so the
fine-tuned model is not needed here. No LLM: semantic and hybrid ranks, with
question-type routing (intent.py) off and on.

    python tools/eval_variants.py --export chunks.jsonl --generations generations.jsonl \\
        --arrays kaggle-out/ --scratch /tmp/chroma-variants --out ../reports/embedding-variants-<date>
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from evaluate import K, first_relevant_rank, load_questions, summarize  # noqa: E402
from intent import detect_intent  # noqa: E402

VARIANTS = {
    "base_A": ("emb_base_A", "q_base", False),
    "base_B": ("emb_base_B", "q_base", True),
    "ft_A": ("emb_ft_A", "q_ft", False),
    "ft_B": ("emb_ft_B", "q_ft", True),
}


def build_collection(client, name, rows, summaries, embeddings, with_summary):
    try:
        client.delete_collection(name)
    except Exception:
        pass
    collection = client.create_collection(name, metadata={"hnsw:space": "cosine", "embedding_model": name})
    for start in range(0, len(rows), 500):
        part = rows[start:start + 500]
        collection.add(
            ids=[row["id"] for row in part],
            embeddings=[embeddings[row["i"]].tolist() for row in part],
            documents=[row["document"] for row in part],
            metadatas=[{**row["metadata"], "summary": summaries.get(row["i"], "") if with_summary else ""} for row in part],
        )
    return collection


def main():
    import chromadb
    import numpy as np

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--export", required=True)
    parser.add_argument("--generations", required=True)
    parser.add_argument("--arrays", required=True)
    parser.add_argument("--scratch", required=True)
    parser.add_argument("--out", required=True, help="report path without extension (.json and .md are written)")
    args = parser.parse_args()

    rows = [json.loads(line) for line in open(args.export, encoding="utf-8")]
    summaries = {g["i"]: g.get("summary", "") for g in map(json.loads, open(args.generations, encoding="utf-8"))}
    questions = load_questions()
    arrays = Path(args.arrays)

    config.CHROMA_PATH = Path(args.scratch)
    client = chromadb.PersistentClient(path=str(config.CHROMA_PATH))
    from retrieval import Retriever

    report = {"questions": len(questions), "k": K, "variants": {}}
    for name, (emb_file, query_file, with_summary) in VARIANTS.items():
        embeddings = np.load(arrays / f"{emb_file}.npy")
        queries = np.load(arrays / f"{query_file}.npy")
        build_collection(client, f"variant_{name}", rows, summaries, embeddings, with_summary)
        config.COLLECTION_NAME = f"variant_{name}"
        retriever = Retriever()
        lookup = {item["question"]: queries[i].tolist() for i, item in enumerate(questions)}
        retriever.embed_question = lambda question, use_query_instruction=None, lookup=lookup: lookup[question]
        for routed in (False, True):
            ranks = {"semantic": [], "hybrid": []}
            for item in questions:
                intent = detect_intent(item["question"])["intent"] if routed else None
                result = retriever.search(item["question"], use_llm=False, repo="ushahidi", intent=intent)
                for system in ranks:
                    ranks[system].append(first_relevant_rank(result[system], item["relevant"]))
            key = f"{name}{' +routing' if routed else ''}"
            report["variants"][key] = {system: {**summarize(r), "ranks": r} for system, r in ranks.items()}
            hybrid = report["variants"][key]["hybrid"]
            print(f"{key:18} hybrid MRR@10 {hybrid['mrr']:.3f}  Hit@1 {hybrid['hit@1']:.1f}%  "
                  f"Hit@3 {hybrid['hit@3']:.1f}%  Hit@5 {hybrid['hit@5']:.1f}%")
    Path(args.out + ".json").write_text(json.dumps(report, indent=2))
    lines = ["| variant | semantic MRR@10 | hybrid MRR@10 | hybrid Hit@1 | hybrid Hit@3 | hybrid Hit@5 |", "|---|---|---|---|---|---|"]
    for key, result in report["variants"].items():
        s, h = result["semantic"], result["hybrid"]
        lines.append(f"| {key} | {s['mrr']:.3f} | {h['mrr']:.3f} | {h['hit@1']:.1f}% | {h['hit@3']:.1f}% | {h['hit@5']:.1f}% |")
    Path(args.out + ".table.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
