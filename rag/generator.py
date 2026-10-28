import json
import re
import threading
from pathlib import PurePosixPath

import config
import llm as llm_module
import intent as intent_routing
import prompts
from llm import LLMRequestError, get_llm, invoke_with_retry, is_local_model, strip_reasoning


MAX_CONTEXT_CHARS = 4000

# The local CPU model sees less code so it can read the prompt quickly
LOCAL_CONTEXT_CHUNKS = 2

LOCAL_CONTEXT_CHARS = 700

# ------------------------------------------------------------
# Follow-up conversations (answer@v2)
# ------------------------------------------------------------
# At most this many previous turns, each cut to this many characters,
# are shown to the model. 6 x 1,500 chars is ~2,300 tokens at worst,
# which still fits the 8K tokens/min free-tier budget next to three
# 4,000-char code chunks (measured 2026-10-21: full prompt ~6.5K tokens).
HISTORY_TURNS = 6

HISTORY_CHARS = 1500

# ------------------------------------------------------------
# Explain / refactor (one chunk per request)
# ------------------------------------------------------------
# One chunk of at most 4,000 chars (~1,000 tokens) and a 700-token reply
# keep a request inside the free tier's 8K input tokens/min, so an
# explain can run right after an /api/ask without waiting (2026-10-21).
TOOL_CODE_CHARS = 4000

TOOL_MAX_TOKENS = 700


class GenerationError(RuntimeError):
    pass


# Prompt version that produced this thread's latest answer (the web
# server answers several requests at once, so this is thread-local)
_LAST_PROMPT = threading.local()


def last_prompt_version():
    """"answer@v3" / "local_answer@v2" / ... for the latest generate_answer on this thread, or None."""

    return getattr(_LAST_PROMPT, "version", None)


# ============================================================
# 1. Answer prompt (prompts "answer"; v3 by default)
# ============================================================

def format_sources(results):
    """The numbered SOURCE blocks of the answer prompt (code cut to MAX_CONTEXT_CHARS)."""

    blocks = []

    for i, r in enumerate(results, 1):

        content = r["content"]

        if len(content) > MAX_CONTEXT_CHARS:

            content = content[:MAX_CONTEXT_CHARS] + "\n...[CONTENT TRUNCATED FOR SIZE]..."

        blocks.append(f"""
SOURCE {i}
File: {r['source']} (lines {r.get('start_line')}-{r.get('end_line')})
Namespace: {r['namespace']}
Class: {r['class']}
Method: {r['method']}
Type: {r['type']}

CODE:
{content}

""")

    return "".join(blocks)


def normalize_history(history):
    """
    The last HISTORY_TURNS turns of [{role, content}, ...] (newest last)
    with roles reduced to user/assistant and content cut to HISTORY_CHARS.
    Turns without text are dropped; a non-list is treated as empty.
    """

    turns = []

    for turn in history or []:

        if not isinstance(turn, dict):

            continue

        content = str(turn.get("content") or "").strip()

        if not content:

            continue

        role = "assistant" if str(turn.get("role", "")).lower().startswith("a") else "user"

        turns.append({"role": role, "content": content[:HISTORY_CHARS]})

    return turns[-HISTORY_TURNS:]


def format_history(history):
    """The PREVIOUS CONVERSATION block for answer v2/v3, or "" when there is no usable history."""

    turns = normalize_history(history)

    if not turns:

        return ""

    lines = ["", "PREVIOUS CONVERSATION (oldest first; for reference resolution only):"]

    for turn in turns:

        lines.append(f"{'User' if turn['role'] == 'user' else 'Assistant'}: {turn['content']}")

    return "\n".join(lines) + "\n"


def build_answer_prompt(question, results, history=None, version=None):
    """
    Render the answer prompt (default version: v3, which names the shown
    chunks' repository and language and carries the PREVIOUS CONVERSATION
    block when `history` holds a usable turn). Returns the text; the
    version tag is available through answer_prompt().
    """

    return answer_prompt(question, results, history, version)[0]


