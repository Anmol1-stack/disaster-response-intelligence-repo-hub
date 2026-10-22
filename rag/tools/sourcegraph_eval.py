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

Which RAG ranks: --repo (default config.DEFAULT_REPO, like the API and
evaluate.py; "all" = every indexed repository) is the repository the
live run searches, and the saved run chosen is the newest one that has
ranks for EVERY evaluated question and searched that repository (a newer
run of another scope is only the fallback, and the report says so).
Sourcegraph always searches config.SOURCEGRAPH_REPO (Ushahidi), so the
report only calls the two corpora the same when the RAG side searched
that repository too.

Usage (from rag/):
    python tools/sourcegraph_eval.py                       # rule-based queries, newest complete saved RAG run
    python tools/sourcegraph_eval.py --rag-results ../reports/eval/2026-10-07-full-rerank25.json
    python tools/sourcegraph_eval.py --questions 1,8,31    # subset
    python tools/sourcegraph_eval.py --llm                 # also LLM query formulation (Groq tokens)
    python tools/sourcegraph_eval.py --live-rag            # recompute RAG ranks (vector DB needed)
    python tools/sourcegraph_eval.py --live-rag --repo all # RAG over every indexed repository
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
from evaluate import HIT_LEVELS, K, first_relevant_rank, load_questions, repo_option, summarize  # noqa: E402
from retrieval import ALL_REPOS  # noqa: E402


REPORTS_DIR = config.PROJECT_DIR / "reports"

EVAL_DIR = REPORTS_DIR / "eval"

RAG_SYSTEMS = ("semantic", "hybrid", "llm")

# Skip reasons that mean "Sourcegraph stopped at the requested number of
# matches", not "results are missing" (the rule of sourcegraph.
# limit_and_skipped): "display" always; "shard-match-limit" /
# "document-match-limit" when at least the requested count matched - the
# client's own `count:` limit. Since 2026-10-22 the client reports that as
# limit_hit=True and leaves it out of "skipped"; results recorded before
# listed it among the skips (30 of 33 rows of the first 2026-10-21 report
# were called "partial" for it), so both shapes are classified here.
DISPLAY_LIMIT_REASONS = frozenset({"display"})

COUNT_LIMIT_REASONS = frozenset({"shard-match-limit", "document-match-limit"})


# ============================================================
# Saved RAG results
# ============================================================

def run_repo(data):
    """
    The repository a saved evaluate.py run searched: settings.repo, "all"
    when it used no filter (settings.repo None or "all"), and
    config.LEGACY_REPO for runs from before the setting was recorded
    (2026-10-07, when the collection held nothing but Ushahidi).
    """

    settings = data.get("settings")

    if not isinstance(settings, dict):

        return config.LEGACY_REPO

    return settings.get("repo") or ALL_REPOS


def saved_runs(eval_dir=EVAL_DIR):
    """Every evaluate.py JSON with per-question ranks: [{"path", "when", "repo", "questions" (set of texts)}]."""

    runs = []

    for path in sorted(Path(eval_dir).glob("*.json")):

        try:

            data = json.loads(path.read_text(encoding="utf-8"))

        except (OSError, ValueError):

            continue

        if not isinstance(data, dict):

            continue

        rows = [row for row in data.get("questions") or [] if isinstance(row, dict) and "question" in row and "hybrid" in row]

        if rows:

            runs.append({
                "path": path,
                "when": data.get("when") or "",
                "repo": run_repo(data),
                "questions": {row["question"] for row in rows},
            })

    return runs


