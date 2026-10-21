"""
Sourcegraph vs RAG retrieval on the 33-question benchmark.

Course topics: "Set up Sourcegraph for semantic code navigation and query
formulation" and "Analyze RAG-based architectures and their accuracy
implications in code-centric retrieval".

For every benchmark question the tool formulates Sourcegraph queries
(rule-based; with --llm an LLM-written query is tried first), runs them
against the configured instance (sourcegraph.com by default, no account
needed) and records the rank of the first correct file among the top 10
results. The RAG ranks come from a saved evaluate.py run in reports/eval/
so the comparison costs no LLM tokens; --live-rag recomputes the
semantic / hybrid ranks instead (needs the vector database).

Usage (from rag/):
    python tools/sourcegraph_eval.py                       # rule-based queries, newest saved RAG run
    python tools/sourcegraph_eval.py --rag-results ../reports/eval/2026-10-07-full-rerank25.json
    python tools/sourcegraph_eval.py --questions 1,8,31    # subset
    python tools/sourcegraph_eval.py --llm                 # also LLM query formulation (Groq tokens)
    python tools/sourcegraph_eval.py --live-rag            # recompute RAG ranks (vector DB needed)
"""

import argparse
import datetime
import json
import re
import sys
import time
from collections import defaultdict
from pathlib import Path


RAG_DIR = Path(__file__).resolve().parents[1]

sys.path.insert(0, str(RAG_DIR))

import config  # noqa: E402
import sourcegraph  # noqa: E402
from evaluate import HIT_LEVELS, K, first_relevant_rank, load_questions, summarize  # noqa: E402


REPORTS_DIR = config.PROJECT_DIR / "reports"

EVAL_DIR = REPORTS_DIR / "eval"

RAG_SYSTEMS = ("semantic", "hybrid", "llm")


# ============================================================
# Saved RAG results
# ============================================================

def latest_rag_results(eval_dir=EVAL_DIR):
    """Newest evaluate.py JSON that has per-question ranks, or None."""

    candidates = []

    for path in sorted(eval_dir.glob("*.json")):

        try:

            data = json.loads(path.read_text(encoding="utf-8"))

        except (OSError, ValueError):

            continue

        rows = data.get("questions") or []

        if rows and "hybrid" in rows[0]:

            candidates.append((data.get("when", ""), path))

    if not candidates:

        return None

    return max(candidates)[1]


def rag_ranks_from_file(path):
    """{question text: {"semantic": rank, "hybrid": rank, "llm": rank}} from a saved run."""

    data = json.loads(Path(path).read_text(encoding="utf-8"))

    ranks = {}

    for row in data.get("questions", []):

        ranks[row["question"]] = {
            system: row.get(system)
            for system in RAG_SYSTEMS
            if system in row
        }

    return ranks


def live_rag_ranks(questions, k=K):
    """Recompute semantic + hybrid ranks with the local retriever (no LLM)."""

    from retrieval import get_retriever

    retriever = get_retriever()

    ranks = {}

    for item in questions:

        retrieval = retriever.search(item["question"], use_llm=False)

        ranks[item["question"]] = {
            "semantic": first_relevant_rank(retrieval["semantic"], item["relevant"], k),
            "hybrid": first_relevant_rank(retrieval["hybrid"], item["relevant"], k),
        }

    return ranks


# ============================================================
# Sourcegraph run
# ============================================================

def evaluate_sourcegraph(questions, client=None, k=K, pause=0.5, llm_complete=None, progress=print):
    """
    One row per question: the query that produced results, how many
    queries were tried, the rank of the first correct file, timing.
    A failing request is recorded as an error and the run continues.
    """

    rows = []

    for number, item in enumerate(questions, 1):

        row = {
            "number": item.get("number", number),
            "question": item["question"],
            "category": item.get("category", ""),
            "intent": None,
            "query": None,
            "attempts": 0,
            "match_count": 0,
            "duration_ms": None,
            "skipped": [],
            "sourcegraph": None,
            "top_result": None,
            "error": None,
        }

        started = time.perf_counter()

        try:

            result = sourcegraph.search_question(
                item["question"], k=k, client=client, llm_complete=llm_complete,
            )

        except sourcegraph.SourcegraphError as error:

            row["error"] = str(error)

        else:

            row.update({
                "intent": result["formulation"]["intent"],
                "query": result["query"],
                "attempts": len(result["attempts"]),
                "match_count": result["match_count"],
                "duration_ms": result["duration_ms"],
                "skipped": result.get("skipped", []),
                "sourcegraph": first_relevant_rank(
                    [{"source": r["file"]} for r in result["results"]], item["relevant"], k,
                ),
                "top_result": (
                    f"{result['results'][0]['file']}:{result['results'][0]['start_line']}"
                    if result["results"] else None
                ),
            })

        row["seconds"] = round(time.perf_counter() - started, 2)

        rows.append(row)

        progress(
            f"{row['number']:>2}. sourcegraph={row['sourcegraph'] or '-':>2}  "
            f"[{row['intent'] or 'error':<10}] {item['question'][:60]}"
            + (f"  ERROR: {row['error']}" if row["error"] else "")
        )

        if pause and number < len(questions):

            time.sleep(pause)

    return rows


