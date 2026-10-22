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

    python tools/rag_ablation.py --from-json ../reports/rag-ablation-2026-10-21.json
        # rewrite the findings and the Markdown of a saved run (no database,
        # no measurement), e.g. after a change of the wording rules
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

    seconds, query_ms, embed_ms, rows = [], [], [], []

    for item in questions:

        started = time.perf_counter()

        retrieval = retriever.search(item["question"], use_llm=False, **search_kwargs)

        seconds.append(time.perf_counter() - started)

        query_ms.append(retrieval["timings"].get("query_ms", 0))

        embed_ms.append(retrieval["timings"].get("embed_ms", 0))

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
            # Embedding the question (BGE on CPU), measured by the retriever
            "embed_mean_ms": statistics.mean(embed_ms),
            "embed_max_ms": max(embed_ms),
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
#
# Every sentence is chosen by the measured numbers, including the
# questions that moved: "changes nothing" is only written when no
# question changed its rank (2026-10-21: the first report said it for
# candidates=50 while q18, q24 and q26 moved down at equal MRR).

NO_CHANGE = 0.005    # |delta MRR@10| below this counts as no net change

STORE_NAMES = {"chroma": "Chroma", "faiss": "FAISS"}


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


def rank_moves(base_ranks, other_ranks):
    """[(question number, base rank, other rank)] for every question whose rank changed (None = not in the top K)."""

    return [
        (number, a, b)
        for number, (a, b) in enumerate(zip(base_ranks, other_ranks, strict=True), 1)
        if (a or K + 1) != (b or K + 1)
    ]


def format_moves(moved):
    """"q18 9->10, q24 9->-" ("-" = not in the top K)."""

    return ", ".join(f"q{number} {a or '-'}->{b or '-'}" for number, a, b in moved)


def describe_delta(base, other, system="hybrid"):

    b = base["summary"][system]

    o = other["summary"][system]

    delta_mrr = o["mrr"] - b["mrr"]

    delta_hit1 = o["hit@1"] - b["hit@1"]

    improved, worsened = changed_questions(base["ranks"][system], other["ranks"][system])

    return delta_mrr, delta_hit1, improved, worsened


def no_net_change(moved, delta_mrr, unchanged_text):
    """
    The sentence for |delta MRR| < NO_CHANGE: `unchanged_text` only when no
    question moved, otherwise the moves and why they cancel out.
    """

    if not moved:

        return unchanged_text

    up = sum(1 for _, a, b in moved if (b or K + 1) < (a or K + 1))

    down = len(moved) - up

    counts = " and ".join(text for text in (f"{up} up" if up else "", f"{down} down" if down else "") if text)

    top = min(rank for _, a, b in moved for rank in (a, b) if rank)

    why = ("the moves up and down cancel out" if up and down else
           f"every move is at rank {top} or lower, where 1/rank changes little")

    return (f"{len(moved)} question(s) move ({counts}: {format_moves(moved)}), a net MRR change of only "
            f"{delta_mrr:+.3f}: {why}.")


