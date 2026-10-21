import re
import inspect
import time
from pathlib import Path

import config
import generator
import llm
import prompts
from generator import GenerationError, check_citations, explain_chunk, generate_answer, suggest_refactor
from retrieval import get_retriever


# Number of retrieved chunks passed to the answer generator
ANSWER_CONTEXT_K = 3

# Number of retrieved chunks shown to the user as evidence
EVIDENCE_K = 5

# Default / maximum results for instant code search
SEARCH_K = 10

SEARCH_MAX_K = 30

# ------------------------------------------------------------
# Follow-up questions
# ------------------------------------------------------------
# A follow-up like "where is it validated?" embeds badly on its own, so
# the previous user turn (cut to this many chars, BGE reads ~512 tokens)
# is appended to the retrieval query. Rule, not LLM: costs nothing.
FOLLOWUP_MAX_WORDS = 4

FOLLOWUP_CONTEXT_CHARS = 300

# Words that carry no retrieval signal when counting "significant" words
_STOPWORDS = {
    "a", "an", "the", "is", "are", "was", "were", "be", "do", "does", "did", "how", "what", "where", "which", "who",
    "why", "when", "in", "on", "of", "to", "for", "and", "or", "it", "its", "this", "that", "they", "those", "these",
    "them", "there", "here", "then", "about", "with", "from", "can", "could", "would", "should", "i", "we", "you",
    "me", "my", "please", "explain", "show", "tell", "again", "more",
}

_PRONOUNS = {"it", "this", "that", "they", "those", "these", "them", "its"}

# Something that looks like code: CamelCase, snake_case, Class::method, $var, a file name
_IDENTIFIER = re.compile(r"[a-z][a-z0-9]*[A-Z]\w*|[A-Z][a-z0-9]+[A-Z]\w*|\w+_\w+|\w+::\w+|->\w+|\$\w+|\w+\.(?:php|py|js|json|md)\b")


class ChunkNotFoundError(LookupError):
    """explain/refactor named a chunk (id or file+line) that is not in the index or the repository."""


def to_source(result):

    return {
        "id": result.get("id"),
        "repo": result.get("repo", getattr(config, "DEFAULT_REPO", "ushahidi")),
        "file": result["source"],
        "start_line": result["start_line"],
        "end_line": result["end_line"],
        "namespace": result.get("namespace", ""),
        "class": result["class"],
        "method": result["method"],
        "type": result["type"],
        "score": round(result["score"], 4),
        "content": result["content"],
    }


def mermaid_label(text):
    """Make text safe inside a quoted Mermaid node label."""

    text = str(text or "").replace('"', "'").replace("<", "").replace(">", "")

    return text[:60]


def build_fallback_diagram(results):
    """
    Simple diagram built from the retrieved code, used when the LLM
    does not return one: question -> class::method -> file.
    """

    lines = ["graph TD", '    Q["Your question"]']

    for i, r in enumerate(results, 1):

        unit = "::".join(part for part in (r["class"], r["method"]) if part) or r["type"]

        file_name = r["source"].rsplit("/", 1)[-1]

        lines.append(f'    U{i}["{mermaid_label(unit)}"]')
        lines.append(f'    F{i}["{mermaid_label(file_name)}:{r["start_line"]}"]')
        lines.append(f"    Q --> U{i}")
        lines.append(f"    U{i} -. defined in .-> F{i}")

    return "\n".join(lines)


# ============================================================
# 1. Explainability: why a chunk was shown
# ============================================================

def result_key(result):
    """Identity of a chunk across the semantic / hybrid / final lists."""

    return (result.get("source"), result.get("start_line"))


def rank_index(results):
    """{identity: 1-based rank} for one result list (first occurrence wins)."""

    ranks = {}

    for position, r in enumerate(results, 1):

        ranks.setdefault(result_key(r), position)

    return ranks


def score_breakdown(result, ranks, llm_used):
    """
    The "why this result" card: every term of the hybrid score
    (retrieval.WEIGHTS applies to them), the chunk's rank in each stage
    and whether the LLM reranker moved it. Missing fields read as 0 /
    empty so fakes and legacy rows work.
    """

    hybrid_rank = ranks["hybrid"].get(result_key(result))

    return {
        "similarity": round(float(result.get("similarity") or 0), 4),
        "distance": round(float(result.get("distance") or 0), 4),
        "exact_identifier_score": result.get("exact_identifier_score") or 0,
        "identifier_matches": list(result.get("identifier_matches") or []),
        "code_matches": list(result.get("code_matches") or []),
        "structural_matches": list(result.get("structural_matches") or []),
        "implementation_score": result.get("implementation_score") or 0,
        "semantic_rank": ranks["semantic"].get(result_key(result), result.get("semantic_rank")),
        "hybrid_rank": hybrid_rank,
        "final_rank": ranks["final"].get(result_key(result)),
        # Only the hybrid top RERANK_TOP_K went through the reranker
        "reranked_by_llm": bool(llm_used) and hybrid_rank is not None and hybrid_rank <= config.RERANK_TOP_K,
    }


