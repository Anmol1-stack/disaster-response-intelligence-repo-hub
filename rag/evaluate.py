"""
Retrieval evaluation against a ground-truth dataset (eval/questions.json).

For every question we know which Ushahidi files contain the answer.
We then check where the first correct file appears in each ranking:

  semantic - vector search only (the baseline)
  hybrid   - vector search + identifier/code/structural scoring
  llm      - hybrid + Groq LLM reranking (only when a Groq key is set)

Metrics (computed over the top K = 10 results):
  MRR@10 - mean of 1/rank of the first correct result (0 if not found)
  Hit@k  - % of questions with a correct result in the top k
  latency - wall-clock seconds per question (the brief asks for < 1 min)

Every run is saved under reports/eval/ (JSON with per-question detail
plus a Markdown summary), so results are never lost.

Usage:
    python evaluate.py               # semantic + hybrid (+ llm if key set)
    python evaluate.py --no-llm      # skip the LLM even if a key is set
    python evaluate.py --output path/to/results.json
    python evaluate.py --no-llm --store faiss --candidates 50 --no-docs --label "ablation"
    python evaluate.py --no-llm --repo all     # search every indexed repository

--repo defaults to config.DEFAULT_REPO, the repository the API searches
when a request names none, so the benchmark measures what users get
("all" = no filter; until 2026-10-22 the default was every repository,
which mixed this project's own reports into the Ushahidi candidates).
Retrieval settings (--store, --candidates, --rerank-top-k,
--no-query-instruction, --no-docs, --repo) and --label are recorded in
the JSON ("settings", "label") so ablation runs can be told apart.
"""

import argparse
import datetime
import json
import time
from pathlib import Path

import config
from retrieval import ALL_REPOS, resolve_repo


K = 10

HIT_LEVELS = (1, 3, 5)

QUESTIONS_FILE = config.RAG_DIR / "eval" / "questions.json"

REPORTS_DIR = config.PROJECT_DIR / "reports" / "eval"


# ============================================================
# Metric helpers (pure functions, unit-tested)
# ============================================================

def first_relevant_rank(results, relevant, k=K):
    """1-based rank of the first result whose source is relevant, else None."""

    relevant = set(relevant)

    for rank, result in enumerate(results[:k], 1):

        if result["source"] in relevant:

            return rank

    return None


def summarize(ranks):
    """Aggregate a list of ranks (None = not found) into MRR and Hit@k."""

    total = len(ranks)

    if total == 0:

        return {"queries": 0, "mrr": 0.0, **{f"hit@{n}": 0.0 for n in HIT_LEVELS}}

    summary = {
        "queries": total,
        "mrr": sum(1.0 / r for r in ranks if r) / total,
    }

    for n in HIT_LEVELS:

        summary[f"hit@{n}"] = 100.0 * sum(1 for r in ranks if r and r <= n) / total

    return summary


def questions_file(repo=None):
    """
    The benchmark of one repository: eval/questions.json is Ushahidi's (the
    original 33 questions, the file name predates the second repository);
    every other repository has eval/questions_<repo>.json (the Tasking
    Manager's 24 questions, hand-written 2026-10-29). "all" and None mean
    the default repository's questions.
    """

    if repo in (None, "", ALL_REPOS, config.DEFAULT_REPO) or repo == "ushahidi":

        return QUESTIONS_FILE

    return QUESTIONS_FILE.with_name(f"questions_{repo}.json")


def load_questions(path=QUESTIONS_FILE):

    with open(path, encoding="utf-8") as file:

        return json.load(file)["questions"]


def repo_option(parser, value):
    """
    The retriever's repo argument for a --repo value (None/omitted ->
    config.DEFAULT_REPO, "all" -> None = no filter); an unknown name is a
    usage error instead of a run that silently finds nothing.
    """

    repo = resolve_repo(value)

    if repo is not None and repo not in config.REPOS:

        parser.error(f"unknown repository {repo!r} (configured: {', '.join(config.REPOS)}, or '{ALL_REPOS}')")

    return repo


def describe_settings(settings):
    """One line such as "store=faiss, candidates=50, docs=off" for reports."""

    if not settings:

        return ""

    parts = [f"{key}={value}" for key, value in settings.items() if value is not None]

    return ", ".join(parts)


def corpus_label(repo=None):
    """"Ushahidi `78f81b4b`" / "tasking_manager `96c0c17f`": the evaluated repository at its pinned commit, for the reports."""

    name = repo or config.DEFAULT_REPO

    if name == ALL_REPOS:

        return "all repositories"

    commit = str(config.REPOS.get(name, {}).get("commit") or "")

    return f"{'Ushahidi' if name == 'ushahidi' else name} `{commit[:8]}`"


