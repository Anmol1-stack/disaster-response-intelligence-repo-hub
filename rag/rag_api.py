import copy
import json
import re
import inspect
import threading
import time
from collections import OrderedDict
from pathlib import Path

import config
import generator
import intent as intent_routing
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
# goes to the retriever as `context=`, which it appends to the question
# for the EMBEDDING only. Identifier extraction, filename detection and
# the LLM reranker keep the question itself. Found in review on
# 2026-10-21: the old rewrite passed "question + previous turn" as the
# question, so after "What does UpdateUsecase.php do?" the standalone
# "Where is an incoming SMS report parsed?" inherited a hard filename
# filter and returned 10 chunks of UpdateUsecase.php. Rule, not LLM.
FOLLOWUP_CONTEXT_CHARS = 300

# Words that can point back to an earlier turn ("where is IT validated?",
# "who calls THAT method?", "what happens THERE?")
_REFERRING = {"it", "its", "this", "that", "these", "those", "they", "them", "their", "there", "here"}

_AUXILIARIES = {
    "is", "are", "was", "were", "be", "been", "being", "do", "does", "did", "has", "have", "had",
    "can", "could", "will", "would", "should", "shall", "may", "might", "must",
}

# After these, "that" is still the pointing word: "is that", "how does that", "about that", "and that"
_BEFORE_POINTING_THAT = _AUXILIARIES | {
    "what", "where", "when", "why", "how", "who", "which", "whose",
    "about", "of", "for", "from", "with", "without", "in", "on", "at", "by", "to", "into", "like", "than",
    "after", "before", "and", "or", "but", "then", "also",
}

# First words of a clause: "verify that AN entity was loaded", "check that THE user ..."
_CLAUSE_STARTERS = {
    "the", "a", "an", "i", "we", "you", "he", "she", "it", "they", "there", "this", "these", "those",
    "its", "their", "our", "my", "your", "each", "every", "all", "no", "any", "some", "only",
}

# "is there a test ...", "there are two ...": existential, points nowhere
# ("t" is what is left of "isn't" / "aren't" after splitting into words)
_BEFORE_EXISTENTIAL_THERE = {"is", "are", "was", "were", "be", "been", "t"}

_AFTER_EXISTENTIAL_THERE = _AUXILIARIES | {"s", "seem", "seems", "exist", "exists"}

# "this project", "this repo": the indexed code base itself, not an earlier answer
_SELF_NOUNS = {"project", "repo", "repository", "codebase", "app", "application", "platform", "hub", "tool"}

# Singular nouns ending in "s" that follow a pointing "that" ("who parses that SMS?")
_S_NOUNS = {"sms", "mms", "news", "series", "analytics", "statistics", "https", "cors", "dns", "aws", "js"}

# Something that looks like code: CamelCase, snake_case, Class::method, $var, name(), `code`, a file name
_IDENTIFIER = re.compile(
    r"[a-z][a-z0-9]*[A-Z]\w*|[A-Z][a-z0-9]+[A-Z]\w*|\w+_\w+|\w+::\w+|->\w+|\$\w+|\w+\(\)|`[^`]+`"
    r"|\w+\.(?:php|py|js|json|md)\b"
)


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
        "summary": result.get("summary", "") or "",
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
        "verbatim_identifiers": list(result.get("verbatim_identifiers") or []),
        "defined_identifiers": list(result.get("defined_identifiers") or []),
        "intent_bonus": round(float(result.get("intent_bonus") or 0), 4),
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

def _looks_like_verb(word):
    """"validates", "parsed", "is": a word that can follow a relative "that" as its verb."""

    if word in _AUXILIARIES or (len(word) > 4 and word.endswith("ed")):

        return True

    # "calls", "returns" - but not "class", "status", "alias", "this", "sms", nor "feed" above
    return word.endswith("s") and not word.endswith(("ss", "us", "as", "is")) and word not in _S_NOUNS


def referring_words(question):
    """
    The words of `question` that point outside it, to an earlier turn:
    it, its, this, that, these, those, they, them, their, there, here -
    except where the word demonstrably does not refer back:
      - "that" opening a clause after a noun or a verb ("the code that
        validates ...", "verify that an entity ...");
      - existential "there" ("is there a test ...", "there are ...");
      - "this project" / "this repo" (the indexed code base itself).
    Two of the 33 standalone benchmark questions contain a clause "that";
    counting it made them follow-ups.
    """

    words = re.findall(r"[a-z]+", (question or "").lower())

    found = []

    for i, word in enumerate(words):

        if word not in _REFERRING:

            continue

        before = words[i - 1] if i > 0 else None

        after = words[i + 1] if i + 1 < len(words) else None

        if word == "there" and (before in _BEFORE_EXISTENTIAL_THERE or after in _AFTER_EXISTENTIAL_THERE):

            continue

        if word in ("this", "these") and after in _SELF_NOUNS:

            continue

        if (word == "that" and before is not None and before not in _BEFORE_POINTING_THAT
                and after is not None and (after in _CLAUSE_STARTERS or _looks_like_verb(after))):

            continue

        found.append(word)

    return found


# Follow-ups that refer back without a pronoun: "and the tests?",
# "what about the controller?", "show me more"
_ELLIPTICAL_STARTS = ("and ", "also ", "or ", "what about", "how about", "what else", "anything else", "same for", "plus ")