def answer_prompt(question, results, history=None, version=None, intent=None, project_facts=None):
    """
    (prompt text, "answer@vN"). `version` None = prompts.DEFAULTS
    ("v3" since 2026-10-21). "v1" / "v2" re-render the earlier templates
    for comparisons: both say "the Ushahidi PHP repository", and v1 has
    no history slot (a given history is not shown to the model).
    """

    fields = {
        "question": question,
        "context": format_sources(results),
        "history": format_history(history),
        **prompts.repository_fields(results),
        # answer@v4: question type + answer-shape instruction (unused by v1-v3)
        **intent_routing.answer_fields(intent),
        # answer@v5: true facts about the hub and the repository (unused by v1-v4)
        "project_facts": project_facts or "- (not available)",
    }

    return prompts.render("answer", version, **fields)


# ============================================================
# 2. Answer parsing + citations
# ============================================================

def strip_fences(text):
    """Remove one surrounding markdown code fence (```json ... ```), if any."""

    text = re.sub(r"^```[a-zA-Z]*\s*", "", (text or "").strip())

    return re.sub(r"\s*```$", "", text).strip()


def parse_answer(text):
    """
    Parse the LLM reply into a dict with the keys the frontend
    expects. Falls back to showing the raw text when the model did
    not return valid JSON, instead of failing the whole request.
    """

    text = strip_reasoning(text)

    # Remove markdown code fences the model may add anyway
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)

    match = re.search(r"\{.*\}", text, re.DOTALL)

    try:

        data = json.loads(match.group(0) if match else text)

        if not isinstance(data, dict):

            raise ValueError("answer is not a JSON object")

    except ValueError:

        return {
            "simple": text,
            "technical": "",
            "diagram_type": None,
            "diagram_code": None,
        }

    diagram_code = data.get("diagram_code")

    return {
        "simple": str(data.get("simple") or ""),
        "technical": str(data.get("technical") or ""),
        "diagram_type": "mermaid" if data.get("diagram_type") == "mermaid" and diagram_code else None,
        "diagram_code": str(diagram_code) if diagram_code else None,
    }


def answer_json_valid(raw_text):
    """
    Did the model honour the JSON contract of the answer prompt? True
    when the reply - after removing a <think> block and one surrounding
    code fence, which the parser tolerates - is in its entirety one JSON
    object with the "simple" and "technical" keys. parse_answer() never
    fails (it shows invalid replies as text), so model comparison must
    measure validity here, on the raw reply.
    """

    text = strip_fences(strip_reasoning(raw_text))

    if not text.startswith("{"):

        return False

    try:

        data = json.loads(text)

    except ValueError:

        return False

    return isinstance(data, dict) and "simple" in data and "technical" in data


_CITATION = re.compile(r"\bSOURCES?\s*((?:#?\d+)(?:\s*(?:,|and|&|/)\s*#?\d+)*)", re.IGNORECASE)


def extract_citations(answer):
    """
    Sorted, de-duplicated SOURCE numbers cited in an answer dict (its
    "simple" and "technical" texts): "(SOURCE 2)", "SOURCES 1 and 3",
    "source 2, 3". A plain string is accepted too.
    """

    if isinstance(answer, dict):

        text = " ".join(str(answer.get(key) or "") for key in ("simple", "technical"))

    else:

        text = str(answer or "")

    numbers = set()

    for group in _CITATION.findall(text):

        numbers.update(int(n) for n in re.findall(r"\d+", group))

    return sorted(numbers)


def check_citations(answer, shown_results):
    """
    Compare the SOURCE numbers an answer cites with the results that
    were actually in its prompt (the first ANSWER_CONTEXT_K = 3 in the
    API). Numbers outside 1..len(shown_results) are invalid - the model
    cited evidence it never saw. grounded = at least one valid citation
    and no invalid one. cited_files lists the files behind the valid
    citations; uncited_sources the shown numbers the answer ignored.
    """

    cited = extract_citations(answer)

    shown = list(shown_results or [])

    valid = [n for n in cited if 1 <= n <= len(shown)]

    invalid = [n for n in cited if n not in valid]

    cited_files = []

    for n in valid:

        source = shown[n - 1].get("source", "")

        if source not in cited_files:

            cited_files.append(source)

    return {
        "cited": cited,
        "invalid": invalid,
        "cited_files": cited_files,
        "uncited_sources": [n for n in range(1, len(shown) + 1) if n not in valid],
        "grounded": bool(valid) and not invalid,
    }


# ============================================================
# 3. Local fallback (prompts "local_answer")
# ============================================================

