"""
Code Search fallback over the hub's own index.

sourcegraph.com indexes only some public GitHub repositories: Ushahidi and
the HOT Tasking Manager are there, the HOT Drone / Field Tasking Managers
are not ("No repositories found"), and this project's own repository is
private. For those, Code Search runs the same exact-text search over the
chunks the hub has already indexed (ChromaDB `$contains`, case-sensitive):
the question's identifiers first, then its keywords. Results have the
Sourcegraph result shape, so the page, the CLI and the MCP tool show them
unchanged; lines are real line numbers in the pinned checkout.
"""

import re
import time

import config

# Chunks fetched per searched term; enough for the top 10 after ranking
PER_TERM_LIMIT = 200

# Terms tried at most (identifiers first, then keywords)
MAX_TERMS = 4

# Matching lines shown per result
MAX_LINES = 5

# Chunk types ranked first: a definition beats a file or a document mention
TYPE_RANK = {"method": 0, "function": 0, "class": 1, "module": 2, "file": 3}


def search_terms(question):
    """
    The exact strings to look for: identifiers the question names
    (TwilioController, login_required), else its plain keywords, each also
    with a capital first letter (the search is case-sensitive). At most
    MAX_TERMS, without duplicates.
    """

    from sourcegraph import extract_identifiers, extract_keywords

    terms = []

    for identifier in extract_identifiers(question):
        # "Class::method" -> search the method name, the part that is written in the code
        terms.append(re.split(r"::|->|\.", identifier)[-1].rstrip("()"))

    if not terms:

        for word in extract_keywords(question):
            terms.extend([word, word[:1].upper() + word[1:]])

    unique = []

    for term in terms:

        if term and len(term) >= 3 and term not in unique:
            unique.append(term)

    return unique[:MAX_TERMS]


def repository_name(repo):
    """("github.com/hotosm/drone-tm", commit) for a configured repository; commit "" when unpinned."""

    info = config.REPOS.get(repo) or {}

    name = re.sub(r"^https?://", "", str(info.get("url") or "")).rstrip("/").removesuffix(".git")

    commit = str(info.get("commit") or "")

    return name, ("" if commit == "HEAD" else commit)


def blob_url(name, commit, path, line=None):
    """The file on GitHub at the pinned commit (at the default branch when unpinned)."""

    if not name.startswith("github.com/"):
        return None

    url = f"https://{name}/blob/{commit or 'HEAD'}/{path}"

    return f"{url}#L{line}" if line else url


def matching_lines(document, start_line, terms):
    """(line number, text) of the chunk's lines that contain a term, at most MAX_LINES."""

    first = int(start_line or 1)

    found = []

    for offset, text in enumerate(document.split("\n")):

        if any(term in text for term in terms):
            found.append((first + offset, text))

        if len(found) >= MAX_LINES:
            break

    return found


def search_index(question, repo, k=10, get_rows=None):
    """
    Exact-text search of `repo`'s indexed chunks. `get_rows(term)` returns
    ChromaDB-style {"ids", "documents", "metadatas"} (tests pass a fake;
    by default the live collection is asked). Chunks matching more terms
    rank first, then definitions before files, then by path and line.

    Returns the Sourcegraph response shape with "engine": "index".
    """

    started = time.perf_counter()

    terms = search_terms(question)

    if get_rows is None:
        get_rows = collection_rows(repo)

    chunks = {}

    for term in terms:

        rows = get_rows(term) or {}

        for chunk_id, document, metadata in zip(rows.get("ids") or [], rows.get("documents") or [],
                                                rows.get("metadatas") or [], strict=False):

            entry = chunks.setdefault(chunk_id, {"document": document or "", "metadata": metadata or {}, "terms": set()})

            entry["terms"].add(term)

    name, commit = repository_name(repo)

    def rank(entry):

        metadata = entry["metadata"]

        return (-len(entry["terms"]), TYPE_RANK.get(metadata.get("type"), 4),
                str(metadata.get("source", "")), int(metadata.get("start_line") or 0))

    results = []

    for entry in sorted(chunks.values(), key=rank):

        metadata = entry["metadata"]

        lines = matching_lines(entry["document"], metadata.get("start_line"), sorted(entry["terms"]))

        if not lines:
            continue

        path = str(metadata.get("source", ""))

        results.append({
            "file": path,
            "repository": name,
            "start_line": lines[0][0],
            "end_line": lines[-1][0],
            "class": metadata.get("class", "") or "",
            "method": metadata.get("method", "") or "",
            "type": "content",
            "matches": len(lines),
            "content": "\n".join(f"{number}: {text}" for number, text in lines),
            "url": blob_url(name, commit, path, lines[0][0]),
        })

    query = " OR ".join(f'"{term}"' for term in terms)

    return {
        "question": question,
        "formulation": {"intent": "keywords", "identifiers": [], "keywords": terms, "phrases": [], "file": None,
                        "queries": [query] if query else []},
        "attempts": [{"query": query, "match_count": len(results)}] if query else [],
        "query": query,
        "results": results[:k],
        "match_count": len(results),
        "duration_ms": round((time.perf_counter() - started) * 1000),
        "limit_hit": len(results) > k,
        "skipped": [],
        "url": None,
        "engine": "index",
        "warning": None,
    }


def collection_rows(repo):
    """get_rows(term) over the live collection: chunks of `repo` whose text contains the term."""

    from retrieval import get_retriever

    collection = get_retriever().collection

    def get_rows(term):

        return collection.get(where={"repo": repo}, where_document={"$contains": term},
                               include=["documents", "metadatas"], limit=PER_TERM_LIMIT)

    return get_rows