_ELLIPTICAL_ENDS = ("more", "too", "as well", "either", "instead")


def elliptical(question):
    """True for a question that continues the previous one by ellipsis."""

    text = (question or "").strip().lower().rstrip("?!. ")

    return text.startswith(_ELLIPTICAL_STARTS) or text.endswith(_ELLIPTICAL_ENDS)


def needs_conversation_context(question):
    """
    True when the question refers back to the conversation: it contains
    a referring word (referring_words) or continues the previous turn by
    ellipsis ("and the tests?", "what about the controller?"), AND names
    no code of its own. A code identifier (CamelCase, snake_case,
    Class::method, $var, name(), `code`, a file name) always anchors the
    question: the exact-identifier scoring finds it without help. A short
    question without either ("Where is SMS parsed?") stands alone - the
    old "at most 4 significant words" rule treated it as a follow-up.
    """

    if _IDENTIFIER.search(question or ""):

        return False

    return bool(referring_words(question)) or elliptical(question)


def last_user_turn(history):
    """Text of the most recent user turn in history, or ""."""

    for turn in reversed(generator.normalize_history(history)):

        if turn["role"] == "user":

            return turn["content"]

    return ""


def retrieval_context(question, history):
    """
    The conversation text that helps embed a follow-up, or None: the
    previous user turn (cut to FOLLOWUP_CONTEXT_CHARS) when the question
    refers back to it. The retriever adds it to the question for the
    embedding only (Retriever.search(..., context=)); the question itself
    still drives identifier, filename and rerank matching and goes to the
    generator unchanged.
    """

    previous = last_user_turn(history)

    if not previous or previous == (question or "").strip() or not needs_conversation_context(question):

        return None

    return previous[:FOLLOWUP_CONTEXT_CHARS]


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


def search_options(retriever, **options):
    """
    The keyword arguments retriever.search actually gets: options that
    are None are dropped, and so is any option the retriever's signature
    does not accept, so a call also works against a retriever that
    predates repo / model / context (the FakeRetriever in older tests, a
    not-yet-updated image).
    """

    options = {k: v for k, v in options.items() if v is not None}

    try:

        parameters = inspect.signature(retriever.search).parameters

        if not any(p.kind == p.VAR_KEYWORD for p in parameters.values()):

            options = {k: v for k, v in options.items() if k in parameters}

    except (TypeError, ValueError):

        pass

    return options


def accepted_kwargs(function, **options):
    """The options `function` accepts (by name or **kwargs): newer arguments reach older fakes and tools safely."""

    try:

        parameters = inspect.signature(function).parameters

    except (TypeError, ValueError):

        return {}

    if any(p.kind == p.VAR_KEYWORD for p in parameters.values()):

        return options

    return {k: v for k, v in options.items() if k in parameters}


def retriever_search(query, **options):
    """get_retriever().search(query) with the options it accepts (search_options)."""

    retriever = get_retriever()

    return retriever.search(query, **search_options(retriever, **options))


def local_model_note(provider, model):
    """
    The note shown with an answer the local model wrote. Neutral when the
    request picked that model by name; otherwise it says why Groq did not
    answer, worded from the key chain's actual errors
    (llm.last_fallback_reason()) - it used to say "Every Groq key is
    rate-limited" even for rejected keys or an explicit local choice.
    """

    name = provider.split(":", 1)[1] if ":" in provider else provider

    if llm.is_local_model(model):

        return (
            f"Answered by the local {name} model as requested: slower and shorter than a Groq model. "
            "The diagram is built from the retrieved code."
        )

    reason = llm.last_fallback_reason() or "No Groq key could answer"

    return (
        f"{reason}, so the local {name} model wrote this short answer (slower and less precise). "
        "The diagram is built from the retrieved code."
    )


EVIDENCE_LABELS = {
    "insufficient": "Not enough evidence",
    "weak": "Weak evidence",
    "moderate": "Moderate evidence",
    "strong": "Strong evidence",
}

GENERAL_WARNING = (
    "Answered from the model's general knowledge: nothing in the indexed code matched this question, so the answer "
    "is not verified against the repository. The closest code is listed below for reference."
)

OUT_OF_SCOPE_WARNING = (
    "This question is not about the Ushahidi platform, this project or software development, so the hub did not answer it. "
    "It answers questions about the indexed code, the project and software topics."
)


_PROJECT_FACTS = {}