def format_local_code(results):
    """The CODE blocks of the local prompt: LOCAL_CONTEXT_CHUNKS chunks of LOCAL_CONTEXT_CHARS."""

    parts = []

    for i, r in enumerate(results[:LOCAL_CONTEXT_CHUNKS], 1):

        code = r["content"][:LOCAL_CONTEXT_CHARS]

        where = "::".join(x for x in (r.get("class"), r.get("method")) if x)

        parts += [f"CODE {i}: {r['source']} {where}".rstrip(), code, ""]

    return "\n".join(parts) + ("\n" if parts else "")


def build_local_prompt(question, results):
    """
    Compact prompt for the slow local fallback model: two code chunks,
    a plain-text answer of a few sentences (small models handle plain
    text far more reliably than a JSON schema). Rendered from prompts
    "local_answer" (default v2: the 2026-10-07 text with the shown
    chunks' repository and language named).
    """

    text, _ = prompts.render(
        "local_answer", question=question, code_blocks=format_local_code(results),
        **prompts.repository_fields(results[:LOCAL_CONTEXT_CHUNKS]),
    )

    return text


def chunks_in_prompt(results, local=False):
    """
    How many of `results` an answer prompt shows the model: all of them
    (the API passes its first ANSWER_CONTEXT_K), or only the first
    LOCAL_CONTEXT_CHUNKS when the compact local prompt was used. The API
    marks those sources "in_prompt" so the UI can show what the model read.
    """

    return min(len(results), LOCAL_CONTEXT_CHUNKS) if local else len(results)


def looks_degenerate(text):
    """
    True when a reply is junk rather than an answer: too short, mostly
    non-Latin characters, or stuck repeating the same words. Seen once
    on the dev VM right after the local model loaded. Answers are
    expected in English (the prompts and the codebase are English), so
    a mostly non-Latin reply is treated as junk on purpose.
    """

    words = re.findall(r"\w+", text or "")

    if len(words) < 4:

        return True

    letters = [c for c in text if c.isalpha()]

    if letters and sum(1 for c in letters if ord(c) > 0x24F) / len(letters) > 0.1:

        return True

    run = longest = 1

    for previous, current in zip(words, words[1:], strict=False):

        run = run + 1 if current.lower() == previous.lower() else 1

        longest = max(longest, run)

    if longest >= 4:

        return True

    return len(words) >= 30 and len({w.lower() for w in words}) / len(words) < 0.35


def local_answer(text, explicit=False, reason=None):
    """
    Wrap the local model's plain text as an answer (diagram comes from the
    backup). Junk raises GenerationError worded from what happened: the
    request picked the local model by name (`explicit`), or it stood in
    because no Groq key could answer (`reason`, llm.last_fallback_reason()
    - it used to claim "rate-limited" even for rejected keys).
    """

    text = strip_reasoning(text).strip()

    if looks_degenerate(text):

        if explicit:

            raise GenerationError(
                "The local model returned unusable text: showing search results only. Try again, or pick a Groq model."
            )

        raise GenerationError(
            f"{reason or 'No Groq key could answer'}, and the local fallback model returned unusable text: "
            "showing search results only. Try again in a minute."
        )

    return {"simple": text, "technical": "", "diagram_type": None, "diagram_code": None}


# ============================================================
# 4. Answer generation
# ============================================================

def generate_answer(question, results, history=None, model=None, intent=None, project_facts=None):
    """
    Returns the parsed answer dict, or None when no LLM is configured.
    Raises GenerationError when the LLM call fails or `model` is not in
    config.LLM_MODELS. `history` ([{role, content}], newest last) adds
    the PREVIOUS CONVERSATION block to the prompt; the version used
    ("answer@v3", or "local_answer@v2" when the local model answered) is
    in last_prompt_version(). An "ollama:<name>" model answers with the
    compact local prompt directly.
    """

    try:

        # No-argument call when no model is picked: tools and tests that
        # monkeypatch get_llm with a zero-argument fake keep working
        llm = get_llm(model=model) if model else get_llm()

    except LLMRequestError as error:

        raise GenerationError(str(error)) from error

    if llm is None:

        return None

    prompt, version = answer_prompt(question, results, history, intent=intent, project_facts=project_facts)

    _LAST_PROMPT.version = version

    try:

        # Waits out short Groq rate-limit pauses (at most ~40 s in total)
        # instead of failing at once; each request holds one worker thread
        reply = invoke_with_retry(
            llm, prompt, attempts=3, max_wait=20,
            local_prompt=build_local_prompt(question, results),
            local_max_tokens=config.OLLAMA_MAX_TOKENS,
        )

    except LLMRequestError as error:

        raise GenerationError(str(error)) from error

    if str(llm_module.last_provider() or "").startswith("ollama"):

        _LAST_PROMPT.version = "local_answer@" + prompts.DEFAULTS["local_answer"]

        return local_answer(reply, explicit=is_local_model(model), reason=llm_module.last_fallback_reason())

    return parse_answer(reply)


