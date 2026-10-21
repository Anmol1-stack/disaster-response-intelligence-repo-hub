"""
Retrieval ablation study (no LLM): which retrieval design choices change
accuracy on the 33-question benchmark, and what each one costs.

Configurations (each compared on the semantic AND the hybrid ordering):
  store        chroma (HNSW, approximate) vs faiss (IndexFlatIP, exact)
  candidates   10 / 30 / 50 vector candidates
  docs         with / without markdown chunks
  instruction  with / without the BGE query instruction
  repo         filter repo=ushahidi vs no filter (needs the "self" repo
               indexed to make a difference)

Writes reports/rag-ablation-<date>.md and .json (MRR@10, Hit@1/3/5,
per-query latency per configuration, and findings written from the
numbers). Runs inside the Docker image against the real database:

    docker run --rm --entrypoint "" -w /app/rag -v .../rag:/app/rag \\
        -v .../rag/chroma_db:/data/chroma_db -v .../reports:/app/reports \\
        disaster-response-rag:phase6 python tools/rag_ablation.py
"""

import argparse
import datetime
import json
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import config  # noqa: E402
from evaluate import HIT_LEVELS, K, first_relevant_rank, load_questions, summarize  # noqa: E402


REPORTS_DIR = config.PROJECT_DIR / "reports"

SYSTEMS = ("semantic", "hybrid")


# ============================================================
# 1. Configurations
# ============================================================

def default_configurations(candidates=30, repo=config.DEFAULT_REPO):
    """
    Ordered list of (name, group, search kwargs, store). The first entry
    is the baseline every other one is compared against.
    """

    return [
        ("baseline (chroma, 30 cand., docs, instruction, all repos)", "baseline", {"candidates": candidates}, "chroma"),
        ("store=faiss", "store", {"candidates": candidates}, "faiss"),
        ("candidates=10", "candidates", {"candidates": 10}, "chroma"),
        ("candidates=50", "candidates", {"candidates": 50}, "chroma"),
        ("no doc chunks", "docs", {"candidates": candidates, "include_docs": False}, "chroma"),
        ("no query instruction", "instruction", {"candidates": candidates, "use_query_instruction": False}, "chroma"),
        (f"repo={repo}", "repo", {"candidates": candidates, "repo": repo}, "chroma"),
    ]


# ============================================================
# 2. Measurement
# ============================================================

def run_configuration(retriever, questions, search_kwargs, store):
    """Ranks per system, per-question latency and the retriever's timings for one configuration."""

    retriever.use_store(store)

    ranks = {system: [] for system in SYSTEMS}

    seconds, query_ms, rows = [], [], []

    for item in questions:

        started = time.perf_counter()

        retrieval = retriever.search(item["question"], use_llm=False, **search_kwargs)

        seconds.append(time.perf_counter() - started)

        query_ms.append(retrieval["timings"].get("query_ms", 0))

        row = {"question": item["question"]}

        for system in SYSTEMS:

            rank = first_relevant_rank(retrieval[system], item["relevant"])

            ranks[system].append(rank)

            row[system] = rank

        top = retrieval["hybrid"][0] if retrieval["hybrid"] else None

        row["top"] = f"{top['source']}:{top['start_line']}" if top else None

        rows.append(row)

    return {
        "summary": {system: summarize(ranks[system]) for system in SYSTEMS},
        "latency": {
            "mean_s": statistics.mean(seconds),
            "median_s": statistics.median(seconds),
            "max_s": max(seconds),
            "vector_query_mean_ms": statistics.mean(query_ms),
            "vector_query_max_ms": max(query_ms),
        },
        "ranks": ranks,
        "rows": rows,
    }


def run_ablation(retriever, questions, configurations, progress=print):

    results = []

    for name, group, kwargs, store in configurations:

        progress(f"\n== {name} ==")

        started = time.perf_counter()

        measured = run_configuration(retriever, questions, kwargs, store)

        measured.update({
            "name": name,
            "group": group,
            "store": store,
            "search": kwargs,
            "elapsed_s": round(time.perf_counter() - started, 1),
            "faiss_build_ms": getattr(getattr(retriever, "_faiss", None), "build_ms", None) if store == "faiss" else None,
        })

        for system in SYSTEMS:

            s = measured["summary"][system]

            progress(f"  {system:<9} MRR@10 {s['mrr']:.3f}  " + "  ".join(f"Hit@{n} {s[f'hit@{n}']:5.1f}%" for n in HIT_LEVELS))

        progress(f"  latency mean {measured['latency']['mean_s']:.2f} s, vector query mean {measured['latency']['vector_query_mean_ms']:.0f} ms")

        results.append(measured)

    retriever.use_store("chroma")

    return results