def service_configuration(results):
    """
    The measured configuration that equals what the service runs with
    (config.VECTOR_STORE, retrieval.CANDIDATES, docs and query
    instruction on, config.DEFAULT_REPO), or None.
    """

    from retrieval import CANDIDATES

    wanted = {"store": config.VECTOR_STORE, "candidates": CANDIDATES, "docs": True, "instruction": True, "repo": config.DEFAULT_REPO}

    for result in results:

        search = result.get("search") or {}

        measured = {
            "store": result.get("store"),
            "candidates": search.get("candidates") or CANDIDATES,
            "docs": search.get("include_docs", True) is not False,
            "instruction": search.get("use_query_instruction") is not False,
            "repo": search.get("repo"),
        }

        if measured == wanted:

            return result

    return None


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
        f"Baseline ({STORE_NAMES.get(base['store'], base['store'])}, {base['search'].get('candidates', '?')} candidates): "
        f"hybrid scoring moves MRR@10 from {semantic['mrr']:.3f} (semantic) to "
        f"{hybrid['mrr']:.3f} and Hit@1 from {semantic['hit@1']:.1f}% to {hybrid['hit@1']:.1f}%, so the identifier/"
        f"structural bonuses on top of the cosine score {'help' if hybrid['mrr'] > semantic['mrr'] else 'do not help'} "
        f"on this question set."
    )

    faiss = by_name.get("store=faiss")

    if faiss:

        d_mrr, d_hit1, improved, worsened = describe_delta(base, faiss)

        same = not improved and not worsened

        latency = (f"End-to-end {base['latency']['mean_s']:.2f} s (Chroma) vs {faiss['latency']['mean_s']:.2f} s (FAISS) "
                   f"per question")

        if "embed_mean_ms" in base["latency"]:

            embed, total = base["latency"]["embed_mean_ms"], base["latency"]["mean_s"] * 1000

            latency += (f"; embedding the question takes {embed:.0f} ms of the {total:.0f} ms "
                        f"({100 * embed / total:.0f}%) and the vector query {base['latency']['vector_query_mean_ms']:.0f} ms"
                        if total else "")

        lines.append(
            f"FAISS (exact IndexFlatIP over the same stored vectors) vs Chroma HNSW: hybrid MRR@10 {faiss['summary']['hybrid']['mrr']:.3f} "
            f"vs {hybrid['mrr']:.3f} ({d_mrr:+.3f}); "
            + ("every question keeps its rank, so Chroma's approximate index loses nothing on this collection"
               if same else f"{len(improved)} question(s) improved and {len(worsened)} worsened ({improved + worsened}), i.e. the HNSW approximation changes the candidate set at the margin")
            + f". Mean vector-query time {faiss['latency']['vector_query_mean_ms']:.0f} ms (FAISS) vs "
            f"{base['latency']['vector_query_mean_ms']:.0f} ms (Chroma); the FAISS index took {faiss['faiss_build_ms']} ms to build "
            f"from the stored embeddings. {latency}."
        )

    c10, c50 = by_name.get("candidates=10"), by_name.get("candidates=50")

    if c10 and c50:

        d10 = describe_delta(base, c10)

        d50 = describe_delta(base, c50)

        moved10 = rank_moves(base["ranks"]["hybrid"], c10["ranks"]["hybrid"])

        moved50 = rank_moves(base["ranks"]["hybrid"], c50["ranks"]["hybrid"])

        lost10 = sum(1 for a, b in zip(base["ranks"]["hybrid"], c10["ranks"]["hybrid"], strict=True) if a and not b)

        hit3_10 = c10["summary"]["hybrid"]["hit@3"] - hybrid["hit@3"]

        if abs(d10[0]) < NO_CHANGE:

            ten = "Ten candidates: " + no_net_change(moved10, d10[0], "every question keeps its rank.") + " "

        elif d10[0] > 0 and lost10:

            ten = ("With only 10 neighbours fewer far-away chunks can collect identifier bonuses and overtake the right one, which lifts MRR, "
                   "but the hybrid stage can only promote what the vector stage returned, so questions whose answer sits at vector rank 11-30 are lost. ")

        elif d10[0] > 0:

            ten = f"Ten candidates help ({format_moves(moved10)}) and no question leaves the top 10. "

        else:

            ten = ("Fewer candidates cost accuracy because the hybrid bonuses can only promote chunks the vector search returned "
                   f"({format_moves(moved10)}). ")

        lost50 = [number for number, a, b in moved50 if a and not b]

        gained50 = [number for number, a, b in moved50 if b and not a]

        if abs(d50[0]) < NO_CHANGE:

            fifty = "Going to 50: " + no_net_change(
                moved50, d50[0],
                "every question keeps its rank; no relevant chunk missing at 30 candidates is found among the extra 20.",
            )

        elif d50[0] > 0:

            fifty = (f"Going to 50 helps ({format_moves(moved50)})"
                     + (f": {len(gained50)} question(s) enter the top 10 only with the extra neighbours." if gained50 else "."))

        else:

            fifty = (f"Going to 50 hurts ({format_moves(moved50)}): more far-away chunks collect identifier bonuses and outrank the right one"
                     + (f"; {len(lost50)} question(s) leave the top 10." if lost50 else "."))

        lines.append(
            f"Candidates: 10 -> hybrid MRR@10 {c10['summary']['hybrid']['mrr']:.3f} ({d10[0]:+.3f}, Hit@1 {pct(d10[1])}, Hit@3 {pct(hit3_10)}, "
            f"{len(d10[2])} up / {len(d10[3])} down, {lost10} question(s) leave the top 10); 50 -> {c50['summary']['hybrid']['mrr']:.3f} "
            f"({d50[0]:+.3f}, Hit@1 {pct(d50[1])}, {len(d50[2])} up / {len(d50[3])} down). "
            + ten + fifty
        )

    nodocs = by_name.get("no doc chunks")

    repo = next((r for r in results if r["group"] == "repo"), None)

    same_questions = False

    if nodocs:

        d_mrr, d_hit1, improved, worsened = describe_delta(base, nodocs)

        moved = rank_moves(base["ranks"]["hybrid"], nodocs["ranks"]["hybrid"])

        if repo:

            r_improved, r_worsened = describe_delta(base, repo)[2:]

            same_questions = bool(improved) and (improved, worsened) == (r_improved, r_worsened)

        lines.append(
            f"Without markdown chunks: hybrid MRR@10 {nodocs['summary']['hybrid']['mrr']:.3f} ({d_mrr:+.3f}, Hit@1 {pct(d_hit1)}; "
            f"{len(improved)} up / {len(worsened)} down, questions {improved + worsened}); semantic MRR@10 {nodocs['summary']['semantic']['mrr']:.3f} "
            f"vs {semantic['mrr']:.3f}. "
            + ("Documentation sections compete with code for the top slots on these questions, so excluding them helps when the ground truth is a code file."
               if d_mrr >= NO_CHANGE else
               no_net_change(moved, d_mrr, "Documentation chunks do not displace the right code on this benchmark, so keeping them costs "
                                           "nothing and keeps the docs searchable.")
               if abs(d_mrr) < NO_CHANGE else
               "Some ground-truth files are documentation sections; dropping docs loses them.")
        )

    noinstr = by_name.get("no query instruction")

    if noinstr:

        d_mrr, d_hit1, improved, worsened = describe_delta(base, noinstr)

        moved = rank_moves(base["ranks"]["hybrid"], noinstr["ranks"]["hybrid"])

        d_sem = noinstr["summary"]["semantic"]["mrr"] - semantic["mrr"]

        lines.append(
            f"Without the BGE query instruction: semantic MRR@10 {noinstr['summary']['semantic']['mrr']:.3f} ({d_sem:+.3f}) but hybrid "
            f"{noinstr['summary']['hybrid']['mrr']:.3f} ({d_mrr:+.3f}, Hit@1 {pct(d_hit1)}, Hit@3 "
            f"{pct(noinstr['summary']['hybrid']['hit@3'] - hybrid['hit@3'])}; {len(improved)} up / {len(worsened)} down). "
            + ("The two stages disagree: the plain question embeds closer to code that quotes the same identifiers (semantic up), "
               "yet the resulting candidate set gives the identifier bonuses less to work with (hybrid down), so the instruction stays on."
               if d_sem >= NO_CHANGE and d_mrr <= -NO_CHANGE else
               "The instruction prefix the model was trained with matters: dropping it moves the query embedding away from the code passages."
               if d_mrr <= -NO_CHANGE else
               no_net_change(moved, d_mrr, "The instruction prefix makes no difference for these code questions.")
               if abs(d_mrr) < NO_CHANGE else
               "Dropping the instruction helps: questions that quote identifiers verbatim match code better as plain text.")
        )

    if repo:

        d_mrr, d_hit1, improved, worsened = describe_delta(base, repo)

        moved = rank_moves(base["ranks"]["hybrid"], repo["ranks"]["hybrid"])

        filtered_ms, plain_ms = repo["latency"]["vector_query_mean_ms"], base["latency"]["vector_query_mean_ms"]

        lines.append(
            f"Repository filter ({repo['name']}): hybrid MRR@10 {repo['summary']['hybrid']['mrr']:.3f} ({d_mrr:+.3f}, Hit@1 {pct(d_hit1)}; "
            f"{len(improved)} up / {len(worsened)} down, questions {improved + worsened}); semantic MRR@10 {repo['summary']['semantic']['mrr']:.3f}; "
            f"vector query mean {filtered_ms:.0f} ms vs {plain_ms:.0f} ms unfiltered "
            f"(Chroma's filtered HNSW search is {'slower' if filtered_ms > plain_ms else 'not slower'}"
            + (", still far below 1 s). " if filtered_ms < 1000 else "). ")
            + ("Exactly the same questions move as with 'no doc chunks': the chunks that displaced Ushahidi code were markdown chunks of the "
               "second repository (this project's own reports quote the benchmark questions), so the repository filter - which the API applies "
               "by default (config.DEFAULT_REPO) - removes the cross-repository noise without giving up documentation search."
               if same_questions else
               "Chunks of the second repository were taking candidate slots from Ushahidi questions; the filter removes that cross-repository noise."
               if d_mrr >= NO_CHANGE else
               no_net_change(moved, d_mrr, "The second repository's chunks never outrank Ushahidi code on Ushahidi questions, so the filter "
                                           "is a navigation aid, not an accuracy fix.")
               if abs(d_mrr) < NO_CHANGE else
               "Filtering lost ground-truth files; check that every Ushahidi chunk carries the repo tag.")
        )

    best_mrr = max(r["summary"]["hybrid"]["mrr"] for r in results)

    best = [r for r in results if abs(r["summary"]["hybrid"]["mrr"] - best_mrr) < 1e-9]

    slowest_mean = max(r["latency"]["mean_s"] for r in results)

    slowest_max = max(r["latency"]["max_s"] for r in results)

    service = service_configuration(results)

    setting = (f"{STORE_NAMES.get(config.VECTOR_STORE, config.VECTOR_STORE)}, {service['search'].get('candidates') if service else '?'} "
               f"candidates, docs kept, query instruction on, repository filter {config.DEFAULT_REPO}")

    lines.append(
        f"Best hybrid MRR@10 in this study: {best_mrr:.3f} ({', '.join(r['name'] for r in best)}; Hit@1 {best[0]['summary']['hybrid']['hit@1']:.1f}%, "
        f"Hit@5 {best[0]['summary']['hybrid']['hit@5']:.1f}%). "
        + (f"Every configuration answers under the 60 s target (slowest mean {slowest_mean:.2f} s, max {slowest_max:.2f} s per "
           f"question), so latency does not decide between them. "
           if slowest_max < 60 else
           f"The slowest configuration needs up to {slowest_max:.2f} s per question, above the 60 s target. ")
        + (f"The service runs with the project's chosen setting ({setting}; set in config.py / retrieval.py, not chosen by this "
           f"script), which is the '{service['name']}' row: hybrid MRR@10 {service['summary']['hybrid']['mrr']:.3f}"
           + (", the best measured." if service in best else
              f", {best_mrr - service['summary']['hybrid']['mrr']:.3f} below the best.")
           if service else
           "The service's own setting (config.py / retrieval.py) is not among the measured configurations.")
    )

    return lines