# ============================================================
# 5. Explain / refactor one chunk
# ============================================================

def chunk_language(chunk):
    """"PHP" / "Python" / ... from the chunk's file extension (used in the role line)."""

    suffix = PurePosixPath(str(chunk.get("source") or "")).suffix.lower()

    return {".php": "PHP", ".py": "Python", ".js": "JavaScript", ".md": "Markdown", ".json": "JSON"}.get(suffix, "software")


def chunk_unit(chunk):
    """"Class::method (method)" style label for the chunk."""

    name = "::".join(x for x in (chunk.get("class"), chunk.get("method")) if x) or "(whole file)"

    kind = chunk.get("type") or chunk.get("class_kind") or ""

    return f"{name} ({kind})" if kind else name


def tool_fields(chunk):
    """The template fields shared by the explain and refactor prompts."""

    code = str(chunk.get("content") or "")

    if len(code) > TOOL_CODE_CHARS:

        code = code[:TOOL_CODE_CHARS] + "\n...[CONTENT TRUNCATED FOR SIZE]..."

    return {
        "language": chunk_language(chunk),
        "file": chunk.get("source") or "",
        "start_line": chunk.get("start_line"),
        "end_line": chunk.get("end_line"),
        "unit": chunk_unit(chunk),
        "code": code,
    }


def _tool_llm(model):
    """Client for an interactive tool, or GenerationError when nothing/unknown is configured."""

    try:

        llm = get_llm(max_tokens=TOOL_MAX_TOKENS, model=model)

    except LLMRequestError as error:

        raise GenerationError(str(error)) from error

    if llm is None:

        raise GenerationError("No LLM configured (GROQ_API_KEY / GROQ_API_KEYS or OLLAMA_MODEL): cannot explain or refactor code.")

    return llm


def _tool_complete(llm, prompt, model):
    """
    One interactive completion: two short passes over the keys, and the
    local model only when it was asked for by name (fallback=False
    otherwise - the 3B model takes ~85 s per reply on this CPU).
    """

    local = is_local_model(model)

    try:

        # The 3B CPU model writes ~1 token/s: TOOL_MAX_TOKENS (700) would take
        # far longer than OLLAMA_TIMEOUT, so a local explanation is capped at
        # the same short budget the local answer fallback uses.
        return invoke_with_retry(
            llm, prompt, attempts=2, max_wait=10, fallback=local,
            local_max_tokens=config.OLLAMA_MAX_TOKENS if local else None,
        )

    except LLMRequestError as error:

        raise GenerationError(str(error)) from error


def explain_chunk(chunk, question=None, model=None):
    """
    Explain one code chunk (a result dict: source, start_line, end_line,
    class, method, type, content) for a developer under time pressure.
    Returns {"explanation": markdown, "prompt_version": "explain@vN"}.
    Raises GenerationError when no LLM is configured or the call fails.
    """

    llm = _tool_llm(model)

    question_block = f"\nFOCUS QUESTION: {question.strip()}\n" if question and question.strip() else ""

    prompt, version = prompts.render("explain", question_block=question_block, **tool_fields(chunk))

    reply = _tool_complete(llm, prompt, model)

    explanation = strip_reasoning(reply)

    if not explanation.strip():

        raise GenerationError("model returned an empty explanation")

    return {"explanation": explanation, "prompt_version": version}


GENERAL_MAX_TOKENS = 450