# ============================================================
# 3. Findings written from the numbers
# ============================================================

def changed_questions(base_ranks, other_ranks):
    """(improved, worsened) question numbers between two rank lists (None = not found, treated as rank K+1)."""

    improved, worsened = [], []

    for number, (a, b) in enumerate(zip(base_ranks, other_ranks, strict=True), 1):

        a = a or K + 1

        b = b or K + 1

        if b < a:

            improved.append(number)

        elif b > a:

            worsened.append(number)

    return improved, worsened


def describe_delta(base, other, system="hybrid"):

    b = base["summary"][system]

    o = other["summary"][system]

    delta_mrr = o["mrr"] - b["mrr"]

    delta_hit1 = o["hit@1"] - b["hit@1"]

    improved, worsened = changed_questions(base["ranks"][system], other["ranks"][system])

    return delta_mrr, delta_hit1, improved, worsened


def write_findings(results):
    """
    Sentences derived from the measured numbers (no hand-written claims):
    each compares a configuration with the baseline on the hybrid ordering
    and names the questions that moved.
    """

    base = results[0]

    by_name = {r["name"]: r for r in results}

    lines = []

    def pct(value):

        return f"{value:+.1f} pp"

    semantic, hybrid = base["summary"]["semantic"], base["summary"]["hybrid"]

    lines.append(
        f"Baseline (Chroma, 30 candidates): hybrid scoring moves MRR@10 from {semantic['mrr']:.3f} (semantic) to "
        f"{hybrid['mrr']:.3f} and Hit@1 from {semantic['hit@1']:.1f}% to {hybrid['hit@1']:.1f}%, so the identifier/"
        f"structural bonuses on top of the cosine score {'help' if hybrid['mrr'] > semantic['mrr'] else 'do not help'} "
        f"on this question set."
    )

    faiss = by_name.get("store=faiss")

    if faiss:

        d_mrr, d_hit1, improved, worsened = describe_delta(base, faiss)

        same = not improved and not worsened

        lines.append(
            f"FAISS (exact IndexFlatIP over the same stored vectors) vs Chroma HNSW: hybrid MRR@10 {faiss['summary']['hybrid']['mrr']:.3f} "
            f"vs {hybrid['mrr']:.3f} ({d_mrr:+.3f}); "
            + ("every question keeps its rank, so Chroma's approximate index loses nothing on this collection"
               if same else f"{len(improved)} question(s) improved and {len(worsened)} worsened ({improved + worsened}), i.e. the HNSW approximation changes the candidate set at the margin")
            + f". Mean vector-query time {faiss['latency']['vector_query_mean_ms']:.0f} ms (FAISS) vs "
            f"{base['latency']['vector_query_mean_ms']:.0f} ms (Chroma); the FAISS index took {faiss['faiss_build_ms']} ms to build "
            f"from the stored embeddings. End-to-end latency is dominated by embedding the question "
            f"({base['latency']['mean_s']:.2f} s vs {faiss['latency']['mean_s']:.2f} s per question)."
        )

    c10, c50 = by_name.get("candidates=10"), by_name.get("candidates=50")

    if c10 and c50:

        d10 = describe_delta(base, c10)

        d50 = describe_delta(base, c50)

        lost10 = sum(1 for a, b in zip(base["ranks"]["hybrid"], c10["ranks"]["hybrid"], strict=True) if a and not b)

        hit3_10 = c10["summary"]["hybrid"]["hit@3"] - hybrid["hit@3"]

        lines.append(
            f"Candidates: 10 -> hybrid MRR@10 {c10['summary']['hybrid']['mrr']:.3f} ({d10[0]:+.3f}, Hit@1 {pct(d10[1])}, Hit@3 {pct(hit3_10)}, "
            f"{len(d10[2])} up / {len(d10[3])} down, {lost10} question(s) leave the top 10); 50 -> {c50['summary']['hybrid']['mrr']:.3f} "
            f"({d50[0]:+.3f}, Hit@1 {pct(d50[1])}, {len(d50[2])} up / {len(d50[3])} down). "
            + ("With only 10 neighbours fewer far-away chunks can collect identifier bonuses and overtake the right one, which lifts MRR, "
               "but the hybrid stage can only promote what the vector stage returned, so questions whose answer sits at vector rank 11-30 are lost. "
               if d10[0] > 0.005 and lost10 else
               "Fewer candidates cost accuracy because the hybrid bonuses can only promote chunks the vector search returned. "
               if d10[0] < -0.005 else "Fewer candidates make no measurable difference. ")
            + ("Going to 50 changes nothing: the relevant chunk is already among the first 30 neighbours whenever it is found at all."
               if abs(d50[0]) < 0.005 else
               f"Going to 50 {'helps' if d50[0] > 0 else 'hurts'}: the extra far neighbours "
               f"{'carry identifier bonuses that place them correctly' if d50[0] > 0 else 'collect identifier bonuses that push them above the right chunk'}.")
        )

    nodocs = by_name.get("no doc chunks")

    repo = next((r for r in results if r["group"] == "repo"), None)

    same_questions = False

    if nodocs:

        d_mrr, d_hit1, improved, worsened = describe_delta(base, nodocs)

        if repo:

            r_improved, r_worsened = describe_delta(base, repo)[2:]

            same_questions = bool(improved) and (improved, worsened) == (r_improved, r_worsened)

        lines.append(
            f"Without markdown chunks: hybrid MRR@10 {nodocs['summary']['hybrid']['mrr']:.3f} ({d_mrr:+.3f}, Hit@1 {pct(d_hit1)}; "
            f"{len(improved)} up / {len(worsened)} down, questions {improved + worsened}); semantic MRR@10 {nodocs['summary']['semantic']['mrr']:.3f} "
            f"vs {semantic['mrr']:.3f}. "
            + ("Documentation sections compete with code for the top slots on these questions, so excluding them helps when the ground truth is a code file."
               if d_mrr > 0.005 else
               "Documentation chunks do not displace the right code on this benchmark, so keeping them costs nothing and keeps the docs searchable."
               if abs(d_mrr) <= 0.005 else
               "Some ground-truth files are documentation sections; dropping docs loses them.")
        )

    noinstr = by_name.get("no query instruction")

    if noinstr:

        d_mrr, d_hit1, improved, worsened = describe_delta(base, noinstr)

        d_sem = noinstr["summary"]["semantic"]["mrr"] - semantic["mrr"]

        lines.append(
            f"Without the BGE query instruction: semantic MRR@10 {noinstr['summary']['semantic']['mrr']:.3f} ({d_sem:+.3f}) but hybrid "
            f"{noinstr['summary']['hybrid']['mrr']:.3f} ({d_mrr:+.3f}, Hit@1 {pct(d_hit1)}, Hit@3 "
            f"{pct(noinstr['summary']['hybrid']['hit@3'] - hybrid['hit@3'])}; {len(improved)} up / {len(worsened)} down). "
            + ("The two stages disagree: the plain question embeds closer to code that quotes the same identifiers (semantic up), "
               "yet the resulting candidate set gives the identifier bonuses less to work with (hybrid down), so the instruction stays on."
               if d_sem > 0.005 and d_mrr < -0.005 else
               "The instruction prefix the model was trained with matters: dropping it moves the query embedding away from the code passages."
               if d_mrr < -0.005 else
               "The instruction prefix makes no measurable difference for these code questions."
               if abs(d_mrr) <= 0.005 else
               "Dropping the instruction helps: questions that quote identifiers verbatim match code better as plain text.")
        )

    if repo:

        d_mrr, d_hit1, improved, worsened = describe_delta(base, repo)

        lines.append(
            f"Repository filter ({repo['name']}): hybrid MRR@10 {repo['summary']['hybrid']['mrr']:.3f} ({d_mrr:+.3f}, Hit@1 {pct(d_hit1)}; "
            f"{len(improved)} up / {len(worsened)} down, questions {improved + worsened}); semantic MRR@10 {repo['summary']['semantic']['mrr']:.3f}; "
            f"vector query mean {repo['latency']['vector_query_mean_ms']:.0f} ms vs {base['latency']['vector_query_mean_ms']:.0f} ms unfiltered "
            f"(Chroma's filtered HNSW search is slower, still far below 1 s). "
            + ("Exactly the same questions move as with 'no doc chunks': the chunks that displaced Ushahidi code were markdown chunks of the "
               "second repository (this project's own reports quote the benchmark questions), so the repository filter - which the API applies "
               "by default (config.DEFAULT_REPO) - removes the cross-repository noise without giving up documentation search."
               if same_questions else
               "Chunks of the second repository were taking candidate slots from Ushahidi questions; the filter removes that cross-repository noise."
               if d_mrr > 0.005 else
               "The second repository's chunks never outrank Ushahidi code on Ushahidi questions, so the filter is a navigation aid, not an accuracy fix."
               if abs(d_mrr) <= 0.005 else
               "Filtering lost ground-truth files; check that every Ushahidi chunk carries the repo tag.")
        )

    best = max(results, key=lambda r: r["summary"]["hybrid"]["mrr"])

    lines.append(
        f"Best hybrid MRR@10 in this study: {best['summary']['hybrid']['mrr']:.3f} ({best['name']}; Hit@1 {best['summary']['hybrid']['hit@1']:.1f}%, "
        f"Hit@5 {best['summary']['hybrid']['hit@5']:.1f}%). Every configuration answers in well under the 60 s target "
        f"(slowest mean {max(r['latency']['mean_s'] for r in results):.2f} s, max {max(r['latency']['max_s'] for r in results):.2f} s per question), "
        f"so accuracy, not latency, decides the production setting: Chroma, 30 candidates, docs kept, instruction on, repository filter on by default."
    )

    return lines