def project_facts(repo):
    """
    The true facts the answer@v5 and general@v1 prompts may use (questions
    about the hub or the repository itself). Built once per repository per
    process: the index size does not change while the server runs.
    """

    if repo in _PROJECT_FACTS:

        return _PROJECT_FACTS[repo]

    info = config.REPOS.get(repo) or {}

    languages = ", ".join(x for x in info.get("languages", []) if x != "markdown") or "code"

    try:

        chunks = get_retriever().stats().get("repos", {}).get(repo, {}).get("chunks")

    except Exception:   # the facts are an extra: never fail the answer for them

        chunks = None

    others = [str(r.get("label") or n) for n, r in config.REPOS.items() if n != repo and not r.get("hidden")]

    lines = [
        "- This hub is the Disaster Response Intelligence Repo Hub: a code-intelligence assistant that answers developer "
        "questions about an indexed repository, with the exact files and lines as evidence.",
        f"- Indexed repository for this question: {repo} ({info.get('url') or 'no URL'}), languages: {languages}, "
        f"pinned at commit {str(info.get('commit') or '')[:12]}."
        + (f" The hub also indexes {', '.join(others)}; the user picks the repository before asking." if others else ""),
    ]

    # the repository's own description (data/about_<repo>.json), e.g. what Ushahidi or the Tasking Manager is for
    for fact in (about(repo).get("facts") or [])[:4]:

        lines.append(f"- {fact}")

    if repo == "ushahidi" and not about(repo).get("facts"):

        lines.append("- Ushahidi is an open-source crisis-mapping platform (PHP, Laravel): people send reports by SMS, email, Twitter, "
                     "WhatsApp or the web; reports are collected through surveys, moderated, categorised and shown on a map.")

    if chunks:

        lines.append(f"- The index holds {chunks:,} code and documentation chunks of that repository.")

    hidden = set(getattr(config, "UI_HIDDEN_FEATURES", ()) or ())

    tabs = ["Ask"] + ([] if "investigate" in hidden else ["Investigate (a crew of AI agents for incidents)"]) \
        + ([] if "scenarios" in hidden else ["Scenarios"]) + ["Code Search (Sourcegraph)", "API Catalog", "Concept Map"]

    lines.append("- The hub itself is Python (FastAPI) with ChromaDB vectors, a fine-tuned BGE embedding model and Groq-hosted LLMs; "
                 f"its tabs are {', '.join(tabs[:-1])} and {tabs[-1]}.")

    facts = "\n".join(lines)

    if chunks:   # keep only complete facts (a failed stats call is retried next time)

        _PROJECT_FACTS[repo] = facts

    return facts


ABSTAIN_WARNING = (
    "Not enough evidence in the indexed code to answer this confidently, so no model was asked. "
    "The closest code is listed below; try naming a feature, class or file, or use Code Search."
)

_COULD_NOT_DETERMINE = "could not determine"


def assess_evidence(retrieval, answer=None, follow_up=False):
    """
    How well the retrieved code supports an answer ("confidence scoring").

    Level from the best chunk's hybrid score (config.EVIDENCE_* thresholds,
    calibrated on answerable vs out-of-scope questions): "insufficient"
    (below EVIDENCE_ABSTAIN_SCORE; never for a follow-up, which leans on
    the earlier turn - it reads "weak" instead), "weak", "moderate",
    "strong". With an answer, the citation check and the model's own
    "could not determine" sentence can lower it: strong needs grounded
    citations. Returns {"level", "label", "score", "similarity", "reasons"}.
    """

    hybrid = retrieval.get("hybrid") or []

    best = hybrid[0] if hybrid else {}

    score = float(best.get("score") or 0)

    similarity = float(best.get("similarity") or 0)

    reasons = [f"best match {Path(str(best.get('source') or '?')).name} scores {score:.2f} "
               f"(meaning similarity {similarity:.2f})" if best else "nothing was retrieved"]

    if score < config.EVIDENCE_ABSTAIN_SCORE:

        level = "weak" if follow_up else "insufficient"

        reasons.append(f"below {config.EVIDENCE_ABSTAIN_SCORE:.2f}: the code base does not seem to cover this"
                       + (" (kept as weak: a follow-up leans on the earlier turn)" if follow_up else ""))

    elif score < config.EVIDENCE_WEAK_SCORE:

        level = "weak"

        reasons.append(f"below {config.EVIDENCE_WEAK_SCORE:.2f}: only a loose match")

    elif score >= config.EVIDENCE_STRONG_SCORE:

        level = "strong"

    else:

        level = "moderate"

    if answer is not None:

        citations = answer.get("citations") or {}

        text = f"{answer.get('simple', '')} {answer.get('technical', '')}".lower()

        if _COULD_NOT_DETERMINE in text:

            level = "weak"

            reasons.append("the model said it could not determine the answer from the retrieved code")

        elif not citations.get("grounded"):

            if level == "strong":

                level = "moderate"

            reasons.append("the answer does not cite only retrieved code" if citations.get("invalid")
                           else "the answer cites no retrieved code")

        else:

            reasons.append(f"every citation points at retrieved code ({len(citations.get('cited') or [])} cited)")

    return {
        "level": level,
        "label": EVIDENCE_LABELS[level],
        "score": round(score, 4),
        "similarity": round(similarity, 4),
        "reasons": reasons,
    }


_CONCEPT_TREES = {}


def concept_tree(repo=None):
    """The concept map of `repo` joined with the index (concepts.build_tree), built once per process."""

    import concepts as concept_map

    repo = effective_repo(repo) or config.DEFAULT_REPO

    if repo not in _CONCEPT_TREES:

        metadata = get_retriever().chunk_metadata(repo, types=concept_map.CODE_TYPES + ("doc",))

        _CONCEPT_TREES[repo] = concept_map.build_tree(metadata, concept_map.definitions(repo), concept_map.doc_terms(repo))

    return _CONCEPT_TREES[repo]


def concept_outline(repo=None):
    """What the Concept Map tab loads first: names, taglines, counts, children, briefing flags."""

    import concepts as concept_map

    repo = effective_repo(repo) or config.DEFAULT_REPO

    tree = concept_tree(repo)

    return {"repo": repo, "concepts": concept_map.outline(tree, concept_map.load_briefings(repo)),
            "briefings": len(concept_map.load_briefings(repo))}