def general_answer(question, project_facts, history=None, repository="the Ushahidi platform", model=None):
    """
    The general-knowledge fallback (prompt "general"): the model decides
    whether the question is in scope and answers briefly, or not. Returns
    {"in_scope": bool, "answer": str, "prompt_version": "general@vN"}.
    Raises GenerationError when the LLM is unavailable.
    """

    try:

        llm = get_llm(max_tokens=GENERAL_MAX_TOKENS, model=model)

    except LLMRequestError as error:

        raise GenerationError(str(error)) from error

    if llm is None:

        raise GenerationError("No LLM configured (GROQ_API_KEY / GROQ_API_KEYS or OLLAMA_MODEL).")

    prompt, version = prompts.render("general", repository=repository, project_facts=project_facts,
                                     history=format_history(history), question=question)

    reply = _tool_complete(llm, prompt, model)

    text = strip_fences(strip_reasoning(reply)).strip()

    parsed = None

    try:

        parsed = json.loads(text)

    except ValueError:

        start, end = text.find("{"), text.rfind("}")

        if start >= 0 and end > start:

            try:

                parsed = json.loads(text[start:end + 1])

            except ValueError:

                parsed = None

    if isinstance(parsed, dict) and "in_scope" in parsed:

        in_scope = bool(parsed.get("in_scope")) and bool(str(parsed.get("answer") or "").strip())

        return {"in_scope": in_scope, "answer": str(parsed.get("answer") or "").strip() if in_scope else "", "prompt_version": version}

    # No usable JSON: a plain reply counts as an in-scope answer unless it is empty
    return {"in_scope": bool(text), "answer": text, "prompt_version": version}


CONCEPT_MAX_TOKENS = 900


def brief_concept(node, repository="the Ushahidi platform", language="PHP", other_ids=(), model=None):
    """
    One concept briefing (concept map): the LLM writes JSON from the
    concept's candidates (concepts.candidates_text); the caller validates it
    with concepts.validate_briefing. Returns (parsed JSON or None, raw reply,
    prompt version). Raises GenerationError when the LLM is unavailable.
    """

    import concepts as concept_map

    try:

        llm = get_llm(max_tokens=CONCEPT_MAX_TOKENS, model=model)

    except LLMRequestError as error:

        raise GenerationError(str(error)) from error

    if llm is None:

        raise GenerationError("No LLM configured (GROQ_API_KEY / GROQ_API_KEYS or OLLAMA_MODEL): cannot write concept briefings.")

    prompt, version = prompts.render(
        "concept", repository=repository, language=language, concept_name=node["name"], tagline=node["tagline"],
        children=", ".join(c["name"] for c in node.get("children", [])) or "none",
        other_ids=", ".join(other_ids) or "none", candidates=concept_map.candidates_text(node),
    )

    reply = _tool_complete(llm, prompt, model)

    text = strip_fences(strip_reasoning(reply))

    try:

        parsed = json.loads(text)

    except ValueError:

        # the object may be wrapped in prose: take the outermost braces
        start, end = text.find("{"), text.rfind("}")

        try:

            parsed = json.loads(text[start:end + 1]) if start >= 0 and end > start else None

        except ValueError:

            parsed = None

    return parsed, reply, version


_DIFF_START = re.compile(r"^(?:diff --git |--- |\+\+\+ |@@ )", re.MULTILINE)

# Where a diff begins inside prose or a JSON object the model failed to escape
_DIFF_ANYWHERE = re.compile(r'(?:^|"diff"\s*:\s*")(?=diff --git |--- |\+\+\+ |@@ )', re.MULTILINE)

# The "rationale" string of a JSON object json.loads rejected (before or after "diff")
_RATIONALE_FIELD = re.compile(r'"rationale"\s*:\s*"(.*?)"\s*(?:,\s*"diff"\s*:|\})', re.DOTALL)

# Inside a JSON string: a valid escape (kept), any other backslash, a bare quote
_JSON_STRING_TOKEN = re.compile(r'\\(?:["\\/bfnrt]|u[0-9a-fA-F]{4})|\\|"')


def decode_json_string(body):
    """
    Decode the inside of a JSON string leniently: a backslash that does
    not start a valid JSON escape stays a literal backslash, a bare quote
    stays a quote and raw control characters are allowed. Models write
    PHP namespaces (\\Ushahidi\\Core\\...) without doubling the
    backslashes, which makes json.loads reject the whole reply (found in
    review, 2026-10-21). Returns `body` unchanged if it still fails.
    """

    def repair(match):

        token = match.group(0)

        return {"\\": "\\\\", '"': '\\"'}.get(token, token)

    try:

        return json.JSONDecoder(strict=False).decode('"' + _JSON_STRING_TOKEN.sub(repair, body) + '"')

    except ValueError:

        return body


