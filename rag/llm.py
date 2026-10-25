import json
import inspect
import re
import threading
import time
import urllib.error
import urllib.request

import config
import prompts


# Characters of code shown per result to the reranker (keeps the
# request small enough for Groq's payload limit)
RERANK_PREVIEW_CHARS = config.RERANK_PREVIEW_CHARS

# A key whose "try again in N s" hint is at most this long is worth a
# short wait before falling back to the slow local model
SHORT_WAIT_SECONDS = 10

# Prefix of a model id that names the local Ollama model ("ollama:llama3.2:3b")
LOCAL_MODEL_PREFIX = "ollama:"


class LLMRequestError(RuntimeError):
    """The LLM could not be reached or kept refusing the request."""


class UnknownModelError(LLMRequestError, ValueError):
    """
    A request named a model id that is not in config.LLM_MODELS. Both an
    LLMRequestError (so generator turns it into a GenerationError with the
    same text) and a ValueError (so an API layer can answer 422). Base
    class of every "the client picked a model it cannot use" error.
    """


class ModelNotAllowedError(UnknownModelError):
    """
    A configured model id that this particular call cannot use: the local
    CPU model for Suggest refactor (a diff outlasts OLLAMA_TIMEOUT). A
    subclass of UnknownModelError, so the API answers 422 for both - the
    client chose the model, nothing failed on the server (it used to be a
    GenerationError, i.e. a misleading 502).
    """


# ============================================================
# Error classification
# ============================================================
# LLMClient._try_keys asks is_rate_limit BEFORE is_bad_key. Groq's 429
# text quotes token counts ("Limit 6000, Used 401, Requested 403"), and
# the old bad-key pattern (a bare 401/403 anywhere) read those as an
# authentication failure and dropped a working key for the rest of the
# process (review finding, 2026-10-21).

def is_rate_limit(message):

    return re.search(r"rate.?limit|\b429\b|\b413\b", message, re.IGNORECASE) is not None


def is_bad_key(message):
    """
    A real authentication failure: the SDK's status line ("Error code:
    401" / "Error code: 403") or Groq's wording ("Invalid API Key",
    "invalid_api_key", authentication). A bare 401 or 403 elsewhere in the
    text - a token count in a rate-limit message - is not one.
    """

    return re.search(
        r"(?:error|status) code:?\s*40[13]\b|invalid.?api.?key|authentication", message, re.IGNORECASE,
    ) is not None


def describe_key_failures(errors, rejected, keys):
    """
    Why the Groq keys did not answer, for the note on an answer the local
    model wrote instead: "No Groq key is configured", or "No Groq key
    could answer (rate-limited or rejected)" naming only what actually
    happened. `errors` are the last pass's "key N: message" strings,
    `rejected` the number of keys skipped as dead, `keys` the key count.
    The old note said "rate-limited" even when every key was rejected.
    """

    if not keys:

        return "No Groq key is configured"

    kinds = []

    if any(is_rate_limit(e) for e in errors):

        kinds.append("rate-limited")

    if rejected:

        kinds.append("rejected")

    if any(not is_rate_limit(e) and not is_bad_key(e) for e in errors):

        kinds.append("failing")

    if not kinds:

        return "No Groq key could answer"

    joined = kinds[0] if len(kinds) == 1 else ", ".join(kinds[:-1]) + " or " + kinds[-1]

    return f"No Groq key could answer ({joined})"


def is_model_not_found(message):
    """
    Groq answers an unknown or retired model id with HTTP 404
    "model_not_found" / "does not exist". Seen on 2026-10-21 with a
    preview model; it is the same for every key, so it is never retried
    and must not be reported as a rate limit.
    """

    return re.search(r"model.?not.?found|\b404\b|does not exist|has been decommissioned", message, re.IGNORECASE) is not None


# ============================================================
# Model selection
# ============================================================