def concept_detail(concept_id, repo=None):
    """One concept with its briefing (from data/concepts_<repo>.json), candidates and docs. Raises ChunkNotFoundError."""

    import concepts as concept_map

    repo = effective_repo(repo) or config.DEFAULT_REPO

    node = concept_map.find_node(concept_tree(repo), concept_id)

    if node is None:

        raise ChunkNotFoundError(f"No concept {concept_id!r}.")

    briefing = concept_map.load_briefings(repo).get(concept_id)

    return {
        "repo": repo,
        **{k: node[k] for k in ("id", "name", "tagline", "files", "chunks", "candidates", "docs")},
        "children": [{k: c[k] for k in ("id", "name", "tagline", "files", "chunks")} for c in node.get("children", [])],
        "briefing": briefing,
    }


def api_catalog(repo=None):
    """The endpoint -> controller -> method catalog (api_catalog.py), built once from the route files."""

    import api_catalog as catalog_module

    return catalog_module.get_catalog(code_metadata, effective_repo(repo) or config.DEFAULT_REPO)


_METADATA = {}


def code_metadata(repo):
    """Metadata of every method / function / class / file chunk of `repo`, read once per process."""

    if repo not in _METADATA:

        _METADATA[repo] = get_retriever().chunk_metadata(repo, types=("method", "function", "class", "file"))

    return _METADATA[repo]


def impact_of(file, start_line, repo=None):
    """
    Impact analysis (impact.py) for the chunk of `file` covering `start_line`:
    callers, endpoints reaching it, tests naming it, file history, risk.
    Raises ChunkNotFoundError when the index has no such chunk.
    """

    import impact

    repo = effective_repo(repo) or config.DEFAULT_REPO

    chunk = get_retriever().find_chunk(repo, file, start_line)

    if chunk is None:

        raise ChunkNotFoundError(f"No indexed chunk at {file}:{start_line}.")

    metadata = code_metadata(repo)

    target = next((m for m in metadata if m.get("source") == chunk.get("source") and m.get("start_line") == chunk.get("start_line")),
                  {k: chunk.get(k) for k in ("class", "method", "source", "start_line", "end_line", "type")})

    try:

        catalog = api_catalog(repo)

    except Exception as error:   # the catalog is an extra: an impact report without endpoints is still useful

        print(f"API catalog unavailable: {error}")

        catalog = {"endpoints": []}

    return {"repo": repo, **impact.analyze(target, metadata, catalog, config.REPOS[repo]["path"], repo,
                                           tuple(config.REPOS[repo].get("languages") or ("php",)),
                                           tuple(config.REPOS[repo].get("test_dirs") or ("tests",)))}


def file_history(file, repo=None):
    """Git history summary of one indexed file (impact.file_history), or None."""

    import impact

    return impact.file_history(effective_repo(repo) or config.DEFAULT_REPO, file)


def matching_endpoints(question, repo=None, limit=8):
    """Catalog endpoints that share words with an API question; [] when the catalog is unavailable."""

    import api_catalog as catalog_module

    try:

        return catalog_module.match_endpoints(api_catalog(repo), question, limit=limit)

    except Exception as error:   # the catalog is an extra: never fail the answer for it

        print(f"API catalog unavailable: {error}")

        return []


# ============================================================
# Scenario walkthroughs: stories followed through the code (no LLM)
# ============================================================

def scenario_outline(repo=None):
    """What the Scenarios tab lists: one card per story (scenarios.py, data/scenarios_<repo>.json)."""

    import scenarios

    repo = effective_repo(repo) or config.DEFAULT_REPO

    data = scenarios.load(repo)

    return {"repo": repo, "commit": data.get("commit"), "scenarios": scenarios.outline(data)}


def scenario_detail(scenario_id, repo=None):
    """One scenario with every step joined to the index, the API catalog and the git history. Raises ChunkNotFoundError."""

    import impact
    import scenarios

    repo = effective_repo(repo) or config.DEFAULT_REPO

    scenario = scenarios.find_scenario(scenarios.load(repo), scenario_id)

    if scenario is None:

        raise ChunkNotFoundError(f"No scenario {scenario_id!r}.")

    try:

        catalog = api_catalog(repo)

    except Exception as error:   # the catalog only adds route lines: the walkthrough works without it

        print(f"API catalog unavailable: {error}")

        catalog = {"endpoints": []}

    root = config.REPOS[repo]["path"]

    return {"repo": repo, **scenarios.detail(scenario, code_metadata(repo), root, catalog, lambda f: impact.file_history(repo, f))}


# ============================================================
# Code map (depgraph.py) and example requests (api_examples.py), no LLM
# ============================================================

def checkout_root(repo):
    """The repository's checkout on this server. Raises ChunkNotFoundError when it is not there."""

    root = Path(config.REPOS[repo]["path"])

    if not root.is_dir():

        raise ChunkNotFoundError(f"The {repo} source code is not on this server.")

    return root


