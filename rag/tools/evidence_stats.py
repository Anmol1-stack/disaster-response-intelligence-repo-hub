"""
Retrieval-strength signals for answerable (eval/questions.json) and
unanswerable (eval/out_of_scope.json) questions, without any LLM call:
the numbers the "not enough evidence" threshold is calibrated on.

    python tools/evidence_stats.py --out ../reports/evidence-calibration-<date>.json
"""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
from intent import detect_intent  # noqa: E402


def signals(retrieval):
    """Strength of the best evidence: top similarity, top hybrid score, name / word matches in the top 3."""

    top = retrieval["hybrid"][:3]
    best = top[0] if top else {}
    return {
        "top_similarity": round(float(best.get("similarity") or 0), 4),
        "top_score": round(float(best.get("score") or 0), 4),
        "identifier_hits": sum(int(r.get("exact_identifier_score") or 0) + len(r.get("verbatim_identifiers") or [])
                               + len(r.get("defined_identifiers") or []) for r in top),
        "word_hits": max((len(r.get("identifier_matches") or []) + len(r.get("code_matches") or []) for r in top), default=0),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    from retrieval import get_retriever

    retriever = get_retriever()
    root = Path(__file__).resolve().parents[1] / "eval"
    answerable = [q["question"] for q in json.load(open(root / "questions.json"))["questions"]]
    unanswerable = json.load(open(root / "out_of_scope.json"))["questions"]
    rows = []
    for kind, questions in (("answerable", answerable), ("out_of_scope", unanswerable)):
        for question in questions:
            intent = detect_intent(question)["intent"]
            retrieval = retriever.search(question, use_llm=False, repo=config.DEFAULT_REPO, intent=intent)
            rows.append({"kind": kind, "question": question, **signals(retrieval)})
    Path(args.out).write_text(json.dumps(rows, indent=2))
    for kind in ("answerable", "out_of_scope"):
        sims = sorted(r["top_similarity"] for r in rows if r["kind"] == kind)
        print(f"{kind}: n={len(sims)} top_similarity min {sims[0]} median {sims[len(sims) // 2]} max {sims[-1]}")


if __name__ == "__main__":
    main()