def render_markdown(summaries, latency, rows, systems, when, label=None, settings=None, llm_model=None, repo=None):
    """Human-readable summary of one run. The model is named only when the LLM was used."""

    llm_text = f"LLM `{llm_model or config.GROQ_MODEL}`" if "llm" in systems else "LLM (not used)"

    lines = [
        f"# Retrieval evaluation — {when}" + (f" — {label}" if label else ""),
        "",
        f"{len(rows)} questions, top {K}, {corpus_label(repo)}, {llm_text}",
        "",
    ]

    if settings:

        lines += [f"Settings: {describe_settings(settings)}", ""]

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

    lines += [
        "",
        f"Latency per question: mean {latency['mean_s']:.1f} s, max {latency['max_s']:.1f} s "
        f"(target from the brief: under 60 s).",
        "",
        "## Per question (rank of first correct file; `-` = not in top 10)",
        "",
        "| # | " + " | ".join(systems) + " | question |",
        "|---|" + "---|" * len(systems) + "---|",
    ]

    for i, row in enumerate(rows, 1):

        cells = " | ".join(str(row[s] or "-") for s in systems)

        lines.append(f"| {i} | {cells} | {row['question']} |")

    return "\n".join(lines) + "\n"


# ============================================================
# Evaluation run
# ============================================================