def latest_rag_results(eval_dir=EVAL_DIR, questions=None, repo=None):
    """
    Path of the newest saved run to compare against, or None.

    questions - only runs with ranks for every one of these questions
                (dicts with "question" or plain texts) qualify: the
                7-question rerank25-subset.json used to be picked as
                "newest", counted the other 26 questions as misses and
                crashed the head-to-head (found 2026-10-21)
    repo      - runs that searched this repository ("all" = no filter)
                win over newer runs of another scope, which are only the
                fallback
    """

    runs = saved_runs(eval_dir)

    if questions is not None:

        wanted = {item["question"] if isinstance(item, dict) else item for item in questions}

        runs = [run for run in runs if wanted <= run["questions"]]

    if not runs:

        return None

    def newest(candidates):

        return max(candidates, key=lambda run: (run["when"], run["path"].name))["path"]

    if repo is not None:

        matching = [run for run in runs if run["repo"] == repo]

        if matching:

            return newest(matching)

    return newest(runs)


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


def live_rag_ranks(questions, k=K, repo=None):
    """
    Recompute semantic + hybrid ranks with the local retriever (no LLM).
    repo: the retriever's filter (None = every repository); main() passes
    the --repo choice, config.DEFAULT_REPO unless told otherwise.
    """

    from retrieval import get_retriever

    retriever = get_retriever()

    ranks = {}

    for item in questions:

        retrieval = retriever.search(item["question"], use_llm=False, repo=repo)

        ranks[item["question"]] = {
            "semantic": first_relevant_rank(retrieval["semantic"], item["relevant"], k),
            "hybrid": first_relevant_rank(retrieval["hybrid"], item["relevant"], k),
        }

    return ranks


# ============================================================
# Sourcegraph run
# ============================================================

def skip_state(skipped, limit_hit, match_count, k):
    """
    (limit_reached, partial_reasons) of one Sourcegraph result, for the
    current shape (count limit folded into limit_hit) and the older one
    (count limit listed in skipped). Only partial_reasons mean that
    results may be missing (shard-timeout, ...).
    """

    limit = bool(limit_hit)

    partial = set()

    for reason in skipped or []:

        if reason in DISPLAY_LIMIT_REASONS or (reason in COUNT_LIMIT_REASONS and (match_count or 0) >= k):

            limit = True

        else:

            partial.add(reason)

    return limit, sorted(partial)


