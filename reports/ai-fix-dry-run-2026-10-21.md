# AI fix — rag-api-effective-repo-should-also — 2026-10-21 23:24

Repository `self` (`/home/vboxuser/disaster-response-intelligence-repo-hub`) at `b876558`, model `qwen/qwen3.8-27b` (not called: dry run), retrieval: definitions at HEAD (effective_repo) + GET http://localhost:8080/api/search (repo=self, k=5; chunks re-read at HEAD). DRY RUN: no LLM call, no worktree.

## Issue

> rag_api.effective_repo should also accept the repo name in upper case

## Retrieved context

| # | file | lines | origin | note |
|---|---|---|---|---|
| 1 | `rag/rag_api.py` | 229-248 | definition | definition of effective_repo |
| 2 | `rag/rag_api.py` | 458-487 | api | read_repo_span; indexed at lines 380-409, moved at HEAD |
| 3 | `rag/rag_api.py` | 251-258 | api | retriever_search; indexed at lines 225-232, moved at HEAD |
| 4 | `rag/rag_api.py` | 380-395 | api | search_code; indexed at lines 334-349, moved at HEAD |
| 5 | `rag/rag_api.py` | 169-191 | api | needs_conversation_context; indexed at lines 168-190, moved at HEAD |
| 6 | `rag/rag_api.py` | 53-66 | api | to_source; indexed at lines 52-65, moved at HEAD |

Prompt: 5086 chars (~1271 tokens), max_tokens 900.

## Prompt that would be sent

```text
You are an automated maintainer (in the style of Sweep.dev) for the repository "self". A developer filed the issue below; retrieval found the code shown after it. Write the fix.

ISSUE:
rag_api.effective_repo should also accept the repo name in upper case

RELEVANT CODE (retrieved for this issue; every path is relative to the repository root, line numbers are real):
----- rag/rag_api.py (lines 229-248) definition of effective_repo -----
def effective_repo(repo):
    """
    Repository filter actually used for a request.

    Measured 2026-10-21 (reports/rag-ablation-2026-10-21.md): searching every
    indexed repository lowered Ushahidi accuracy (hybrid MRR@10 0.586 vs
    0.614) because this project's own reports quote the benchmark questions.
    So an omitted repo means config.DEFAULT_REPO, and the caller must say
    "all" explicitly to search across repositories (None for the retriever).
    """

    if repo is None or str(repo).strip() == "":

        return getattr(config, "DEFAULT_REPO", "ushahidi")

    if str(repo).strip().lower() == ALL_REPOS:

        return None

    return str(repo).strip()

----- rag/rag_api.py (lines 458-487) read_repo_span -----
def read_repo_span(file, start_line, end_line, repo=None):
    """
    Fallback chunk built from a repository checkout when the index has no
    chunk at (file, start_line): the selected lines of the file. `repo`
    picks the checkout (config.REPOS; default config.DEFAULT_REPO). The path
    must stay inside that checkout and inside its indexed directories.
    """

    name = repo or getattr(config, "DEFAULT_REPO", "ushahidi")

    repos = getattr(config, "REPOS", None) or {}

    info = repos.get(name)

    if info is None:

        # Older config without REPOS: the Ushahidi checkout, no directory rules
        if repos:

            return None

        info = {"path": config.REPO_PATH, "include_dirs": None}

    root = Path(info.get("path") or config.REPO_PATH).resolve()

    path = (root / str(file)).resolve()

    if root not in path.parents or not path.is_file():

        return None

----- rag/rag_api.py (lines 251-258) retriever_search -----
def retriever_search(query, **options):
    """
    get_retriever().search with repo/model forwarded only when set and
    only when the retriever accepts them, so the call also works against
    a retriever that predates those keyword arguments (the FakeRetriever
    in older tests, a not-yet-updated image).
    """


----- rag/rag_api.py (lines 380-395) search_code -----
def search_code(query, k=SEARCH_K, repo=None):
    """
    Instant semantic + hybrid code search without the LLM (well under a
    second). This is the "where is X" lookup from the project brief.
    `repo` restricts the search to one indexed repository.
    """

    k = max(1, min(int(k), SEARCH_MAX_K))

    repo = effective_repo(repo)

    retrieval = retriever_search(query, use_llm=False, repo=repo)

    return {
        "query": query,
        "repo": repo or ALL_REPOS,

----- rag/rag_api.py (lines 169-191) needs_conversation_context -----
def needs_conversation_context(question):
    """
    True when the question cannot stand alone for retrieval: at most
    FOLLOWUP_MAX_WORDS significant words, or a pronoun (it/this/that/
    they/those/these) with nothing to anchor it. A code identifier
    (CamelCase, snake_case, Class::method, $var, a file name) always
    anchors the question: the exact-identifier scoring finds it without
    help, and appending an older turn would only dilute the embedding.
    """

    if _IDENTIFIER.search(question or ""):

        return False

    words = re.findall(r"[A-Za-z_$][\w$:>-]*", question or "")

    significant = [w for w in words if w.lower() not in _STOPWORDS]

    if len(significant) <= FOLLOWUP_MAX_WORDS:

        return True

    return any(w.lower() in _PRONOUNS for w in words)

----- rag/rag_api.py (lines 53-66) to_source -----
def to_source(result):

    return {
        "id": result.get("id"),
        "repo": result.get("repo", getattr(config, "DEFAULT_REPO", "ushahidi")),
        "file": result["source"],
        "start_line": result["start_line"],
        "end_line": result["end_line"],
        "class": result["class"],
        "method": result["method"],
        "type": result["type"],
        "score": round(result["score"], 4),
        "content": result["content"],
    }


Rules:
1. Fix the issue with the smallest change a reviewer would accept. Touch at most 2 files, and only files shown above (you may add a test to a shown test file).
2. Output ONE unified diff and nothing else: no prose, no markdown fences, no JSON. Begin with "--- a/<path>" and "+++ b/<path>" for each file, then hunks whose "@@ -start,count +start,count @@" headers use the real line numbers shown above. Copy context lines exactly, indentation included, from the code above.
3. Keep the file's existing style (blank lines between statements, docstrings) and do not rename public functions.
4. If the issue cannot be fixed from the code shown, output exactly one line: NO-PATCH: <what is missing>.

```