def sources_with_why(retrieval, k):
    """to_source() for the top-k final results, each with its "why" breakdown."""

    ranks = {name: rank_index(retrieval.get(name) or []) for name in ("semantic", "hybrid", "final")}

    sources = []

    for r in retrieval["final"][:k]:

        source = to_source(r)

        source["why"] = score_breakdown(r, ranks, retrieval.get("llm_used"))

        sources.append(source)

    return sources


# ============================================================
# 2. Follow-up questions
# ============================================================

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


def last_user_turn(history):
    """Text of the most recent user turn in history, or ""."""

    for turn in reversed(generator.normalize_history(history)):

        if turn["role"] == "user":

            return turn["content"]

    return ""


def build_retrieval_query(question, history):
    """
    The text that is embedded for retrieval: the question itself, or
    question + previous user turn for a follow-up that cannot stand
    alone. The original question still goes to the generator.
    """

    previous = last_user_turn(history)

    if previous and previous != question.strip() and needs_conversation_context(question):

        return f"{question.strip()} {previous[:FOLLOWUP_CONTEXT_CHARS]}"

    return question


# ============================================================
# 3. Q&A
# ============================================================

ALL_REPOS = "all"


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


def retriever_search(query, **options):
    """
    get_retriever().search with repo/model forwarded only when set and
    only when the retriever accepts them, so the call also works against
    a retriever that predates those keyword arguments (the FakeRetriever
    in older tests, a not-yet-updated image).
    """

    retriever = get_retriever()

    options = {k: v for k, v in options.items() if v is not None}

    try:

        parameters = inspect.signature(retriever.search).parameters

        if not any(p.kind == p.VAR_KEYWORD for p in parameters.values()):

            options = {k: v for k, v in options.items() if k in parameters}

    except (TypeError, ValueError):

        pass

    return retriever.search(query, **options)


def get_rag_answer(question, history=None, repo=None, model=None):
    """
    Run retrieval + generation for one question.

    Returns a dict:
      answer          - parsed LLM answer (or None when no LLM is configured,
                        in which case the response is search results only);
                        answer["citations"] checks its SOURCE numbers against
                        the shown sources (generator.check_citations)
      sources         - the chunks that were ACTUALLY retrieved and given to
                        the LLM (never taken from the LLM's own output), each
                        with a "why" score breakdown
      llm_used        - whether the LLM reranked/answered
      llm_provider    - groq#N / ollama:<name>
      llm_model       - model id that wrote the answer
      prompt_version  - "answer@v1" / "answer@v2" (with history) / local_answer@v1
      retrieval_query - the text that was embedded (question + previous user
                        turn for a short follow-up)
      warning         - why the LLM was not used, if it was not
      timings         - milliseconds spent in retrieval, reranking, generation

    `history` is [{role, content}, ...] (newest last), `repo` filters by
    repository, `model` picks one id from config.LLM_MODELS (an unknown
    id raises llm.UnknownModelError, a ValueError).

    Raises retrieval.DatabaseNotReadyError if the vector DB is missing.
    """

    started = time.perf_counter()

    model = llm.validate_model(model)

    retrieval_query = build_retrieval_query(question, history)

    repo = effective_repo(repo)

    retrieval = retriever_search(retrieval_query, repo=repo, model=model)

    results = retrieval["final"]

    warning = None

    generation_started = time.perf_counter()

    try:

        answer = generate_answer(question, results[:ANSWER_CONTEXT_K], history=history, model=model)

    except GenerationError as error:

        # During a crisis, retrieved code is still useful when the
        # LLM is down or rate limited - return it with a warning.
        answer = None

        warning = str(error)

    generation_ms = round((time.perf_counter() - generation_started) * 1000)

    if answer is not None:

        # Backup diagram built from the retrieved code. The page uses it
        # when the LLM skipped the diagram or its Mermaid code fails to render.
        answer["fallback_diagram_code"] = build_fallback_diagram(results[:ANSWER_CONTEXT_K])

        if not answer.get("diagram_code"):

            answer["diagram_type"] = "mermaid"
            answer["diagram_code"] = answer["fallback_diagram_code"]

        answer["citations"] = check_citations(answer, results[:ANSWER_CONTEXT_K])

    provider = llm.last_provider() if answer is not None else None

    if provider and provider.startswith("ollama") and warning is None:

        warning = (
            f"Every Groq key is rate-limited right now, so the local {provider.split(':', 1)[1]} model wrote "
            "this short answer (slower and less precise). The diagram is built from the retrieved code."
        )

    if answer is None and warning is None:

        warning = "No LLM configured (GROQ_API_KEY / GROQ_API_KEYS or OLLAMA_MODEL): showing search results only."

    return {
        "answer": answer,
        "sources": sources_with_why(retrieval, EVIDENCE_K),
        "llm_used": answer is not None,
        "llm_provider": provider,
        "llm_model": llm.last_model() if answer is not None else None,
        "prompt_version": generator.last_prompt_version() if answer is not None else None,
        "retrieval_query": retrieval_query,
        "warning": warning,
        "repo": repo or ALL_REPOS,
        "timings": {
            **retrieval["timings"],
            "generation_ms": generation_ms,
            "total_ms": round((time.perf_counter() - started) * 1000),
        },
    }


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
        "results": [to_source(r) for r in retrieval["hybrid"][:k]],
        "timings": retrieval["timings"],
    }