def evaluate_sourcegraph(questions, client=None, k=K, pause=0.5, llm_complete=None, progress=print):
    """
    One row per question: the query that produced results, how many
    queries were tried, the rank of the first correct file, timing,
    whether the requested match count was reached (limit_hit) and the
    reasons of real partial results (partial). A failing request is
    recorded as an error and the run continues.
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
            "limit_hit": False,
            "partial": [],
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

            limit_hit, partial = skip_state(result.get("skipped"), result.get("limit_hit"), result["match_count"], k)

            row.update({
                "intent": result["formulation"]["intent"],
                "query": result["query"],
                "attempts": len(result["attempts"]),
                "match_count": result["match_count"],
                "duration_ms": result["duration_ms"],
                "skipped": result.get("skipped", []),
                "limit_hit": limit_hit,
                "partial": partial,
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

def covered_rows(rows, rag_ranks):
    """Rows whose question has RAG ranks (all of them for a complete run)."""

    return [row for row in rows if rag_ranks.get(row["question"])]


def build_summaries(rows, rag_ranks):
    """
    (systems, summaries). When the RAG ranks cover only some questions
    (an explicit --rag-results subset run), every system - Sourcegraph
    included - is scored on those questions only, so the table compares
    like with like instead of counting the uncovered ones as RAG misses.
    """

    covered = covered_rows(rows, rag_ranks)

    scored = covered or rows

    systems = ["sourcegraph"]

    summaries = {"sourcegraph": summarize([row["sourcegraph"] for row in scored])}

    for system in RAG_SYSTEMS:

        if covered and all(system in rag_ranks[row["question"]] for row in covered):

            systems.append(system)

            summaries[system] = summarize([rag_ranks[row["question"]][system] for row in covered])

    return systems, summaries


def sourcegraph_repo_name():
    """The config.REPOS name of the repository Sourcegraph searches (config.SOURCEGRAPH_REPO), e.g. "ushahidi"."""

    target = config.SOURCEGRAPH_REPO.lower().strip("/")

    for name, repo in config.REPOS.items():

        url = str(repo.get("url", "")).lower().split("://", 1)[-1].strip("/")

        if url and (url == target or url.endswith("/" + target) or target.endswith(url)):

            return name

    return None


def corpus_note(rag_repo):
    """The "same corpus?" sentence for the report, true for the RAG repository actually used."""

    if rag_repo is None:

        return None

    same = sourcegraph_repo_name()

    if rag_repo == same:

        return ("- Both search the same code (Ushahidi at the same commit, the directories the vector database "
                "indexes) against the same ground truth, so the ranks are directly comparable.")

    if rag_repo == ALL_REPOS:

        return (f"- The RAG ranks come from a search over every indexed repository, while Sourcegraph searches only "
                f"`{config.SOURCEGRAPH_REPO}`: chunks of the other repositories compete for the RAG top 10, so the "
                f"corpora differ and the comparison is not like for like.")

    return (f"- The RAG ranks come from repository `{rag_repo}`, not the `{config.SOURCEGRAPH_REPO}` code that "
            f"Sourcegraph searches and the benchmark asks about, so the two rankings are not comparable.")


def render_markdown(rows, rag_ranks, when, instance, rag_source, k=K, rag_repo=None):

    systems, summaries = build_summaries(rows, rag_ranks)

    covered = covered_rows(rows, rag_ranks)

    errors = [row for row in rows if row["error"]]

    empty = [row for row in rows if not row["error"] and row["match_count"] == 0]

    durations = [row["duration_ms"] for row in rows if row["duration_ms"] is not None]

    lines = [
        f"# Sourcegraph vs RAG retrieval — {when}",
        "",
        f"{len(rows)} benchmark questions, top {k}, Ushahidi `{config.USHAHIDI_COMMIT[:8]}`.",
        f"Sourcegraph instance: `{instance}` (search API, queries pinned to the commit; "
        f"scope `{sourcegraph.scope_filter()}`). "
        f"RAG ranks from: {rag_source}.",
        "",
        f"Rank = position of the first correct file in the top {k}; `-` = not found"
        + ("; `n/a` = no RAG rank for this question." if rag_ranks and len(covered) < len(rows) else "."),
        "",
    ]

    if covered and len(covered) < len(rows):

        everything = summarize([row["sourcegraph"] for row in rows])

        lines += [
            f"The RAG ranks cover {len(covered)} of the {len(rows)} questions, so every system in this table and "
            f"the head-to-head is scored on those {len(covered)} (Sourcegraph on all {len(rows)}: MRR@10 "
            f"{everything['mrr']:.3f}, Hit@1 {everything['hit@1']:.1f}%).",
            "",
        ]

    lines += [
        "| system | MRR@10 | " + " | ".join(f"Hit@{n}" for n in HIT_LEVELS) + " |",
        "|---|---|" + "---|" * len(HIT_LEVELS),
    ]

    for system in systems:

        s = summaries[system]

        lines.append(
            f"| {system} | {s['mrr']:.3f} | "
            + " | ".join(f"{s[f'hit@{n}']:.1f}%" for n in HIT_LEVELS) + " |"
        )

    states = [skip_state(row.get("skipped"), row.get("limit_hit"), row.get("match_count"), k) for row in rows]

    partial_reasons = sorted({reason for _, reasons in states for reason in reasons})

    lines += [
        "",
        f"Sourcegraph: {len(empty)} question(s) with no match at all, {len(errors)} request error(s), "
        f"{sum(1 for _, reasons in states if reasons)} with partial results (server-side skips: "
        + (", ".join(partial_reasons) or "none") + "), "
        f"{sum(1 for limit, _ in states if limit)} with the limit reached (only the first {k} matches requested), "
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

    # Head-to-head against the hybrid RAG ranking, on the questions both have
    if "hybrid" in systems:

        def hybrid(row):

            return rag_ranks.get(row["question"], {}).get("hybrid")

        wins = [r for r in covered if _better(r["sourcegraph"], hybrid(r))]

        losses = [r for r in covered if _better(hybrid(r), r["sourcegraph"])]

        lines += [
            "",
            "## Head to head (Sourcegraph vs RAG hybrid)",
            "",
            f"- Sourcegraph ranks the correct file higher on **{len(wins)}** question(s)"
            + (": " + ", ".join(f"#{r['number']}" for r in wins) if wins else "") + ".",
            f"- RAG hybrid ranks it higher on **{len(losses)}** question(s)"
            + (": " + ", ".join(f"#{r['number']}" for r in losses) if losses else "") + ".",
            f"- Tie on {len(covered) - len(wins) - len(losses)}"
            + (f" (of the {len(covered)} questions with RAG ranks)." if len(covered) < len(rows) else "."),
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

            ranks = rag_ranks.get(row["question"])

            cells.append(str(ranks.get(system) or "-") if ranks else "n/a")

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
    ]

    note = corpus_note(rag_repo)

    if note:

        lines.append(note)

    lines.append("")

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


def choose_rag_ranks(questions, rag_results=None, live=False, repo=None, k=K, eval_dir=None):
    """
    (rag_ranks, rag_source text, repository the RAG ranks searched or None).
    repo is the retriever's filter (None = every repository); eval_dir
    defaults to EVAL_DIR (reports/eval).
    """

    scope = repo or ALL_REPOS

    if live:

        return live_rag_ranks(questions, k, repo=repo), f"live retrieval run (no LLM, repo={scope})", scope

    path = Path(rag_results) if rag_results else latest_rag_results(eval_dir or EVAL_DIR, questions=questions, repo=scope)

    if path is None:

        return {}, "none found (no saved run has ranks for every question; use --live-rag)", None

    used = run_repo(json.loads(path.read_text(encoding="utf-8")))

    source = f"`{path.name}` (repo={used})"

    if not rag_results and used != scope:

        source += f"; no complete saved run searched repo={scope}"

    return rag_ranks_from_file(path), source, used


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--rag-results", help="evaluate.py JSON with per-question ranks (default: newest complete run of --repo in reports/eval)")
    parser.add_argument("--live-rag", action="store_true", help="recompute semantic/hybrid ranks with the local vector DB")
    parser.add_argument("--repo", default=None,
                        help=f"repository of the RAG side (default: config.DEFAULT_REPO = {config.DEFAULT_REPO}, like the API; "
                             f"'{ALL_REPOS}' = every repository)")
    parser.add_argument("--llm", action="store_true", help="try an LLM-formulated query before the rule-based ones")
    parser.add_argument("--questions", help="comma-separated question numbers, e.g. 1,8,31")
    parser.add_argument("--k", type=int, default=K, help=f"results per query (default {K})")
    parser.add_argument("--pause", type=float, default=0.5, help="seconds between requests (default 0.5)")
    parser.add_argument("--instance", help="Sourcegraph base URL (default SOURCEGRAPH_URL)")
    parser.add_argument("--output", help="markdown report path (default reports/sourcegraph-vs-rag-<date>.md)")

    args = parser.parse_args(argv)

    rag_repo = repo_option(parser, args.repo)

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

    rag_ranks, rag_source, rag_run_repo = choose_rag_ranks(
        questions, rag_results=args.rag_results, live=args.live_rag, repo=rag_repo, k=args.k,
    )

    report = render_markdown(rows, rag_ranks, when, args.instance or config.SOURCEGRAPH_URL, rag_source,
                             k=args.k, rag_repo=rag_run_repo)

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
        "rag_repo": rag_run_repo,
        "rag_coverage": {"covered": len(covered_rows(rows, rag_ranks)), "questions": len(rows)},
        "k": args.k,
        "summary": summaries,
        "questions": [{**row, **{s: rag_ranks.get(row["question"], {}).get(s) for s in systems[1:]}} for row in rows],
    }, indent=2), encoding="utf-8")

    print()

    print("\n".join(report.split("\n## Per question")[0].splitlines()[6:]))

    print(f"\nReport written to {output} (+ .json)")

    return report


if __name__ == "__main__":

    main()