def is_local_model(model):
    """True for "ollama:<name>" ids, which run on the local CPU model."""

    return bool(model) and str(model).startswith(LOCAL_MODEL_PREFIX)


def validate_model(model):
    """
    Return `model` (or None) when it is allowed, else raise
    UnknownModelError naming the allowed ids. None means "the default".
    """

    if model is None or model == "":

        return None

    if model not in config.LLM_MODELS:

        raise UnknownModelError(
            f"Unknown model {model!r}. Allowed models: {', '.join(config.LLM_MODELS)} (set LLM_MODELS to change the list)."
        )

    return model


def retry_after_seconds(message):
    """
    Seconds Groq asks us to wait ("Please try again in 2.699s"), or None.
    """

    match = re.search(r"try again in ([\d.]+)\s*(ms|s)", message)

    if not match:

        return None

    value = float(match.group(1))

    return value / 1000 if match.group(2) == "ms" else value


# Prompt size estimate for the reply cap: code tokenizes at roughly 3-4
# characters per token, so 3 overestimates the prompt and keeps the cap safe
PROMPT_CHARS_PER_TOKEN = 3.0

# Room left between prompt + reply and the per-minute budget
REPLY_SAFETY_TOKENS = 250

# Below this a reply is useless (the answer JSON alone is longer)
MIN_REPLY_TOKENS = 256


def estimate_tokens(text):
    """Conservative token count of a prompt (characters / PROMPT_CHARS_PER_TOKEN)."""

    return int(len(text or "") / PROMPT_CHARS_PER_TOKEN) + 1


def reply_cap(prompt, wanted=None):
    """
    max_tokens for one Groq request: the smallest of the room the token
    budget of one key leaves after the prompt (config.GROQ_TPM_BUDGET), the
    key's output budget per minute (config.GROQ_OUTPUT_TPM) and `wanted`
    (else config.GROQ_REPLY_TOKENS; 0 = no extra limit); never below
    MIN_REPLY_TOKENS.
    """

    room = config.GROQ_TPM_BUDGET - estimate_tokens(prompt) - REPLY_SAFETY_TOKENS

    room = min(room, config.GROQ_OUTPUT_TPM)

    wanted = int(wanted or config.GROQ_REPLY_TOKENS or room)

    return max(MIN_REPLY_TOKENS, min(wanted, room))


def overshoot(message):
    """How many tokens a "Request too large" error says the request was over the limit, else None."""

    budget = re.search(r"Limit (\d+), Requested (\d+)", message or "")

    if not budget:

        return None

    return int(budget.group(2)) - int(budget.group(1))


def _accepts_max_tokens(client):
    """True when client.invoke takes a per-call max_tokens (ChatGroq does via **kwargs; simple fakes do not)."""

    try:

        parameters = inspect.signature(client.invoke).parameters.values()

    except (TypeError, ValueError, AttributeError):

        return False

    return any(p.kind is p.VAR_KEYWORD or p.name == "max_tokens" for p in parameters)


def prompt_too_large(message):
    """
    A single prompt bigger than the per-minute budget never fits, so
    there is no point retrying it (with any key).
    """

    budget = re.search(r"Limit (\d+), Requested (\d+)", message)

    return bool(budget) and "Used" not in message and int(budget.group(2)) > int(budget.group(1))


# ============================================================
# Providers
# ============================================================

def make_groq_client(api_key, max_tokens=None, model=None):
    """ChatGroq client for one key; `model` defaults to config.GROQ_MODEL."""

    from langchain_groq import ChatGroq

    return ChatGroq(
        groq_api_key=api_key,
        model_name=model or config.GROQ_MODEL,
        temperature=0,
        max_tokens=max_tokens,
    )