# ============================================================
# Report
# ============================================================

def build_summaries(rows, rag_ranks):

    systems = ["sourcegraph"]

    summaries = {"sourcegraph": summarize([row["sourcegraph"] for row in rows])}

    for system in RAG_SYSTEMS:

        ranks = [rag_ranks.get(row["question"], {}).get(system, None) for row in rows]

        if any(row["question"] in rag_ranks and system in rag_ranks[row["question"]] for row in rows):

            systems.append(system)

            summaries[system] = summarize(ranks)

    return systems, summaries


def render_markdown(rows, rag_ranks, when, instance, rag_source):

    systems, summaries = build_summaries(rows, rag_ranks)

    errors = [row for row in rows if row["error"]]

    empty = [row for row in rows if not row["error"] and row["match_count"] == 0]

    durations = [row["duration_ms"] for row in rows if row["duration_ms"] is not None]

    lines = [
        f"# Sourcegraph vs RAG retrieval — {when}",
        "",
        f"{len(rows)} benchmark questions, top {K}, Ushahidi `{config.USHAHIDI_COMMIT[:8]}`.",
        f"Sourcegraph instance: `{instance}` (search API, queries pinned to the commit; "
        f"scope `{sourcegraph.scope_filter()}`). "
        f"RAG ranks from: {rag_source}.",
        "",
        "Rank = position of the first correct file in the top 10; `-` = not found.",
        "",
        "| system | MRR@10 | " + " | ".join(f"Hit@{n}" for n in HIT_LEVELS) + " |",
        "|---|---|" + "---|" * len(HIT_LEVELS),
    ]

    for system in systems:

        s = summaries[system]

        lines.append(
            f"| {system} | {s['mrr']:.3f} | "
            + " | ".join(f"{s[f'hit@{n}']:.1f}%" for n in HIT_LEVELS) + " |"
        )

    partial = [row for row in rows if row.get("skipped")]

    lines += [
        "",
        f"Sourcegraph: {len(empty)} question(s) with no match at all, {len(errors)} request error(s), "
        f"{len(partial)} with partial results (server-side skips: "
        + (", ".join(sorted({r for row in partial for r in row['skipped']})) or "none") + "), "
        + (f"server time per query mean {sum(durations) / len(durations):.0f} ms, max {max(durations)} ms."
           if durations else "no timings."),
        "",
    ]

    # Per intent: where does query formulation work and where does it not
    by_intent = defaultdict(list)

    for row in rows:

        by_intent[row["intent"] or "error"].append(row["sourcegraph"])

    lines += [
        "## By query type",
        "",
        "| intent | questions | MRR@10 | Hit@1 |",
        "|---|---|---|---|",
    ]

    for intent, ranks in sorted(by_intent.items()):

        s = summarize(ranks)

        lines.append(f"| {intent} | {len(ranks)} | {s['mrr']:.3f} | {s['hit@1']:.1f}% |")

    # Head-to-head against the hybrid RAG ranking
    if "hybrid" in systems:

        wins = [r for r in rows if _better(r["sourcegraph"], rag_ranks[r["question"]].get("hybrid"))]

        losses = [r for r in rows if _better(rag_ranks[r["question"]].get("hybrid"), r["sourcegraph"])]

        lines += [
            "",
            "## Head to head (Sourcegraph vs RAG hybrid)",
            "",
            f"- Sourcegraph ranks the correct file higher on **{len(wins)}** question(s)"
            + (": " + ", ".join(f"#{r['number']}" for r in wins) if wins else "") + ".",
            f"- RAG hybrid ranks it higher on **{len(losses)}** question(s)"
            + (": " + ", ".join(f"#{r['number']}" for r in losses) if losses else "") + ".",
            f"- Tie on {len(rows) - len(wins) - len(losses)}.",
        ]

    lines += [
        "",
        "## Per question",
        "",
        "| # | " + " | ".join(systems) + " | intent | tries | query (after the repo/scope filters) | question |",
        "|---|" + "---|" * len(systems) + "---|---|---|---|",
    ]

    for row in rows:

        cells = [str(row["sourcegraph"] or "-")]

        for system in systems[1:]:

            cells.append(str(rag_ranks.get(row["question"], {}).get(system) or "-"))

        query = (row["query"] or row["error"] or "").split(sourcegraph.scope_filter() + " ", 1)[-1]

        query = re.sub(r"\s+(count|timeout):\S+", "", query)

        lines.append(
            f"| {row['number']} | " + " | ".join(cells)
            + f" | {row['intent'] or 'error'} | {row['attempts']} | `{query}` | {row['question']} |"
        )

    lines += [
        "",
        "## Reading the numbers",
        "",
        "- Sourcegraph is exact: a symbol or keyword either occurs or it does not. "
        "It is strongest when the question names an identifier (`type:symbol`), and it "
        "cannot rank by meaning, so paraphrased questions depend entirely on query formulation.",
        "- The RAG retrieval embeds the question, so wording that never appears in the code "
        "can still find the right chunk, at the cost of occasionally ranking look-alike code first.",
        "- Both see the same corpus (the directories the vector database indexes), the same commit "
        "and the same ground truth, so the ranks are directly comparable.",
        "",
    ]

    return "\n".join(lines)