def get_stats():
    """What is indexed and how the service is configured."""

    stats = dict(get_retriever().stats())

    stats["llm_model"] = config.GROQ_MODEL

    keys = config.groq_api_keys()

    stats["llm_configured"] = bool(keys) or bool(config.ollama_model())

    stats["llm_keys"] = len(keys)

    stats["fallback_model"] = config.ollama_model() or None

    stats["models"] = list(config.LLM_MODELS)

    stats["default_model"] = config.DEFAULT_LLM_MODEL

    stats["prompt_versions"] = prompts.list_prompts()

    return stats


# ============================================================
# 4. Explain / refactor one chunk
# ============================================================

def repo_file_allowed(relative, info):
    """
    True when a repo-relative path lies where that repository is indexed:
    its first directory is one of include_dirs / doc_dirs ("." = files at
    the root), no component is hidden (.git, .env, ...) and no excluded
    directory (vendor, chroma_db, tests/generated ...) is on the path.
    Keeps explain/refactor from reading - and sending to the LLM - files the
    index deliberately leaves out.
    """

    from chunking import is_excluded

    parts = relative.parts

    if not parts or any(part.startswith(".") for part in parts):

        return False

    allowed = set(info.get("include_dirs") or ()) | set(info.get("doc_dirs") or ())

    top_level_ok = len(parts) == 1 and "." in allowed

    if not top_level_ok and parts[0] not in allowed:

        return False

    return not is_excluded(relative, set(info.get("exclude_dirs") or ()))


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

    if info.get("include_dirs") is not None and not repo_file_allowed(path.relative_to(root), info):

        return None

    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()

    start = max(1, int(start_line or 1))

    end = min(len(lines), int(end_line or start))

    if end < start:

        return None

    return {
        "id": None, "repo": name, "source": path.relative_to(root).as_posix(),
        "filename": path.name, "namespace": "", "class": "", "class_kind": "", "method": "", "type": "selection",
        "start_line": start, "end_line": end, "content": "\n".join(lines[start - 1:end]), "score": 0,
    }


def resolve_chunk(chunk_id=None, file=None, start_line=None, end_line=None, repo=None):
    """
    The chunk a tool request points at: by id through the retriever, else
    by (file, start_line) through the retriever, else the raw lines from
    the repository checkout. Raises ChunkNotFoundError when nothing matches.
    """

    retriever = get_retriever()

    chunk = None

    if chunk_id not in (None, ""):

        chunk = retriever.get_chunk(str(chunk_id))

        if chunk is None:

            raise ChunkNotFoundError(f"No indexed chunk with id {chunk_id!r}.")

        return chunk

    if not file or start_line is None:

        raise ValueError("Give a chunk_id, or a file and start_line.")

    finder = getattr(retriever, "find_chunk", None)

    if finder is not None:

        chunk = finder(repo, file, int(start_line))

    if chunk is None:

        chunk = read_repo_span(file, start_line, end_line, repo=repo)

    if chunk is None:

        raise ChunkNotFoundError(f"No indexed chunk or repository file for {file}:{start_line}.")

    return chunk


def _tool_response(chunk, result, started):

    return {
        "chunk": to_source(chunk),
        **result,
        "llm_model": llm.last_model(),
        "timings": {"generation_ms": round((time.perf_counter() - started) * 1000)},
    }


def explain_source(chunk_id=None, question=None, model=None, file=None, start_line=None, end_line=None, repo=None):
    """
    Explain one indexed chunk (by id, or by file + start_line). Returns
    {"chunk", "explanation", "prompt_version", "llm_model", "timings"}.
    Raises ChunkNotFoundError, llm.UnknownModelError (a ValueError) or
    GenerationError (no LLM / LLM failure).
    """

    model = llm.validate_model(model)

    chunk = resolve_chunk(chunk_id, file, start_line, end_line, repo)

    started = time.perf_counter()

    return _tool_response(chunk, explain_chunk(chunk, question=question, model=model), started)


def refactor_source(chunk_id=None, goal=None, model=None, file=None, start_line=None, end_line=None, repo=None):
    """
    Propose one small refactor for a chunk as a unified diff. Returns
    {"chunk", "diff", "rationale", "prompt_version", "llm_model", "timings"}.
    Errors as for explain_source, plus GenerationError when the model did
    not return a unified diff for the chunk's file.
    """

    model = llm.validate_model(model)

    chunk = resolve_chunk(chunk_id, file, start_line, end_line, repo)

    started = time.perf_counter()

    return _tool_response(chunk, suggest_refactor(chunk, goal=goal, model=model), started)