def parse_refactor_reply(text, file):
    """
    {"diff", "rationale"} from the model reply. Accepts the requested
    JSON object (also inside a fence or after a <think> block), a JSON
    object json.loads rejects - raw newlines, or an undoubled PHP
    backslash such as \\Ushahidi\\Core - whose diff and rationale are then
    salvaged and decoded leniently, or a bare unified diff (rationale "").
    Raises GenerationError when there is no diff, when it does not start
    with a unified-diff header ("--- ", "+++ ", "@@", or "diff --git"),
    when it is still one line (escaped newlines that could not be
    decoded) or when it never mentions the chunk's file, so a
    hallucinated or mangled patch is never shown as a fix.
    """

    text = strip_fences(strip_reasoning(text))

    diff, rationale = None, ""

    match = re.search(r"\{.*\}", text, re.DOTALL)

    if match:

        try:

            data = json.loads(match.group(0))

        except ValueError:

            data = None

        if isinstance(data, dict) and data.get("diff"):

            diff = str(data["diff"])

            rationale = str(data.get("rationale") or "").strip()

    if diff is None:

        start = _DIFF_ANYWHERE.search(text)

        if start:

            diff = text[start.end():]

            # Inside a "diff": "..." string json.loads rejected: cut off the
            # object's tail, and keep the rationale instead of dropping it.
            # The header may follow the opening quote at once, on the next
            # line, or after a ```diff fence inside the string (found by the
            # review of 2026-10-22: those two left the tail in the diff)
            before = text[:start.start()]

            in_json = bool(start.group(0)) or bool(re.search(r'"diff"\s*:\s*"\s*(?:```\w*\s*)?$', before))

            if in_json:

                diff = re.split(r'"\s*,\s*"rationale"\s*:', diff, maxsplit=1)[0]

                diff = re.sub(r'"\s*\}\s*$', "", diff)

                found = _RATIONALE_FIELD.search(text)

                if found:

                    rationale = decode_json_string(found.group(1)).strip()

    if diff is None:

        raise GenerationError("model did not return a unified diff")

    if "\n" not in diff.strip():

        # Still a JSON string body (its newlines are "\n" escapes): the
        # strict parser gave up on a bad escape, or the model escaped twice
        diff = decode_json_string(diff)

    diff = strip_fences(diff).strip("\n") + "\n"

    if not _DIFF_START.match(diff):

        raise GenerationError("model did not return a unified diff (no ---/+++/@@ header)")

    if "\n" not in diff.rstrip("\n"):

        raise GenerationError("model returned the diff as a single line (its newlines could not be decoded)")

    name = PurePosixPath(str(file or "")).name

    if name and name not in diff:

        raise GenerationError(f"model did not return a unified diff for {file} (the diff never mentions it)")

    return {"diff": diff, "rationale": rationale}


def suggest_refactor(chunk, goal=None, model=None):
    """
    Propose ONE small, safe refactor or fix for a chunk as a unified diff
    against its file and line numbers. Returns {"diff", "rationale",
    "prompt_version"}. Raises llm.ModelNotAllowedError (an
    UnknownModelError, HTTP 422) for an "ollama:" model, GenerationError
    when no LLM is configured, the call fails, or the reply is not a
    unified diff for that file.
    """

    if is_local_model(model):

        # Measured 2026-10-07 on the dev VM: the local 3B model writes
        # 0.6-1.5 tokens/s, so a 700-token diff would outlast OLLAMA_TIMEOUT,
        # and the 160-token local budget is too short to hold a diff.
        # Refuse at once instead of failing after minutes. The client chose
        # the model, so this is a 422 (a choice error), not a 502.
        raise llm_module.ModelNotAllowedError(
            "The local model is too slow to write a diff within the time limit; "
            "pick a Groq model for Suggest refactor."
        )

    llm = _tool_llm(model)

    goal = (goal or "").strip() or "Improve readability or robustness without changing behaviour."

    prompt, version = prompts.render("refactor", goal=goal, **tool_fields(chunk))

    reply = _tool_complete(llm, prompt, model)

    parsed = parse_refactor_reply(reply, chunk.get("source"))

    parsed["prompt_version"] = version

    return parsed