def code_graph(repo=None):
    """(repo, dependency graph of its checkout), each file tagged with its top-level concept; built once per process."""

    import concepts as concept_map
    import depgraph

    repo = effective_repo(repo) or config.DEFAULT_REPO

    tops = [(c["id"], concept_map.all_patterns(c)) for c in concept_map.definitions(repo)]

    def concept_of(path):

        return next((cid for cid, patterns in tops if concept_map.matches(patterns, path)), None)

    info = config.REPOS[repo]

    return repo, depgraph.get_graph(checkout_root(repo), concept_of, info.get("include_dirs"), tuple(info.get("languages") or ("php",)),
                                    info.get("python_root") or "")


def code_map(repo=None):
    """The Code Map's first view: concepts as nodes, edges weighted by the dependencies between them."""

    import concepts as concept_map
    import depgraph

    repo, graph = code_graph(repo)

    return {"repo": repo, **depgraph.concept_view(graph, concept_map.definitions(repo)), "roles": depgraph.ROLE_LABELS,
            "groups": [{"id": g, "label": label, "roles": list(roles)} for g, label, roles in depgraph.GROUPS]}


def code_map_concept(concept_id, repo=None):
    """One concept's most connected files and the links among them. Raises ChunkNotFoundError."""

    import concepts as concept_map
    import depgraph

    if not any(c["id"] == concept_id for c in concept_map.definitions(effective_repo(repo) or config.DEFAULT_REPO)):

        raise ChunkNotFoundError(f"No concept {concept_id!r}.")

    repo, graph = code_graph(repo)

    return {"repo": repo, **depgraph.concept_classes(graph, concept_id)}


def code_map_file(path, repo=None):
    """One file's users, dependencies and blast radius (with the API endpoints it reaches). Raises ChunkNotFoundError."""

    import depgraph

    repo, graph = code_graph(repo)

    try:

        catalog = api_catalog(repo)

    except Exception as error:   # the catalog only adds the endpoint count

        print(f"API catalog unavailable: {error}")

        catalog = {"endpoints": []}

    view = depgraph.file_view(graph, path, catalog)

    if view is None:

        raise ChunkNotFoundError(f"No PHP file {path!r} in the code map.")

    return {"repo": repo, **view}


def code_map_search(query, repo=None):
    """Classes and files whose name or path contains the query, for the Code Map's search box."""

    import depgraph

    repo, graph = code_graph(repo)

    return {"repo": repo, "query": query, "results": depgraph.search(graph, query)}


def catalog_example(method, path, repo=None):
    """What to send to one catalog endpoint and what comes back (api_examples.py). Raises ChunkNotFoundError."""

    import api_examples

    repo = effective_repo(repo) or config.DEFAULT_REPO

    endpoint = next((e for e in api_catalog(repo).get("endpoints", []) if e.get("method") == method and e.get("path") == path), None)

    if endpoint is None:

        raise ChunkNotFoundError(f"No endpoint {method} {path} in the catalog.")

    return {"repo": repo, **api_examples.example_for(endpoint, checkout_root(repo), config.REPOS[repo].get("framework") or "laravel")}


# ============================================================
# 3d. Repositories: what the web UI's picker and Repository tab show
# ============================================================

_ABOUT = {}


def about(repo):
    """
    The hand-written description of one repository (data/about_<repo>.json:
    label, tagline, summary, facts, highlights, flow, sample questions,
    incident examples), {} when there is none. Read once per process.
    """

    if repo not in _ABOUT:

        path = Path(__file__).resolve().parent / "data" / f"about_{repo}.json"

        try:

            _ABOUT[repo] = json.loads(path.read_text(encoding="utf-8"))

        except (OSError, ValueError):

            _ABOUT[repo] = {}

    return _ABOUT[repo]


def repositories():
    """
    Every configured repository for the UI: name, label, url, commit,
    languages, hidden flag, how many chunks the index holds (0 until it
    is indexed) and its "about" data. The default repository comes first.
    """

    try:

        indexed = get_retriever().stats().get("repos", {})

    except Exception:   # no database yet: the page can still list what is configured

        indexed = {}

    out = []

    for name, info in config.REPOS.items():

        out.append({
            "name": name,
            "label": str(info.get("label") or name),
            "url": info.get("url", ""),
            "commit": str((indexed.get(name) or {}).get("commit") or info.get("commit") or ""),
            "languages": [x for x in info.get("languages", []) if x != "markdown"],
            "hidden": bool(info.get("hidden", False)),
            "chunks": int((indexed.get(name) or {}).get("chunks") or 0),
            "default": name == config.DEFAULT_REPO,
            "about": about(name),
        })

    return {"default": config.DEFAULT_REPO, "repos": out}


# ============================================================
# Learning path: an ordered reading list for a topic (no LLM)
# ============================================================

# (layer, label, rule): first rule that matches a chunk decides its layer
PATH_LAYERS = (
    ("overview", "Overview: documentation", lambda r: r.get("type") == "doc"),
    ("routes", "Entry points: routes", lambda r: "/routes/" in "/" + r["source"]),
    ("policies", "Permissions: policies and authorizers", lambda r: re.search(r"Polic(y|ies)|Authori[sz]er", r["source"])),
    ("requests", "Input: requests and validation", lambda r: re.search(r"/Http/Requests/|(Request|Validator)\.php$", r["source"])),
    ("data_sources", "Entry points: data sources (SMS, email, social)", lambda r: "/DataSource/" in r["source"]),
    ("controllers", "Entry points: controllers", lambda r: re.search(r"/Http/Controllers/|Controller\.php$", r["source"])),
    ("usecases", "Business logic: use cases, commands and handlers",
     lambda r: re.search(r"/(Usecase|Usecases|Commands?|Handlers?|Actions?|Queries)/|(Usecase|Command|Handler|Query)\.php$", r["source"])),
    ("repositories", "Data access: repositories", lambda r: "Repository" in r["source"]),
    ("entities", "Data: entities and models", lambda r: re.search(r"/(Entity|Entities|Models?)/", r["source"])),
    ("other", "Supporting code", lambda r: True),
)

