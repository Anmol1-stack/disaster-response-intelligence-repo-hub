"""
Render one Markdown comparison from several evaluate.py JSON runs that
differ only in the reranking model (written by scripts/model_evals.sh).

    python3 scripts/model_evals_report.py reports/eval/<date>-model-*.json > report.md

Standard library only, so it runs with any Python 3.
"""

import json
import sys
from pathlib import Path


HIT_LEVELS = (1, 3, 5)


def load(paths):

    runs = []

    for path in paths:

        data = json.loads(Path(path).read_text(encoding="utf-8"))

        model = (data.get("label") or "").replace("model comparison: ", "") or data.get("llm_model") or Path(path).stem

        runs.append({"path": Path(path), "model": model, "data": data})

    return runs


def fmt_rank(rank):

    return str(rank) if rank else "-"


def render(runs):

    first = runs[0]["data"]

    questions = first["questions"]

    lines = [
        f"# LLM reranking: model comparison — {first.get('when', '')[:10]}",
        "",
        f"{len(questions)} benchmark questions, Ushahidi `{(first.get('ushahidi_commit') or '')[:8]}`, "
        f"repo filter `{(first.get('settings') or {}).get('repo') or 'all'}`. Every run uses the same retrieval "
        "(vector search + hybrid scoring); only the model that reranks the top candidates changes. "
        "Rank = position of the first correct file in the top 10 (`-` = not found).",
        "",
        "| model | LLM MRR@10 | " + " | ".join(f"Hit@{n}" for n in HIT_LEVELS)
        + " | reranked / fallbacks | latency mean / max (s) |",
        "|---|---|" + "---|" * len(HIT_LEVELS) + "---|---|",
    ]

    for run in runs:

        data = run["data"]

        s = data["summary"]["llm"]

        latency = data.get("latency", {})

        reranked = s.get("reranked", "?")

        fallbacks = s.get("fallbacks", "?")

        lines.append(
            f"| `{run['model']}` | {s['mrr']:.3f} | "
            + " | ".join(f"{s[f'hit@{n}']:.1f}%" for n in HIT_LEVELS)
            + f" | {reranked} / {fallbacks} | {latency.get('mean_s', 0):.1f} / {latency.get('max_s', 0):.1f} |"
        )

    hybrid = first["summary"]["hybrid"]

    lines += [
        f"| *no LLM (hybrid baseline)* | {hybrid['mrr']:.3f} | "
        + " | ".join(f"{hybrid[f'hit@{n}']:.1f}%" for n in HIT_LEVELS) + " | – | – |",
        "",
        "A *fallback* is a question where the model's rerank failed (rate limit, error, unusable reply) and "
        "the hybrid order was kept; its rank then equals the hybrid rank.",
        "",
        "## Per question",
        "",
        "| # | hybrid | " + " | ".join(f"`{run['model']}`" for run in runs) + " | question |",
        "|---|---|" + "---|" * len(runs) + "---|",
    ]

    for index, row in enumerate(questions):

        cells = []

        for run in runs:

            other = run["data"]["questions"][index]

            mark = "" if other.get("llm_used", True) else " (fb)"

            cells.append(fmt_rank(other.get("llm")) + mark)

        lines.append(f"| {row['number']} | {fmt_rank(row.get('hybrid'))} | " + " | ".join(cells) + f" | {row['question']} |")

    lines += ["", "Raw runs: " + ", ".join(f"`{run['path'].as_posix()}`" for run in runs), ""]

    return "\n".join(lines)


if __name__ == "__main__":

    if len(sys.argv) < 2:

        sys.exit(__doc__)

    print(render(load(sys.argv[1:])))