def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--no-llm", action="store_true", help="do not evaluate LLM reranking")

    parser.add_argument("--output", help="write per-question results to this JSON file (default: reports/eval/)")

    parser.add_argument("--questions", help="only these 1-based question numbers, e.g. 23,25,28 (default: all)")

    parser.add_argument("--pause", type=float, default=0.0, help="seconds to wait between questions (keeps LLM runs under Groq's per-minute limits)")

    parser.add_argument("--store", choices=("chroma", "faiss"), default=None, help="vector store (default: config.VECTOR_STORE)")

    parser.add_argument("--candidates", type=int, default=None, help="vector candidates per question (default: retrieval.CANDIDATES)")

    parser.add_argument("--rerank-top-k", type=int, default=None, help="hybrid results the LLM reranks (default: config.RERANK_TOP_K)")

    parser.add_argument("--no-query-instruction", action="store_true", help="embed the question without the BGE query instruction")

    parser.add_argument("--no-docs", action="store_true", help="leave markdown chunks out of the candidates")

    parser.add_argument("--repo", default=None,
                        help=f"only chunks of this repository (default: config.DEFAULT_REPO = {config.DEFAULT_REPO}, "
                             f"like the API; '{ALL_REPOS}' = every repository)")

    parser.add_argument("--questions-file", default=None,
                        help="benchmark JSON to use (default: eval/questions.json for Ushahidi, eval/questions_<repo>.json for another --repo)")

    parser.add_argument("--intent", action="store_true", help="route each question by type (intent.detect_intent): type bonus in the hybrid score")

    parser.add_argument("--label", default=None, help="free text stored with the results (e.g. 'phase6 baseline')")

    parser.add_argument("--model", default=None, help="LLM model id for the reranker (default: config.GROQ_MODEL)")

    args = parser.parse_args(argv)

    repo = repo_option(parser, args.repo)

    from retrieval import get_retriever

    retriever = get_retriever()

    if args.store:

        retriever.use_store(args.store)

    settings = {
        "store": retriever.vector_store,
        "candidates": args.candidates,
        "rerank_top_k": args.rerank_top_k,
        "query_instruction": not args.no_query_instruction,
        "docs": not args.no_docs,
        "repo": repo or ALL_REPOS,
    }

    if args.intent:

        settings["intent"] = "routed"

    search_options = {
        "repo": repo,
        "candidates": args.candidates,
        "rerank_top_k": args.rerank_top_k,
        "use_query_instruction": False if args.no_query_instruction else None,
        "include_docs": not args.no_docs,
    }

    if args.model:

        search_options["model"] = args.model

    use_llm = not args.no_llm and bool(config.groq_api_keys())

    systems = ["semantic", "hybrid"] + (["llm"] if use_llm else [])

    source = Path(args.questions_file) if args.questions_file else questions_file(repo)

    if not source.is_file():

        parser.error(f"no benchmark for repository {repo or ALL_REPOS!r}: {source} does not exist")

    settings["questions"] = source.name

    questions = load_questions(source)

    numbers = [int(n) for n in args.questions.split(",")] if args.questions else list(range(1, len(questions) + 1))

    questions = [(n, questions[n - 1]) for n in numbers]

    ranks = {system: [] for system in systems}

    rows = []

    seconds = []

    print(f"Evaluating {len(questions)} questions: {', '.join(systems)}  [{describe_settings(settings)}]\n")

    llm_models = set()

    for position, (i, item) in enumerate(questions):

        if args.pause and position:

            time.sleep(args.pause)

        started = time.perf_counter()

        if args.intent:

            from intent import detect_intent

            search_options["intent"] = detect_intent(item["question"])["intent"]

        retrieval = retriever.search(item["question"], use_llm=use_llm, **search_options)

        if retrieval.get("llm_model"):

            llm_models.add(retrieval["llm_model"])

        elapsed = time.perf_counter() - started

        seconds.append(elapsed)

        orderings = {
            "semantic": retrieval["semantic"],
            "hybrid": retrieval["hybrid"],
            "llm": retrieval["final"],
        }

        row = {"number": i, "question": item["question"], "category": item["category"], "seconds": round(elapsed, 2)}

        for system in systems:

            rank = first_relevant_rank(orderings[system], item["relevant"])

            ranks[system].append(rank)

            row[system] = rank

        if use_llm:

            # A failed rerank (rate limit, model error) silently keeps the
            # hybrid order; record it so model comparisons stay honest
            row["llm_used"] = bool(retrieval["llm_used"])

            row["llm_model"] = retrieval.get("llm_model")

        top = orderings[systems[-1]][0]

        row["top_result"] = f"{top['source']}:{top['start_line']}"

        rows.append(row)

        cells = "  ".join(f"{s}={row[s] or '-':>2}" for s in systems)

        print(f"{i:>2}. {cells}  {elapsed:4.1f}s  {item['question']}")

        if use_llm and not retrieval["llm_used"]:

            print("    (LLM rerank unavailable for this query, hybrid order used)")

    # --------------------------------------------------------
    # Summary
    # --------------------------------------------------------

    summaries = {system: summarize(ranks[system]) for system in systems}

    if use_llm:

        # Questions where the LLM reranked vs. fell back to the hybrid order
        summaries["llm"]["reranked"] = sum(1 for row in rows if row.get("llm_used"))

        summaries["llm"]["fallbacks"] = sum(1 for row in rows if not row.get("llm_used"))

    latency = {"mean_s": sum(seconds) / len(seconds), "max_s": max(seconds)}

    print("\n" + "=" * 70)
    print(f"RESULTS (top {K}, {len(questions)} questions, {corpus_label(repo or ALL_REPOS).replace('`', '')})")
    print("=" * 70)
    print(f"{'system':<10}{'MRR@10':>10}" + "".join(f"{'Hit@' + str(n):>10}" for n in HIT_LEVELS))

    for system, s in summaries.items():

        print(f"{system:<10}{s['mrr']:>10.3f}" + "".join(f"{s[f'hit@{n}']:>9.1f}%" for n in HIT_LEVELS))

    print(f"\nLatency: mean {latency['mean_s']:.1f} s, max {latency['max_s']:.1f} s per question")

    if not use_llm:

        print("LLM reranking not evaluated (no Groq key or --no-llm).")

    # --------------------------------------------------------
    # Persist (never only on screen)
    # --------------------------------------------------------

    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    stamp = datetime.datetime.now().strftime("%Y-%m-%d-%H%M")

    # The model is recorded only when the LLM actually reranked something
    llm_model = ", ".join(sorted(llm_models)) if (use_llm and llm_models) else None

    output = Path(args.output) if args.output else REPORTS_DIR / f"{stamp}-{'-'.join(systems)}.json"

    output.parent.mkdir(parents=True, exist_ok=True)

    with open(output, "w", encoding="utf-8") as file:

        json.dump({
            "when": when,
            "label": args.label,
            "ushahidi_commit": config.USHAHIDI_COMMIT,
            "repo": repo or ALL_REPOS,
            "commit": str(config.REPOS.get(repo or "", {}).get("commit") or ""),
            "settings": settings,
            "llm_model": llm_model,
            "summary": summaries,
            "latency": latency,
            "questions": rows,
        }, file, indent=2)

    print("\nResults written to", output)

    if not args.output:

        latest = REPORTS_DIR / "latest.md"

        with open(latest, "w", encoding="utf-8") as file:

            file.write(render_markdown(summaries, latency, rows, systems, when, label=args.label, settings=settings, llm_model=llm_model,
                                       repo=repo or ALL_REPOS))

        print("Summary written to", latest)


if __name__ == "__main__":

    main()