# ============================================================
# 4. Report
# ============================================================

def render_markdown(results, findings, when, questions, stats):

    lines = [
        f"# RAG retrieval ablation — {when}",
        "",
        f"{len(questions)} questions, top {K}, no LLM. Collection `{config.COLLECTION_NAME}`: "
        + ", ".join(f"{name} {info['chunks']} chunks ({info.get('commit', '')[:8]})" for name, info in sorted(stats.get("repos", {}).items()))
        + f"; total {stats.get('chunks')}. Embedding model `{config.EMBEDDING_MODEL}`.",
        "",
        "## Results",
        "",
        "| configuration | store | semantic MRR@10 | hybrid MRR@10 | "
        + " | ".join(f"hybrid Hit@{n}" for n in HIT_LEVELS)
        + " | mean s/question | vector query ms | max s |",
        "|---|---|---|---|" + "---|" * len(HIT_LEVELS) + "---|---|---|",
    ]

    for r in results:

        h = r["summary"]["hybrid"]

        lines.append(
            f"| {r['name']} | {r['store']} | {r['summary']['semantic']['mrr']:.3f} | {h['mrr']:.3f} | "
            + " | ".join(f"{h[f'hit@{n}']:.1f}%" for n in HIT_LEVELS)
            + f" | {r['latency']['mean_s']:.2f} | {r['latency']['vector_query_mean_ms']:.0f} | {r['latency']['max_s']:.2f} |"
        )

    lines += ["", "## Findings", ""]

    lines += [f"{i}. {text}" for i, text in enumerate(findings, 1)]

    lines += [
        "",
        "## Per question (rank of first correct file in the hybrid ordering; `-` = not in top 10)",
        "",
        "| # | " + " | ".join(r["name"].split(" (")[0] for r in results) + " | question |",
        "|---|" + "---|" * len(results) + "---|",
    ]

    for index, item in enumerate(questions):

        cells = " | ".join(str(r["rows"][index]["hybrid"] or "-") for r in results)

        lines.append(f"| {index + 1} | {cells} | {item['question']} |")

    return "\n".join(lines) + "\n"


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--questions", help="only these 1-based question numbers, e.g. 1,2,3")

    parser.add_argument("--repo", default=config.DEFAULT_REPO, help="repository for the filter configuration")

    parser.add_argument("--output-dir", default=str(REPORTS_DIR), help="where to write rag-ablation-<date>.md/.json")

    args = parser.parse_args(argv)

    from retrieval import get_retriever

    retriever = get_retriever()

    questions = load_questions()

    if args.questions:

        questions = [questions[int(n) - 1] for n in args.questions.split(",")]

    stats = retriever.stats()

    print(f"Collection: {stats['chunks']} chunks; repos: " + ", ".join(f"{k}={v['chunks']}" for k, v in stats["repos"].items()))

    results = run_ablation(retriever, questions, default_configurations(repo=args.repo))

    findings = write_findings(results)

    when = datetime.datetime.now().strftime("%Y-%m-%d %H:%M")

    stamp = datetime.datetime.now().strftime("%Y-%m-%d")

    output_dir = Path(args.output_dir)

    output_dir.mkdir(parents=True, exist_ok=True)

    json_path = output_dir / f"rag-ablation-{stamp}.json"

    md_path = output_dir / f"rag-ablation-{stamp}.md"

    with open(json_path, "w", encoding="utf-8") as file:

        json.dump({
            "when": when,
            "questions": len(questions),
            "k": K,
            "collection": {"chunks": stats["chunks"], "repos": stats["repos"]},
            "embedding_model": config.EMBEDDING_MODEL,
            "configurations": results,
            "findings": findings,
        }, file, indent=2)

    with open(md_path, "w", encoding="utf-8") as file:

        file.write(render_markdown(results, findings, when, questions, stats))

    print("\n".join(["", "FINDINGS", *findings, "", f"Written: {md_path}", f"         {json_path}"]))

    return results


if __name__ == "__main__":

    main()