def _better(rank_a, rank_b):
    """True when rank_a is a strictly better (smaller, found) rank than rank_b."""

    if rank_a is None:

        return False

    return rank_b is None or rank_a < rank_b


# ============================================================
# CLI
# ============================================================

def parse_subset(text, questions):

    if not text:

        return list(questions)

    wanted = {int(x) for x in text.replace(" ", "").split(",") if x}

    return [q for n, q in enumerate(questions, 1) if n in wanted]


def main():

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--rag-results", help="evaluate.py JSON with per-question ranks (default: newest in reports/eval)")
    parser.add_argument("--live-rag", action="store_true", help="recompute semantic/hybrid ranks with the local vector DB")
    parser.add_argument("--llm", action="store_true", help="try an LLM-formulated query before the rule-based ones")
    parser.add_argument("--questions", help="comma-separated question numbers, e.g. 1,8,31")
    parser.add_argument("--k", type=int, default=K, help=f"results per query (default {K})")
    parser.add_argument("--pause", type=float, default=0.5, help="seconds between requests (default 0.5)")
    parser.add_argument("--instance", help="Sourcegraph base URL (default SOURCEGRAPH_URL)")
    parser.add_argument("--output", help="markdown report path (default reports/sourcegraph-vs-rag-<date>.md)")

    args = parser.parse_args()

    questions = load_questions()

    for number, item in enumerate(questions, 1):

        item["number"] = number

    questions = parse_subset(args.questions, questions)

    client = sourcegraph.SourcegraphClient(base_url=args.instance) if args.instance else None

    llm_complete = None

    if args.llm:

        from llm import LLMRequestError, get_llm, invoke_with_retry, strip_reasoning

        llm = get_llm()

        if llm is None:

            sys.exit("--llm needs GROQ_API_KEY / GROQ_API_KEYS")

        def llm_complete(prompt):

            try:

                return strip_reasoning(invoke_with_retry(llm, prompt, attempts=2, max_wait=10))

            except LLMRequestError as error:

                print(f"LLM query formulation skipped: {error}")

                return ""

    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    print(f"Sourcegraph evaluation of {len(questions)} questions against "
          f"{args.instance or config.SOURCEGRAPH_URL}" + (" (+ LLM query formulation)" if args.llm else ""))

    rows = evaluate_sourcegraph(questions, client=client, k=args.k, pause=args.pause, llm_complete=llm_complete)

    if args.live_rag:

        rag_ranks = live_rag_ranks(questions, args.k)

        rag_source = "live retrieval run (no LLM)"

    else:

        path = Path(args.rag_results) if args.rag_results else latest_rag_results()

        rag_ranks = rag_ranks_from_file(path) if path else {}

        rag_source = f"`{Path(path).name}`" if path else "none found"

    report = render_markdown(rows, rag_ranks, when, args.instance or config.SOURCEGRAPH_URL, rag_source)

    stamp = datetime.datetime.now().strftime("%Y-%m-%d")

    output = Path(args.output) if args.output else REPORTS_DIR / f"sourcegraph-vs-rag-{stamp}.md"

    output.parent.mkdir(parents=True, exist_ok=True)

    output.write_text(report, encoding="utf-8")

    systems, summaries = build_summaries(rows, rag_ranks)

    output.with_suffix(".json").write_text(json.dumps({
        "when": when,
        "instance": args.instance or config.SOURCEGRAPH_URL,
        "ushahidi_commit": config.USHAHIDI_COMMIT,
        "llm_formulation": args.llm,
        "rag_source": rag_source,
        "summary": summaries,
        "questions": [{**row, **{s: rag_ranks.get(row["question"], {}).get(s) for s in systems[1:]}} for row in rows],
    }, indent=2), encoding="utf-8")

    print()

    print("\n".join(report.split("\n## Per question")[0].splitlines()[6:]))

    print(f"\nReport written to {output} (+ .json)")


if __name__ == "__main__":

    main()