# Reading order: from the overview and the way in, down to the data
PATH_ORDER = ("overview", "routes", "controllers", "data_sources", "requests", "usecases", "policies",
              "repositories", "entities", "other")

PATH_CANDIDATES = 40

PATH_MAX_STEPS = 10

PATH_FILES_PER_LAYER = 3

# One documentation page is enough as the overview: the rest of the path is code
PATH_LAYER_LIMITS = {"overview": 1}


def path_layer(result):
    for name, label, rule in PATH_LAYERS:

        if rule(result):

            return name, label

    return "other", "Supporting code"


def learning_path(topic, repo=None):
    """
    An ordered reading list for `topic`: the best-matching files (hybrid
    search with question-type routing, no LLM), grouped by architecture
    layer and ordered from the overview and entry points down to the data
    layer, each with its strongest symbols and their index-time summaries.
    """

    repo = effective_repo(repo) or config.DEFAULT_REPO

    detected = intent_routing.detect_intent(topic)

    retrieval = retriever_search(topic, use_llm=False, repo=repo, intent=detected["intent"],
                                 candidates=PATH_CANDIDATES)

    files = {}

    for r in retrieval["hybrid"][:PATH_CANDIDATES]:

        entry = files.setdefault(r["source"], {"file": r["source"], "repo": r.get("repo") or repo, "score": r["score"],
                                               "symbols": [], "summary": ""})

        entry["score"] = max(entry["score"], r["score"])

        if len(entry["symbols"]) < 3:

            name = f"{r['class']}::{r['method']}" if r.get("class") and r.get("method") else (r.get("method") or r.get("class") or r["source"])

            entry["symbols"].append({"name": name, "start_line": r["start_line"], "end_line": r["end_line"],
                                     "summary": r.get("summary", "") or ""})

        if not entry["summary"] and r.get("summary"):

            entry["summary"] = r["summary"]

        entry.setdefault("layer", path_layer(r))

    per_layer = {}

    for entry in sorted(files.values(), key=lambda e: -e["score"]):

        per_layer.setdefault(entry["layer"][0], []).append(entry)

    steps = []

    for layer in PATH_ORDER:

        for entry in per_layer.get(layer, [])[:PATH_LAYER_LIMITS.get(layer, PATH_FILES_PER_LAYER)]:

            if len(steps) >= PATH_MAX_STEPS:

                break

            name, label = entry.pop("layer")

            # the file's summary is shown once, not again under its own symbol
            for symbol in entry["symbols"]:

                if symbol["summary"] == entry["summary"]:

                    symbol["summary"] = ""

            steps.append({"step": len(steps) + 1, "layer": name, "layer_label": label, **entry,
                          "score": round(entry["score"], 4)})

    return {
        "topic": topic,
        "repo": repo,
        "intent": detected,
        "evidence": assess_evidence(retrieval),
        "steps": steps,
        "timings": retrieval.get("timings"),
    }


_ANSWER_CACHE = OrderedDict()

_ANSWER_CACHE_LOCK = threading.Lock()


def answer_cache_key(question, repo, model):
    """Same first question (whitespace and case ignored), repository, model and default answer prompt."""

    return (" ".join(str(question or "").lower().split()), repo or ALL_REPOS, model or config.DEFAULT_LLM_MODEL,
            prompts.DEFAULTS["answer"])


def clear_answer_cache():
    with _ANSWER_CACHE_LOCK:
        _ANSWER_CACHE.clear()


def _record(question, result):
    """One Insights event per question; never lets a metrics problem fail an answer."""

    try:

        import insights

        insights.record_ask({
            "question": question,
            "intent": (result.get("intent") or {}).get("intent"),
            "evidence": (result.get("evidence") or {}).get("level"),
            "abstained": bool(result.get("abstained")),
            "cached": bool(result.get("cached")),
            "llm_used": bool(result.get("llm_used")),
            "provider": result.get("llm_provider"),
            "model": result.get("llm_model"),
            "prompt_version": result.get("prompt_version"),
            "timings": result.get("timings"),
            "usage": None if result.get("cached") else llm.usage_summary(),
        })

    except Exception as error:

        print(f"insights: could not record the question: {error}")


