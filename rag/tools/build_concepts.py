"""
Write the concept briefings (concept map tab) once, into
data/concepts_<repo>.json, from the index-time summaries of each concept's
code. One LLM call per concept (31 for Ushahidi, about 2K tokens each);
--dry-run prints the coverage and the prompts' sizes without any LLM call.

    python tools/build_concepts.py --dry-run
    python tools/build_concepts.py                 # all concepts without a briefing yet
    python tools/build_concepts.py --redo access   # rewrite one concept
    python tools/build_concepts.py --all           # rewrite every concept

The Groq free tier allows ~1,000 output tokens per key per minute, so the
tool pauses between calls; the key chain rotates over the keys. Needs the
vector database (run inside the Docker image) and the Groq keys from .env.
"""

import argparse
import json
import sys
import time
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402
import concepts as concept_map  # noqa: E402


def walk(nodes):
    for node in nodes:
        yield node
        yield from walk(node.get("children", []))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", default=config.DEFAULT_REPO)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--all", action="store_true", help="rewrite every briefing")
    parser.add_argument("--redo", nargs="*", default=[], help="concept ids to rewrite")
    parser.add_argument("--pause", type=float, default=4.0, help="seconds between LLM calls")
    parser.add_argument("--model", default=None)
    args = parser.parse_args()

    import rag_api
    from generator import GenerationError, brief_concept
    from retrieval import get_retriever

    metadata = get_retriever().chunk_metadata(args.repo, types=concept_map.CODE_TYPES + ("doc",))
    tree = concept_map.build_tree(metadata)
    nodes = list(walk(tree))
    ids = [n["id"] for n in nodes]
    patterns = [p for n in concept_map.CONCEPTS for p in concept_map.all_patterns(n)]
    covered = {m["source"] for m in metadata if concept_map.matches(patterns, m.get("source", ""))}
    code_files = {m["source"] for m in metadata if m.get("type") != "doc"}
    print(f"{len(nodes)} concepts; {len(covered & code_files)} of {len(code_files)} code files belong to at least one concept")
    for n in nodes:
        print(f"  {n['id']:24} files {n['files']:4}  chunks {n['chunks']:4}  candidates {len(n['candidates']):2}  docs {len(n['docs'])}")
    uncovered = sorted(code_files - covered)
    print(f"uncovered code files ({len(uncovered)}): " + ", ".join(uncovered[:25]) + (" ..." if len(uncovered) > 25 else ""))

    path = concept_map.briefings_path(args.repo)
    existing = {}
    if path.is_file():
        existing = json.loads(path.read_text(encoding="utf-8")).get("briefings", {})
    todo = [n for n in nodes if args.all or n["id"] in args.redo or n["id"] not in existing]
    print(f"\n{len(existing)} briefings on disk, {len(todo)} to write")
    if args.dry_run:
        import prompts
        for n in todo[:3]:
            text, _ = prompts.render("concept", repository="the Ushahidi platform", language="PHP", concept_name=n["name"], tagline=n["tagline"],
                                     children=", ".join(c["name"] for c in n.get("children", [])) or "none",
                                     other_ids=", ".join(i for i in ids if i != n["id"]), candidates=concept_map.candidates_text(n))
            print(f"  prompt for {n['id']}: {len(text)} chars (~{len(text) // 4} tokens)")
        return

    repo_info = config.REPOS.get(args.repo, {})
    languages = [x for x in repo_info.get("languages", []) if x != "markdown"]
    language = ", ".join(x.upper() if x == "php" else x.capitalize() for x in languages) or "code"
    repository = "the Ushahidi platform" if args.repo == "ushahidi" else f"the {args.repo} repository"
    briefings = dict(existing)
    failed = []
    for position, n in enumerate(todo):
        if position:
            time.sleep(args.pause)
        other = [i for i in ids if i != n["id"]]
        try:
            parsed, raw, version = brief_concept(n, repository=repository, language=language, other_ids=other, model=args.model)
        except GenerationError as error:
            print(f"  {n['id']}: LLM error: {error}")
            failed.append(n["id"])
            continue
        cleaned = concept_map.validate_briefing(parsed, n, set(ids))
        if cleaned is None:
            print(f"  {n['id']}: unusable reply ({raw[:80]!r})")
            failed.append(n["id"])
            continue
        briefings[n["id"]] = {**cleaned, "prompt_version": version, "written": date.today().isoformat()}
        print(f"  {n['id']}: ok ({len(cleaned['start_here'])} start-here, {len(cleaned['connects_to'])} links, {len(cleaned['questions'])} questions)")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"repo": args.repo, "briefings": briefings}, indent=1, ensure_ascii=False), encoding="utf-8")
    try:
        from llm import usage_summary
        print(f"\nwritten {len(briefings)} briefings to {path}; failed: {failed or 'none'}; tokens this run: {usage_summary()}")
    except Exception:
        print(f"\nwritten {len(briefings)} briefings to {path}; failed: {failed or 'none'}")
    rag_api._CONCEPT_TREES.clear()


if __name__ == "__main__":
    main()