def ollama_complete(prompt, max_tokens=None, model=None, host=None, timeout=None):
    """
    Ask the local Ollama server for a completion. Slow on CPU (minutes
    for a long answer), so this is the end of the fallback chain.
    """

    model = model or config.ollama_model()

    payload = {
        "model": model,
        "messages": [{"role": "user", "content": prompt}],
        "stream": False,
        "options": {
            "temperature": 0,
            "num_ctx": config.OLLAMA_NUM_CTX,
            "num_predict": max_tokens or 1200,
        },
    }

    request = urllib.request.Request(
        f"{(host or config.OLLAMA_HOST).rstrip('/')}/api/chat",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )

    try:

        with urllib.request.urlopen(request, timeout=timeout or config.OLLAMA_TIMEOUT) as response:

            body = json.loads(response.read().decode("utf-8"))

    except (urllib.error.URLError, OSError, ValueError) as error:

        raise LLMRequestError(f"Local model {model} unavailable: {error}") from error

    return (body.get("message") or {}).get("content", "")


# Keys rejected with 401/403, shared by every client in this process
# (get_llm() builds a new client per request) and guarded by a lock
_DEAD_KEYS = set()

_dead_keys_lock = threading.Lock()


class LLMClient:
    """
    One LLM entry point with a strict fallback chain:

        Groq key 1 -> key 2 -> ... -> key N -> local Ollama model

    Every request starts at key 1. A key that is rate limited (per minute
    or per day) hands over to the next one immediately; a key that is
    rejected (401/403) is skipped for the rest of the process. When every
    key failed and the shortest "try again in N s" hint is short, the
    keys get one more pass after that wait. Only then does the local
    model answer (if configured and `fallback` is allowed for the call).
    """

    def __init__(self, api_keys, max_tokens=None, ollama_model="", model=None):

        self.api_keys = list(api_keys)

        self.max_tokens = max_tokens

        self.ollama_model = ollama_model

        # Groq model id for every key of this client (None = config.GROQ_MODEL)
        self.model = None if is_local_model(model) else (model or config.GROQ_MODEL)

        # The request picked the local model by name: it is the provider, not a fallback
        self.local_only = is_local_model(model)

        self.clients = [None] * len(self.api_keys)   # built lazily

        with _dead_keys_lock:

            self.dead = {index for index, key in enumerate(self.api_keys) if key in _DEAD_KEYS}

        self.last_provider = None

        # Model id that wrote the last reply: the Groq id, or "ollama:<name>"
        self.last_model = None

        # Why the last reply came from the local fallback (describe_key_failures), else None
        self.fallback_reason = None

    def _client(self, index):

        if self.clients[index] is None:

            self.clients[index] = make_groq_client(self.api_keys[index], self.max_tokens, model=self.model)

        return self.clients[index]

    def _try_keys(self, prompt):
        """One pass over the keys. Returns (text, shortest_wait, errors)."""

        shortest_wait = None

        errors = []

        # Reply room this request reserves (see config.GROQ_TPM_BUDGET)
        cap = reply_cap(prompt, self.max_tokens)

        shrunk = False

        index = 0

        while index < len(self.api_keys):

            if index in self.dead:

                index += 1

                continue

            try:

                client = self._client(index)

                reply = client.invoke(prompt, max_tokens=cap) if _accepts_max_tokens(client) else client.invoke(prompt)

                text = reply.content

                record_usage(self.model or config.GROQ_MODEL, reply)

                self.last_provider = f"groq#{index + 1}"

                self.last_model = self.model or config.GROQ_MODEL

                return text, None, errors

            except Exception as error:

                message = str(error)

                errors.append(f"key {index + 1}: {message[:160]}")

                # Too large for the per-minute budget: shrink the reserved reply
                # by the overshoot Groq reports and try the same key once more
                if prompt_too_large(message) and not shrunk:

                    smaller = cap - (overshoot(message) or cap // 2) - REPLY_SAFETY_TOKENS

                    if smaller >= MIN_REPLY_TOKENS:

                        print(f"Groq request too large with max_tokens={cap}; retrying with {smaller}.")

                        cap, shrunk = smaller, True

                        continue

                if prompt_too_large(message):

                    raise LLMRequestError(
                        "Prompt is larger than the model's per-minute token budget; nothing to retry."
                    ) from error

                # The same id is unknown for every key: fail at once with the real reason
                if is_model_not_found(message) and not is_rate_limit(message):

                    raise LLMRequestError(
                        f"Model {self.model or config.GROQ_MODEL!r} is not available on Groq (model_not_found). "
                        f"Pick one of: {', '.join(m for m in config.LLM_MODELS if not is_local_model(m))}. "
                        f"[{message[:160]}]"
                    ) from error

                # Rate limit first: a 429 quotes token counts that may read "401"/"403"
                if is_rate_limit(message):

                    hint = retry_after_seconds(message)

                    if hint is not None and (shortest_wait is None or hint < shortest_wait):

                        shortest_wait = hint

                    print(f"Groq key {index + 1} rate limited; trying the next key.")

                    index += 1

                    continue

                if is_bad_key(message):

                    self.dead.add(index)

                    with _dead_keys_lock:

                        _DEAD_KEYS.add(self.api_keys[index])

                    print(f"Groq key {index + 1} rejected ({message[:80]}); skipping it from now on.")

                    index += 1

                    continue

                print(f"Groq key {index + 1} failed ({message[:80]}); trying the next key.")

                index += 1

        return None, shortest_wait, errors

    def complete(self, prompt, attempts=2, max_wait=20, fallback=True, local_prompt=None, local_max_tokens=None):
        """
        Text reply for `prompt`. When every key is exhausted and `fallback`
        is allowed, the local model gets `local_prompt` (a smaller prompt
        suited to a slow CPU model) or, if none is given, `prompt`; then
        `fallback_reason` says why Groq did not answer (None when Groq
        answered or the local model was picked by name).
        """

        self.fallback_reason = None

        if not self.api_keys and not (fallback and self.ollama_model):

            if self.ollama_model:

                raise LLMRequestError(
                    f"Local model {self.ollama_model} is not allowed for this call (CPU inference takes ~85 s); "
                    "pick a Groq model."
                )

            raise LLMRequestError("No LLM configured.")

        errors = []

        for attempt in range(1, attempts + 1):

            if self.api_keys:

                text, shortest_wait, errors = self._try_keys(prompt)

                if text is not None:

                    return text

                # A short pause may free a key, which beats minutes of CPU inference
                if attempt < attempts and shortest_wait is not None and shortest_wait <= min(max_wait, SHORT_WAIT_SECONDS):

                    print(f"All Groq keys limited; waiting {shortest_wait:.1f}s before the next pass.")

                    time.sleep(shortest_wait + 0.5)

                    continue

            break

        if fallback and self.ollama_model:

            if not self.local_only:

                self.fallback_reason = describe_key_failures(errors, len(self.dead), len(self.api_keys))

                print(f"{self.fallback_reason}; answering with local {self.ollama_model} (slow).")

            text = ollama_complete(local_prompt or prompt, local_max_tokens or self.max_tokens, self.ollama_model)

            self.last_provider = f"ollama:{self.ollama_model}"

            self.last_model = f"{LOCAL_MODEL_PREFIX}{self.ollama_model}"

            return text

        detail = "; ".join(errors[-2:]) if errors else "no usable key"

        # Only call it a rate limit when that is what every key said; a
        # network error or a bad request must show its own message
        if errors and all(is_rate_limit(e) for e in errors):

            raise LLMRequestError(
                f"Groq rate limit reached on all {len(self.api_keys)} key(s) (HTTP 429). "
                f"Wait a minute and try again. [{detail}]"
            )

        raise LLMRequestError(f"Groq request failed on all {len(self.api_keys)} key(s). [{detail}]")


# Per thread, because the web server answers several requests at once
_LAST_PROVIDER = threading.local()

# Token usage of this thread's Groq calls since reset_usage() (rerank + answer of one request)
_USAGE = threading.local()


def reset_usage():
    _USAGE.calls = []


def record_usage(model, reply):
    """Remember the token counts Groq returned for one reply (response_metadata["token_usage"])."""

    meta = getattr(reply, "response_metadata", None) or {}
    usage = meta.get("token_usage") or meta.get("usage") or {}
    if not hasattr(_USAGE, "calls"):
        _USAGE.calls = []
    _USAGE.calls.append({"model": model, "prompt": usage.get("prompt_tokens"), "completion": usage.get("completion_tokens")})


def usage_summary():
    calls = list(getattr(_USAGE, "calls", []))
    return {
        "calls": calls,
        "prompt_tokens": sum(int(c.get("prompt") or 0) for c in calls),
        "completion_tokens": sum(int(c.get("completion") or 0) for c in calls),
    }


def last_provider():
    """Which provider produced this thread's most recent completion (groq#N / ollama:model)."""

    return getattr(_LAST_PROVIDER, "name", None)


def last_model():
    """Model id that wrote this thread's most recent completion (Groq id or "ollama:<name>")."""

    return getattr(_LAST_PROVIDER, "model", None)


def last_fallback_reason():
    """
    Why this thread's most recent completion came from the local model
    instead of Groq ("No Groq key could answer (rate-limited)", ...), or
    None when Groq answered or the local model was picked by name. Lets
    the API word its note from the key chain's actual errors.
    """

    return getattr(_LAST_PROVIDER, "fallback_reason", None)


def get_llm(max_tokens=None, model=None):
    """
    Return an LLMClient (Groq key chain + optional local fallback), or
    None when nothing is configured. Built lazily so the rest of the app
    (and the unit tests) work without langchain installed or a key set.
    max_tokens caps the reply; Groq's free tier allows only ~1,000
    output tokens per minute, so tools keep their requests small.

    `model` selects one id from config.LLM_MODELS for this client (an
    unknown id raises UnknownModelError). "ollama:<name>" returns a client
    with no Groq keys whose only provider is that local model; callers
    must pass fallback=True to let it answer.
    """

    model = validate_model(model)

    if is_local_model(model):

        return LLMClient([], max_tokens=max_tokens, ollama_model=model[len(LOCAL_MODEL_PREFIX):], model=model)

    keys = config.groq_api_keys()

    local = config.ollama_model()

    if not keys and not local:

        return None

    return LLMClient(keys, max_tokens=max_tokens, ollama_model=local, model=model)


def invoke_with_retry(llm, prompt, attempts=4, max_wait=65, fallback=True, local_prompt=None, local_max_tokens=None):
    """
    Send one prompt and return the reply text.

    With an LLMClient this walks the key chain (and the local fallback
    when `fallback` is true). With a plain single-key client it waits out
    Groq's "try again in N s" hints (at most max_wait seconds per try).
    Raises LLMRequestError when the request keeps failing or the prompt
    is too large for the budget.
    """

    if hasattr(llm, "complete"):

        text = llm.complete(
            prompt, attempts=attempts, max_wait=max_wait, fallback=fallback,
            local_prompt=local_prompt, local_max_tokens=local_max_tokens,
        )

        _LAST_PROVIDER.name = llm.last_provider

        _LAST_PROVIDER.model = getattr(llm, "last_model", None)

        _LAST_PROVIDER.fallback_reason = getattr(llm, "fallback_reason", None)

        return text

    last_error = ""

    for attempt in range(1, attempts + 1):

        try:

            text = llm.invoke(prompt).content

            _LAST_PROVIDER.name = "groq#1"

            _LAST_PROVIDER.model = getattr(llm, "model_name", None) or config.GROQ_MODEL

            _LAST_PROVIDER.fallback_reason = None

            return text

        except Exception as error:

            last_error = str(error)

            if not is_rate_limit(last_error):

                raise LLMRequestError(f"LLM request failed: {last_error[:300]}") from error

            if prompt_too_large(last_error):

                raise LLMRequestError(
                    "Prompt is larger than the model's per-minute token budget; nothing to retry."
                ) from error

            if attempt == attempts:

                break

            # Groq usually says how long to wait; otherwise back off briefly
            wait = min(max_wait, (retry_after_seconds(last_error) or 2.0) + 0.5)

            print(f"LLM rate limit hit, waiting {wait:.1f}s (attempt {attempt}/{attempts})...")

            time.sleep(wait)

    raise LLMRequestError(
        f"Groq rate limit reached (HTTP 429) after {attempts} attempts. Wait a minute and try again."
    )


def strip_reasoning(text):
    """
    Reasoning models (e.g. Qwen3) may prefix their answer with a
    <think>...</think> block. Remove it so it is never parsed as
    the answer.
    """

    text = re.sub(r"<think>.*?</think>", "", text or "", flags=re.DOTALL)

    # An unterminated <think> block means the answer was cut off
    text = re.sub(r"<think>.*", "", text, flags=re.DOTALL)

    return text.strip()


def parse_rerank_order(text):
    """
    Turn the LLM reply into a list of 1-based result positions.
    Only the last non-empty line is used, since that is where the
    "4, 1, 7" style answer appears.
    """

    lines = [
        line
        for line in strip_reasoning(text).splitlines()
        if line.strip()
    ]

    if not lines:

        return []

    return [int(x) for x in re.findall(r"\b\d+\b", lines[-1])]


# ============================================================
# Reranker
# ============================================================

def format_rerank_results(results):
    """The numbered RESULT blocks of the rerank prompt (previews cut to RERANK_PREVIEW_CHARS)."""

    blocks = []

    for rank, r in enumerate(results, 1):

        preview = r["content"][:RERANK_PREVIEW_CHARS]

        if len(r["content"]) > RERANK_PREVIEW_CHARS:

            preview += "\n..."

        blocks.append(f"""
RESULT {rank}
Source: {r['source']}
Namespace: {r['namespace']}
Class: {r['class']}
Method: {r['method']}
Type: {r['type']}
Code:
{preview}
""")

    return "".join(blocks)


def build_rerank_prompt(question, results, version=None):
    """
    Render prompts "rerank" at `version` (default v1, text unchanged since
    2026-10-07). v2 names the candidates' repository and language
    (prompts.repository_fields); v1 ignores those fields.
    """

    text, _ = prompts.render(
        "rerank", version, question=question, results=format_rerank_results(results), **prompts.repository_fields(results),
    )

    return text


def rerank(question, results, model=None, allow_local=False):
    """
    Ask the LLM to reorder results.
    Returns a list of 1-based positions, or None when the LLM is not
    available or fails (the caller then keeps the hybrid order).
    Reranking uses the Groq keys only: the local fallback model would
    take minutes on CPU and rank poorly, so the hybrid order is kept
    when every key is exhausted. `model` picks a Groq model id for this
    call; an "ollama:<name>" id is skipped (None) unless `allow_local`
    is set, which the model-comparison tool uses deliberately.
    """

    try:

        llm = get_llm(model=model)

    except UnknownModelError as error:

        print(f"LLM reranking skipped: {error}")

        return None

    if llm is None or (not getattr(llm, "api_keys", True) and not allow_local):

        return None

    try:

        # Short waits only (at most ~10 s): reranking must not hold up the answer
        reply = invoke_with_retry(
            llm, build_rerank_prompt(question, results), attempts=2, max_wait=10, fallback=allow_local,
        )

    except LLMRequestError as error:

        print(f"LLM reranking failed, keeping hybrid order: {error}")

        return None

    order = parse_rerank_order(reply)

    if not order:

        print("LLM reranker returned no usable order, keeping hybrid order.")

        return None

    return order