# ============================================================
# 4. Report
# ============================================================

def render_markdown(results, findings, when, questions, stats, note=None, collection_name=None, embedding_model=None):

    lines = [
        f"# RAG retrieval ablation — {when}",
        "",
        f"{len(questions)} questions, top {K}, no LLM. Collection `{collection_name or config.COLLECTION_NAME}`: "
        + ", ".join(f"{name} {info['chunks']} chunks ({info.get('commit', '')[:8]})" for name, info in sorted(stats.get("repos", {}).items()))
        + f"; total {stats.get('chunks')}. Embedding model `{embedding_model or config.EMBEDDING_MODEL}`.",
        "",
    ]

    if note:

        lines += [note, ""]

    lines += [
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


def rerender(json_path, md_path=None, progress=print):
    """
    Rewrite the findings and the Markdown report of a saved run from its
    JSON - same measurements, sentences from the current write_findings,
    no database. The JSON's "findings" are replaced to match and
    "findings_rerendered" records when. Returns the findings.
    """

    json_path = Path(json_path)

    data = json.loads(json_path.read_text(encoding="utf-8"))

    results = data["configurations"]

    questions = [{"question": row["question"]} for row in results[0]["rows"]]

    findings = write_findings(results)

    today = datetime.date.today().isoformat()

    note = (f"Findings re-rendered on {today} from `{json_path.name}` with `tools/rag_ablation.py --from-json` "
            f"(wording now chosen from the questions that moved); the measurements are those of the run above.")

    md_path = Path(md_path) if md_path else json_path.with_suffix(".md")

    md_path.write_text(render_markdown(
        results, findings, data["when"], questions, data.get("collection", {}), note=note,
        collection_name=data.get("collection_name"), embedding_model=data.get("embedding_model"),
    ), encoding="utf-8")

    data["findings"] = findings

    data["findings_rerendered"] = today

    json_path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    progress("\n".join(["FINDINGS", *findings, "", f"Written: {md_path}", f"         {json_path} (findings)"]))

    return findings


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--questions", help="only these 1-based question numbers, e.g. 1,2,3")

    parser.add_argument("--repo", default=config.DEFAULT_REPO, help="repository for the filter configuration")

    parser.add_argument("--output-dir", default=str(REPORTS_DIR), help="where to write rag-ablation-<date>.md/.json")

    parser.add_argument("--from-json", metavar="PATH",
                        help="re-render findings + Markdown of a saved rag-ablation JSON instead of measuring")

    args = parser.parse_args(argv)

    if args.from_json:

        return rerender(args.from_json)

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
            "collection_name": config.COLLECTION_NAME,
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