def get_rag_answer(question, history=None, repo=None, model=None):
    """
    get_rag_answer_uncached, with the answer cache in front (a repeated
    first question costs no LLM call: config.ANSWER_CACHE_TTL) and one
    Insights event per question. A cached response carries "cached": True
    and "cached_at"; follow-ups (with history) and failed answers are never
    cached.
    """

    started = time.perf_counter()

    llm.reset_usage()

    key = None

    if not history and config.ANSWER_CACHE_TTL > 0:

        key = answer_cache_key(question, effective_repo(repo), llm.validate_model(model))

        result, stored_at = None, None

        with _ANSWER_CACHE_LOCK:

            hit = _ANSWER_CACHE.get(key)

            if hit and time.time() - hit[0] <= config.ANSWER_CACHE_TTL:

                _ANSWER_CACHE.move_to_end(key)

                stored_at, result = hit[0], copy.deepcopy(hit[1])

        if result is not None:

            result["cached"] = True

            result["cached_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stored_at))

            result["timings"] = {**(result.get("timings") or {}), "served_ms": round((time.perf_counter() - started) * 1000)}

            _record(question, result)

            return result

    result = get_rag_answer_uncached(question, history=history, repo=repo, model=model)

    result["cached"] = False

    if key is not None and (result.get("llm_used") or result.get("abstained")):

        with _ANSWER_CACHE_LOCK:

            _ANSWER_CACHE[key] = (time.time(), copy.deepcopy(result))

            _ANSWER_CACHE.move_to_end(key)

            while len(_ANSWER_CACHE) > max(1, config.ANSWER_CACHE_SIZE):

                _ANSWER_CACHE.popitem(last=False)

    _record(question, result)

    return result


def get_rag_answer_uncached(question, history=None, repo=None, model=None):
    """
    Run retrieval + generation for one question.

    Returns a dict:
      answer            - parsed LLM answer, or None (no LLM configured, or
                          it failed: the response is search results only);
                          answer["citations"] checks its SOURCE numbers
                          against the chunks in the prompt
                          (generator.check_citations)
      sources           - the top EVIDENCE_K (5) chunks retrieval returned
                          (never taken from the LLM's own output), each with a
                          "why" score breakdown and "in_prompt": True for the
                          chunks the model read - the first ANSWER_CONTEXT_K
                          (3); the first generator.LOCAL_CONTEXT_CHUNKS (2)
                          when the local model answered; none without an answer
      llm_used          - whether an LLM wrote the answer
      llm_provider      - groq#N / ollama:<name>
      llm_model         - model id that wrote the answer
      prompt_version    - "answer@v3" (default) / "local_answer@v2"
      retrieval_query   - the question the retriever matched: always the
                          user's question unchanged
      retrieval_context - the previous user turn the retriever added to the
                          question EMBEDDING for a follow-up that refers back
                          to it ("where is it validated?"), else None
      warning           - why the LLM was not used, or a note on a local answer
      repo              - the repository searched ("all" = every repository)
      timings           - milliseconds spent in retrieval, reranking, generation
      intent            - question type (intent.detect_intent): it adds a small
                          retrieval bonus and shapes the answer (answer@v4)
      evidence          - {"level", "label", "score", "similarity", "reasons"}
                          from assess_evidence (confidence scoring)
      abstained         - True when the evidence was too weak for a code-backed
                          answer (no rerank; with GENERAL_ANSWERS one short
                          general-knowledge call decides what follows)
      general           - True when the answer came from general knowledge, not
                          the code (answer["general"], warning GENERAL_WARNING)
      out_of_scope      - True when the model found the question unrelated to
                          the project or software (no answer, OUT_OF_SCOPE_WARNING)

    `history` is [{role, content}, ...] (newest last), `repo` filters by
    repository, `model` picks one id from config.LLM_MODELS (an unknown
    id raises llm.UnknownModelError, a ValueError).

    Raises retrieval.DatabaseNotReadyError if the vector DB is missing.
    """

    started = time.perf_counter()

    model = llm.validate_model(model)

    repo = effective_repo(repo)

    retriever = get_retriever()

    # Question type (intent.py): a small retrieval bonus + the answer's shape
    detected = intent_routing.detect_intent(question)

    context = retrieval_context(question, history)

    # The question stays the question: only the embedding sees the context.
    # A first question with too weak evidence will not be answered, so the
    # retriever skips the LLM reranker for it too (no key is spent).
    options = search_options(
        retriever, context=context, repo=repo, model=model, intent=detected["intent"],
        skip_rerank_below=None if context else config.EVIDENCE_ABSTAIN_SCORE,
    )

    retrieval = retriever.search(question, **options)

    shown = retrieval["final"][:ANSWER_CONTEXT_K]

    evidence = assess_evidence(retrieval, follow_up=bool(context))

    abstained = evidence["level"] == "insufficient"

    warning = None

    generation_started = time.perf_counter()

    general = False

    out_of_scope = False

    if abstained:

        answer = None

        warning = ABSTAIN_WARNING

        # No code evidence: let the model decide whether the question is still
        # about the project / software and answer from general knowledge, or
        # declare it out of scope (one short LLM call; GENERAL_ANSWERS=0 skips it)
        if config.GENERAL_ANSWERS:

            try:

                verdict = generator.general_answer(question, project_facts(repo or config.DEFAULT_REPO), history=history,
                                                   repository=prompts.repository_fields(shown).get("repository", "the Ushahidi platform"),
                                                   model=model)

                if verdict["in_scope"]:

                    general = True

                    answer = {"simple": verdict["answer"], "technical": "", "diagram_type": "", "diagram_code": "",
                              "general": True, "citations": {"cited": [], "invalid": [], "cited_files": [], "uncited_sources": [],
                                                              "grounded": False}}

                    warning = GENERAL_WARNING

                else:

                    out_of_scope = True

                    warning = OUT_OF_SCOPE_WARNING

            except GenerationError as error:

                print(f"general answer unavailable: {error}")

    else:

        try:

            answer = generate_answer(question, shown, history=history, model=model,
                                     **accepted_kwargs(generate_answer, intent=detected["intent"],
                                                       project_facts=project_facts(repo or config.DEFAULT_REPO)))

        except GenerationError as error:

            # During a crisis, retrieved code is still useful when the
            # LLM is down or rate limited - return it with a warning.
            answer = None

            warning = str(error)

    generation_ms = round((time.perf_counter() - generation_started) * 1000)

    provider = llm.last_provider() if answer is not None else None

    local = bool(provider) and provider.startswith("ollama")

    # How many of `shown` the prompt held: all ANSWER_CONTEXT_K for a Groq
    # answer, LOCAL_CONTEXT_CHUNKS for the compact local prompt, none without
    # an answer. The citation check and the "in_prompt" flags use the same count.
    read = generator.chunks_in_prompt(shown, local=local) if answer is not None and not general else 0

    if answer is not None and general:

        answer["fallback_diagram_code"] = ""   # a general answer has no code to draw

    elif answer is not None:

        # Backup diagram built from the retrieved code. The page uses it
        # when the LLM skipped the diagram or its Mermaid code fails to render.
        answer["fallback_diagram_code"] = build_fallback_diagram(shown)

        if not answer.get("diagram_code"):

            answer["diagram_type"] = "mermaid"
            answer["diagram_code"] = answer["fallback_diagram_code"]

        # Only the chunks the model read count: a "(SOURCE 3)" from the local
        # model (which saw 2) is invalid, matching the UI's "not in the prompt" toast
        answer["citations"] = check_citations(answer, shown[:read])

        evidence = assess_evidence(retrieval, answer=answer, follow_up=bool(context))

    if local and warning is None:

        warning = local_model_note(provider, model)

    if answer is None and warning is None:

        warning = "No LLM configured (GROQ_API_KEY / GROQ_API_KEYS or OLLAMA_MODEL): showing search results only."

    sources = sources_with_why(retrieval, EVIDENCE_K)

    for position, source in enumerate(sources):

        source["in_prompt"] = position < read

    return {
        "answer": answer,
        "sources": sources,
        "llm_used": answer is not None,
        "llm_provider": provider,
        "llm_model": llm.last_model() if answer is not None else None,
        "prompt_version": generator.last_prompt_version() if answer is not None else None,
        "retrieval_query": question,
        "retrieval_context": options.get("context"),
        "warning": warning,
        "repo": repo or ALL_REPOS,
        "intent": detected,
        "evidence": evidence,
        "abstained": abstained,
        "general": general,
        "out_of_scope": out_of_scope,
        # API questions also list the matching endpoints from the route files
        "endpoints": matching_endpoints(question, repo) if detected["intent"] == "api" else [],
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

    detected = intent_routing.detect_intent(query)

    retrieval = retriever_search(query, use_llm=False, repo=repo, intent=detected["intent"])

    return {
        "query": query,
        "repo": repo or ALL_REPOS,
        "results": [to_source(r) for r in retrieval["hybrid"][:k]],
        "intent": detected,
        "evidence": assess_evidence(retrieval),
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
    the root), so vendor/, storage/ or tests/ of the Ushahidi checkout are
    refused because they are not indexed directories; no component is
    hidden (.git, .env, ...); and no exclude_dirs entry (chroma_db,
    tests/generated, __pycache__ ...) is on the path. Keeps explain/refactor
    from reading - and sending to the LLM - files the index leaves out.
    """

    from chunking import is_excluded

    parts = relative.parts

    if not parts or any(part.startswith(".") for part in parts):

        return False

    allowed = set(info.get("include_dirs") or ()) | set(info.get("doc_dirs") or ())

    top_level_ok = len(parts) == 1 and "." in allowed

    # a nested entry ("src/backend") allows the files below it, as chunking.find_files indexes them
    nested_ok = any("/".join(parts[:k]) in allowed for k in range(2, len(parts)))

    if not top_level_ok and parts[0] not in allowed and not nested_ok:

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

    repo="all" (any case) is the UI's search scope, not a repository: the
    index lookup then covers every repository (find_chunk(None, ...)) and
    the checkout fallback reads config.DEFAULT_REPO. Passing "all" through
    made every explain/refactor by file and line answer 404 (review
    finding, 2026-10-21).
    """

    index_repo = checkout_repo = repo

    if repo is not None and str(repo).strip().lower() == ALL_REPOS:

        index_repo, checkout_repo = None, getattr(config, "DEFAULT_REPO", "ushahidi")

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

        chunk = finder(index_repo, file, int(start_line))

    if chunk is None:

        chunk = read_repo_span(file, start_line, end_line, repo=checkout_repo)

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
    Errors as for explain_source, plus llm.ModelNotAllowedError (an
    UnknownModelError) for the local model, and GenerationError when the
    model did not return a unified diff for the chunk's file.
    """

    model = llm.validate_model(model)

    chunk = resolve_chunk(chunk_id, file, start_line, end_line, repo)

    started = time.perf_counter()

    return _tool_response(chunk, suggest_refactor(chunk, goal=goal, model=model), started)
