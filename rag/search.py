"""
Command-line semantic code search.

Usage:
    python search.py "where is incoming SMS report parsed"
    python search.py --no-llm "where is the map pin logic"
    python search.py --repo self --no-llm "how are legacy chunks tagged"
    python search.py --repo all "where are the repositories configured"

Searches config.DEFAULT_REPO by default, the repository the API searches
when a request names none ("all" = every indexed repository).
"""

import argparse
import sys

import config
import retrieval
from evaluate import repo_option


def main(argv=None):

    parser = argparse.ArgumentParser(
        description=f"Search the indexed code (default repository: {config.DEFAULT_REPO}).",
    )

    parser.add_argument("question", nargs="*", help="question to ask")

    parser.add_argument("--no-llm", action="store_true", help="skip the LLM reranker")

    parser.add_argument("-k", type=int, default=5, help="number of results to show")

    parser.add_argument("--repo", default=None,
                        help=f"repository to search (default: config.DEFAULT_REPO = {config.DEFAULT_REPO}; "
                             f"'{retrieval.ALL_REPOS}' = every repository)")

    args = parser.parse_args(argv)

    repo = repo_option(parser, args.repo)

    question = " ".join(args.question) or input("\nEnter your question: ")

    try:
        result = retrieval.get_retriever().search(question, use_llm=not args.no_llm, repo=repo)
    except retrieval.DatabaseNotReadyError as e:
        print(str(e), file=sys.stderr)
        sys.exit(1)

    print(
        "\nRanking:",
        "semantic + hybrid + LLM rerank" if result["llm_used"] else "semantic + hybrid",
        f"| repository: {repo or 'all repositories'}",
    )

    for final_rank, item in enumerate(result["final"][:args.k], 1):

        print("\n" + "=" * 70)
        print(f"Final Rank: {final_rank}   (semantic rank: {item['semantic_rank']})")
        print(f"Source: {item['repo']}:{item['source']}:{item['start_line']}-{item['end_line']}")
        print("Namespace:", item["namespace"])
        print("Class:", item["class"], f"({item['class_kind']})" if item["class_kind"] else "")
        print("Method:", item["method"])
        print("Type:", item["type"])
        print(f"Score: {item['score']:.4f}   similarity: {item['similarity']:.4f}")
        print("Identifier matches:", item["identifier_matches"])
        print("Code matches:", item["code_matches"])
        print("Structural matches:", item["structural_matches"])
        print("-" * 70)
        print(item["content"])

    print("\nYour question:")
    print(question)

    return result


if __name__ == "__main__":

    main()
