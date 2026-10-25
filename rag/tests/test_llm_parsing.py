import json

import pytest
import config
import generator
import llm
from generator import build_answer_prompt, parse_answer
from llm import build_rerank_prompt, parse_rerank_order, strip_reasoning


RESULT = {
    "source": "src/A.php",
    "namespace": "N",
    "class": "A",
    "method": "run",
    "type": "method",
    "start_line": 3,
    "end_line": 9,
    "content": "x" * 5000,
}


def test_strip_reasoning_removes_think_block():
    assert strip_reasoning("<think>result 7 looks best</think>\n2, 1") == "2, 1"
    assert strip_reasoning("<think>cut off mid thought 4, 5") == ""


def test_rerank_order_ignores_numbers_in_reasoning():
    reply = "<think>Result 7 mentions line 42 but result 2 is better</think>\n2, 1, 3"
    assert parse_rerank_order(reply) == [2, 1, 3]


def test_rerank_order_uses_last_line_only():
    assert parse_rerank_order("Here is the ranking for 10 results:\n4, 1, 7") == [4, 1, 7]
    assert parse_rerank_order("") == []


def test_rerank_prompt_truncates_code():
    prompt = build_rerank_prompt("q", [RESULT])
    assert "RESULT 1" in prompt
    assert "x" * (llm.RERANK_PREVIEW_CHARS + 1) not in prompt


def test_parse_answer_valid_json_with_fences_and_reasoning():
    reply = '<think>hmm</think>```json\n{"simple": "S", "technical": "T", "diagram_type": "mermaid", "diagram_code": "graph TD; A-->B"}\n```'

    answer = parse_answer(reply)

    assert answer == {
        "simple": "S",
        "technical": "T",
        "diagram_type": "mermaid",
        "diagram_code": "graph TD; A-->B",
    }


def test_parse_answer_drops_diagram_type_without_code():
    answer = parse_answer('{"simple": "S", "technical": "T", "diagram_type": "mermaid", "diagram_code": null}')
    assert answer["diagram_type"] is None


def test_parse_answer_falls_back_to_plain_text():
    answer = parse_answer("Sorry, plain text answer.")
    assert answer["simple"] == "Sorry, plain text answer."
    assert answer["diagram_type"] is None


def test_answer_prompt_truncates_and_cites_lines():
    prompt = build_answer_prompt("q", [RESULT])
    assert "src/A.php (lines 3-9)" in prompt
    assert "[CONTENT TRUNCATED FOR SIZE]" in prompt


def test_no_api_key_means_no_llm(monkeypatch):
    for name in ("GROQ_API_KEY", "GROQ_API_KEYS", "OLLAMA_MODEL"):
        monkeypatch.delenv(name, raising=False)

    assert llm.get_llm() is None
    assert llm.rerank("q", [RESULT]) is None
    assert generator.generate_answer("q", [RESULT]) is None


def test_retry_hint_parsing():
    msg = "Rate limit reached ... Limit 1000, Used 377, Requested 668. Please try again in 2.699999999s. Need more"
    assert llm.retry_after_seconds(msg) == pytest.approx(2.7, abs=0.01)
    assert llm.retry_after_seconds("try again in 350ms") == pytest.approx(0.35)
    assert llm.retry_after_seconds("no hint here") is None
    assert llm.is_rate_limit(msg) and not llm.is_rate_limit("connection refused")
    # Budget partly used: worth retrying. Single prompt over the limit: not.
    assert llm.prompt_too_large(msg) is False
    assert llm.prompt_too_large("413 ... on input tokens per minute (ITPM): Limit 7000, Requested 13209") is True


def test_invoke_with_retry_waits_then_succeeds(monkeypatch):
    class Reply:
        content = "2, 1"

    class FlakyLLM:
        calls = 0

        def invoke(self, messages):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("Error code: 429 - rate_limit_exceeded ... Please try again in 0.01s")
            return Reply()

    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    flaky = FlakyLLM()

    assert llm.invoke_with_retry(flaky, "p", attempts=3, max_wait=5) == "2, 1"
    assert flaky.calls == 2


def test_invoke_with_retry_gives_up(monkeypatch):
    class DeadLLM:
        def invoke(self, messages):
            raise RuntimeError("Error code: 429 - rate_limit_exceeded. Please try again in 0.01s")

    monkeypatch.setattr(llm.time, "sleep", lambda s: None)

    with pytest.raises(llm.LLMRequestError):
        llm.invoke_with_retry(DeadLLM(), "p", attempts=2)


# ---- key chain + local fallback ------------------------------------------

class _Reply:
    def __init__(self, content):
        self.content = content


class _Key:
    """Fake ChatGroq client: raises the configured error or answers."""

    def __init__(self, error=None, answer="ok"):
        self.error, self.answer, self.calls = error, answer, 0

    def invoke(self, prompt):
        self.calls += 1
        if self.error:
            raise RuntimeError(self.error)
        return _Reply(self.answer)


RATE_LIMITED = "Error code: 429 - rate_limit_exceeded ... Please try again in 2.5s"


@pytest.fixture(autouse=True)
def fresh_dead_keys(monkeypatch):
    """Rejected keys are remembered process-wide; keep tests independent."""
    monkeypatch.setattr(llm, "_DEAD_KEYS", set())


def make_client(*keys, ollama=""):
    client = llm.LLMClient(["k%d" % i for i in range(len(keys))], ollama_model=ollama)
    client.clients = list(keys)
    return client


def test_keys_are_tried_in_order_and_the_first_working_one_answers(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    k1, k2, k3 = _Key(RATE_LIMITED), _Key(answer="from key 2"), _Key(answer="from key 3")
    client = make_client(k1, k2, k3)

    assert client.complete("p") == "from key 2"
    assert client.last_provider == "groq#2"
    assert (k1.calls, k2.calls, k3.calls) == (1, 1, 0)

    # the next request starts again at key 1 (its limit may have cleared)
    k1.error = None
    k1.answer = "from key 1"
    assert client.complete("p") == "from key 1" and client.last_provider == "groq#1"


def test_rejected_key_is_skipped_for_the_rest_of_the_process(monkeypatch):
    k1, k2 = _Key("Error code: 401 - invalid_api_key"), _Key(answer="two")
    client = make_client(k1, k2)

    assert client.complete("p") == "two"
    assert client.complete("p") == "two"
    assert k1.calls == 1 and 0 in client.dead


def test_all_keys_exhausted_falls_back_to_local_model(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    calls = []
    monkeypatch.setattr(llm, "ollama_complete", lambda prompt, max_tokens=None, model=None, **kw: calls.append((prompt, model)) or "local answer")
    client = make_client(_Key(RATE_LIMITED), _Key(RATE_LIMITED), ollama="llama3.2:3b")

    assert client.complete("p", attempts=2) == "local answer"
    assert client.last_provider == "ollama:llama3.2:3b"
    assert calls == [("p", "llama3.2:3b")]


def test_short_hint_waits_once_before_falling_back(monkeypatch):
    waits = []
    monkeypatch.setattr(llm.time, "sleep", lambda s: waits.append(s))
    k1 = _Key(RATE_LIMITED)
    client = make_client(k1, ollama="llama3.2:3b")
    monkeypatch.setattr(llm, "ollama_complete", lambda *a, **k: "local")

    # first pass limited (hint 2.5 s) -> wait -> second pass: key works again
    def flaky(prompt):
        k1.calls += 1
        if k1.calls == 1:
            raise RuntimeError(RATE_LIMITED)
        return _Reply("groq again")
    k1.invoke = flaky

    assert client.complete("p", attempts=2) == "groq again"
    assert waits == [3.0] and client.last_provider == "groq#1"


def test_rerank_never_uses_the_local_model(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm, "ollama_complete", lambda *a, **k: pytest.fail("local model must not rerank"))
    client = make_client(_Key(RATE_LIMITED), ollama="llama3.2:3b")

    with pytest.raises(llm.LLMRequestError):
        client.complete("p", attempts=1, fallback=False)


def test_no_keys_and_no_local_model_raises():
    with pytest.raises(llm.LLMRequestError):
        llm.LLMClient([], ollama_model="").complete("p")


def test_get_llm_reads_the_ordered_key_list(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "gsk_a, gsk_b ,gsk_c")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:3b")
    client = llm.get_llm(max_tokens=50)

    assert client.api_keys == ["gsk_a", "gsk_b", "gsk_c"]
    assert client.ollama_model == "llama3.2:3b" and client.max_tokens == 50


def test_ollama_request_shape(monkeypatch):
    captured = {}

    class Response:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def read(self): return b'{"message": {"role": "assistant", "content": "hi"}}'

    def fake_urlopen(request, timeout=None):
        captured["url"] = request.full_url
        captured["body"] = json.loads(request.data)
        captured["timeout"] = timeout
        return Response()

    monkeypatch.setattr(llm.urllib.request, "urlopen", fake_urlopen)
    assert llm.ollama_complete("hello", max_tokens=77, model="llama3.2:3b", host="http://h:11434/", timeout=9) == "hi"
    assert captured["url"] == "http://h:11434/api/chat" and captured["timeout"] == 9
    assert captured["body"]["model"] == "llama3.2:3b" and captured["body"]["options"]["num_predict"] == 77
    assert captured["body"]["messages"] == [{"role": "user", "content": "hello"}] and captured["body"]["stream"] is False


# ---- local fallback answers -----------------------------------------------

GARBAGE = "TSA withinphonhaus底 cold ColdColdWithinwithin Within within within within within within within within"


def test_degenerate_local_output_is_detected():
    assert generator.looks_degenerate(GARBAGE)                      # the junk seen on the dev VM
    assert generator.looks_degenerate("ok")                         # too short
    assert generator.looks_degenerate("的的的 这是 一个 测试 句子 很好")    # mostly non-Latin
    assert not generator.looks_degenerate(
        "Incoming SMS reports are parsed in SMSSyncController::incoming, which reads the "
        "message and from fields and hands them to the data source."
    )


def test_local_prompt_is_compact():
    big = dict(RESULT, content="x" * 5000)
    prompt = generator.build_local_prompt("Where is SMS parsed?", [big, big, big])

    assert prompt.count("CODE ") == generator.LOCAL_CONTEXT_CHUNKS
    assert "x" * (generator.LOCAL_CONTEXT_CHARS + 1) not in prompt
    assert len(prompt) < 2500 and "QUESTION: Where is SMS parsed?" in prompt


def test_client_sends_the_local_prompt_to_the_local_model(monkeypatch):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    seen = []
    monkeypatch.setattr(llm, "ollama_complete", lambda prompt, max_tokens=None, model=None, **kw: seen.append((prompt, max_tokens)) or "local")
    client = make_client(_Key(RATE_LIMITED), ollama="llama3.2:3b")

    assert client.complete("big prompt", attempts=1, local_prompt="small prompt", local_max_tokens=160) == "local"
    assert seen == [("small prompt", 160)]


def test_generate_answer_wraps_local_text_and_rejects_junk(monkeypatch):
    class LocalOnly:
        api_keys, ollama_model, last_provider = [], "llama3.2:3b", "ollama:llama3.2:3b"

        def __init__(self, text):
            self.text = text

        def complete(self, prompt, **kwargs):
            assert kwargs["local_prompt"].startswith("You are a codebase assistant")
            return self.text

    good = "SMS reports are parsed in SMSSyncController::incoming in the SMSSync data source."
    monkeypatch.setattr(generator, "get_llm", lambda: LocalOnly(good))
    answer = generator.generate_answer("q", [RESULT])
    assert answer == {"simple": good, "technical": "", "diagram_type": None, "diagram_code": None}

    monkeypatch.setattr(generator, "get_llm", lambda: LocalOnly(GARBAGE))
    with pytest.raises(generator.GenerationError, match="unusable text"):
        generator.generate_answer("q", [RESULT])


def test_rejected_key_is_remembered_by_later_clients():
    first = make_client(_Key("Error code: 401 - invalid_api_key"), _Key(answer="two"))
    assert first.complete("p") == "two"

    # a new client for the next request (same key strings) skips the bad key at once
    later = make_client(_Key(answer="must not be called"), _Key(answer="two again"))
    assert later.dead == {0}
    assert later.complete("p") == "two again"
    assert later.clients[0].calls == 0


# ---- per-call model selection (2026-10-21) --------------------------------

class _FakeChatGroq:
    """Records the constructor arguments make_groq_client passes to langchain's ChatGroq."""

    def __init__(self, **kwargs):
        self.kwargs = kwargs

    def invoke(self, prompt):
        return _Reply(f"from {self.kwargs['model_name']}")


@pytest.fixture
def fake_langchain(monkeypatch):
    import sys
    import types

    module = types.ModuleType("langchain_groq")
    module.ChatGroq = _FakeChatGroq
    monkeypatch.setitem(sys.modules, "langchain_groq", module)
    return module


def test_make_groq_client_uses_the_given_model_or_the_default(fake_langchain):
    assert llm.make_groq_client("k", max_tokens=5).kwargs == {
        "groq_api_key": "k", "model_name": config.GROQ_MODEL, "temperature": 0, "max_tokens": 5,
    }
    assert llm.make_groq_client("k", model="openai/gpt-oss-20b").kwargs["model_name"] == "openai/gpt-oss-20b"


def test_client_builds_every_key_with_its_model_and_records_last_model(fake_langchain):
    client = llm.LLMClient(["k1", "k2"], model="openai/gpt-oss-20b")

    assert client.model == "openai/gpt-oss-20b" and client.last_model is None
    assert client.complete("p") == "from openai/gpt-oss-20b"
    assert client.last_model == "openai/gpt-oss-20b" and client.last_provider == "groq#1"
    assert client.clients[0].kwargs["model_name"] == "openai/gpt-oss-20b"

    assert llm.LLMClient(["k1"]).model == config.GROQ_MODEL


def test_last_model_is_thread_local_and_set_with_last_provider(monkeypatch):
    client = make_client(_Key(answer="ok"))

    assert llm.invoke_with_retry(client, "p") == "ok"
    assert llm.last_model() == config.GROQ_MODEL and llm.last_provider() == "groq#1"

    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    monkeypatch.setattr(llm, "ollama_complete", lambda *a, **k: "local")
    local = make_client(_Key(RATE_LIMITED), ollama="llama3.2:3b")
    llm.invoke_with_retry(local, "p", attempts=1)
    assert llm.last_model() == "ollama:llama3.2:3b" and llm.last_provider() == "ollama:llama3.2:3b"

    class Plain:
        model_name = "openai/gpt-oss-120b"

        def invoke(self, prompt):
            return _Reply("x")

    llm.invoke_with_retry(Plain(), "p")
    assert llm.last_model() == "openai/gpt-oss-120b"


def test_validate_model_lists_allowed_ids():
    assert llm.validate_model(None) is None and llm.validate_model("") is None
    assert llm.validate_model(config.LLM_MODELS[0]) == config.LLM_MODELS[0]

    with pytest.raises(llm.UnknownModelError, match="Allowed models: " + config.LLM_MODELS[0]) as info:
        llm.validate_model("gpt-9")

    assert isinstance(info.value, ValueError) and isinstance(info.value, llm.LLMRequestError)
    assert "gpt-9" in str(info.value)


def test_get_llm_threads_the_model_and_builds_a_local_only_client(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "k1")
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:3b")
    monkeypatch.setattr(config, "LLM_MODELS", ["qwen/qwen3.8-27b", "openai/gpt-oss-20b", "ollama:llama3.2:3b"])

    assert llm.get_llm(model="openai/gpt-oss-20b").model == "openai/gpt-oss-20b"

    local = llm.get_llm(model="ollama:llama3.2:3b")
    assert local.api_keys == [] and local.ollama_model == "llama3.2:3b" and local.model is None

    with pytest.raises(llm.UnknownModelError):
        llm.get_llm(model="nope")


def test_local_only_client_answers_with_fallback_and_refuses_without(monkeypatch):
    monkeypatch.setattr(llm, "ollama_complete", lambda prompt, max_tokens=None, model=None, **kw: f"{model} says hi")
    client = llm.LLMClient([], ollama_model="llama3.2:3b", model="ollama:llama3.2:3b")

    assert client.complete("p", fallback=True) == "llama3.2:3b says hi"
    assert client.last_model == "ollama:llama3.2:3b"

    with pytest.raises(llm.LLMRequestError, match="not allowed for this call"):
        client.complete("p", fallback=False)


def test_model_not_found_is_reported_as_such_not_as_a_rate_limit():
    k1 = _Key("Error code: 404 - {'error': {'message': 'The model `foo` does not exist', 'code': 'model_not_found'}}")
    k2 = _Key(answer="never")
    client = make_client(k1, k2)

    with pytest.raises(llm.LLMRequestError) as info:
        client.complete("p", attempts=1)

    assert "not available on Groq (model_not_found)" in str(info.value)
    assert "rate limit" not in str(info.value).lower() and k2.calls == 0


def test_non_rate_limit_failures_are_not_called_a_rate_limit(monkeypatch):
    client = make_client(_Key("Connection error: name resolution failed"), _Key("Connection error: timeout"))

    with pytest.raises(llm.LLMRequestError, match="Groq request failed on all 2 key") as info:
        client.complete("p", attempts=1)

    assert "rate limit" not in str(info.value).lower()

    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    with pytest.raises(llm.LLMRequestError, match="rate limit reached on all 1 key"):
        make_client(_Key(RATE_LIMITED)).complete("p", attempts=1)


def test_rerank_forwards_the_model_and_skips_local_unless_allowed(monkeypatch):
    seen = {}

    class Client:
        api_keys = ["k"]

        def __init__(self, model):
            self.model = model

    def get_llm(max_tokens=None, model=None):
        seen["model"] = model
        return Client(model)

    monkeypatch.setattr(llm, "get_llm", get_llm)
    monkeypatch.setattr(llm, "invoke_with_retry", lambda client, prompt, **kw: seen.update(kw) or "2, 1")

    assert llm.rerank("q", [RESULT, RESULT], model="openai/gpt-oss-20b") == [2, 1]
    assert seen["model"] == "openai/gpt-oss-20b" and seen["fallback"] is False

    Client.api_keys = []
    assert llm.rerank("q", [RESULT], model="ollama:llama3.2:3b") is None
    assert llm.rerank("q", [RESULT], model="ollama:llama3.2:3b", allow_local=True) == [2, 1]
    assert seen["fallback"] is True


def test_rerank_with_unknown_model_keeps_hybrid_order(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "k1")

    assert llm.rerank("q", [RESULT], model="bogus") is None


# ---- rate limit vs rejected key (review finding 2026-10-21) ---------------
# Groq's 429 text quotes token counts. The bad-key check used to match a
# bare 401/403 anywhere and ran first, so these messages killed a working
# key for the whole process (_DEAD_KEYS).

LIMITED_USED_401 = (
    "Error code: 429 - {'error': {'message': 'Rate limit reached for model `qwen/qwen3.8-27b` on tokens per minute "
    "(TPM): Limit 6000, Used 401, Requested 5800. Please try again in 2.5s.', 'code': 'rate_limit_exceeded'}}"
)

LIMITED_REQUESTED_403 = (
    "Error code: 429 - {'error': {'message': 'Rate limit reached for model `qwen/qwen3.8-27b` on tokens per minute "
    "(TPM): Limit 6000, Used 5700, Requested 403. Please try again in 1.2s.', 'code': 'rate_limit_exceeded'}}"
)


@pytest.mark.parametrize("message", [LIMITED_USED_401, LIMITED_REQUESTED_403])
def test_a_rate_limit_quoting_401_or_403_never_kills_the_key(monkeypatch, message):
    monkeypatch.setattr(llm.time, "sleep", lambda s: None)
    k1, k2 = _Key(message), _Key(answer="two")
    client = make_client(k1, k2)

    assert llm.is_rate_limit(message) and not llm.is_bad_key(message)
    assert client.complete("p") == "two"
    assert client.dead == set() and llm._DEAD_KEYS == set()

    # the next request starts at key 1 again
    k1.error = None
    k1.answer = "one"
    assert make_client(k1, k2).complete("p") == "one" and k1.calls == 2


def test_rate_limit_is_checked_before_the_bad_key_test():
    # Defence in depth: should a 429 ever also read like an auth failure, it is only a rate limit
    both = "Error code: 429 - rate_limit_exceeded on the authentication service. Please try again in 1s"
    k1, k2 = _Key(both), _Key(answer="two")
    client = make_client(k1, k2)

    assert llm.is_rate_limit(both) and llm.is_bad_key(both)
    assert client.complete("p") == "two"
    assert client.dead == set() and llm._DEAD_KEYS == set()


@pytest.mark.parametrize("message, bad", [
    ("Error code: 401 - {'error': {'message': 'Invalid API Key', 'code': 'invalid_api_key'}}", True),
    ("Error code: 403 - {'error': {'message': 'Forbidden'}}", True),
    ("Invalid API Key", True),
    ("AuthenticationError: authentication failed", True),
    (LIMITED_USED_401, False),
    (LIMITED_REQUESTED_403, False),
    ("Connection error: 401 bytes read before reset", False),
])
def test_is_bad_key_matches_real_auth_failures_only(message, bad):
    assert llm.is_bad_key(message) is bad


# ---- "never goes dark": every LLM failure degrades, nothing raises ----------

class _Failing:
    """get_llm() stand-in whose every completion fails the way LLMClient does."""

    api_keys, ollama_model = ["k1"], ""

    def complete(self, prompt, **kwargs):
        raise llm.LLMRequestError("Groq request failed on all 1 key(s). [key 1: timeout]")


class _Replying:
    api_keys, ollama_model, last_provider, last_model = ["k1"], "", "groq#1", "qwen/qwen3.8-27b"

    def __init__(self, text):
        self.text = text

    def complete(self, prompt, **kwargs):
        return self.text


def test_rerank_keeps_the_hybrid_order_when_the_llm_fails(monkeypatch):
    monkeypatch.setattr(llm, "get_llm", lambda max_tokens=None, model=None: _Failing())

    assert llm.rerank("q", [RESULT, RESULT]) is None


@pytest.mark.parametrize("reply", ["I cannot rank these results.", "", "<think>4, 1</think>"])
def test_rerank_reply_without_numbers_is_none_not_an_empty_order(monkeypatch, reply):
    # [] would make the retriever report llm_used=True for an unchanged order
    monkeypatch.setattr(llm, "get_llm", lambda max_tokens=None, model=None: _Replying(reply))

    assert llm.rerank("q", [RESULT, RESULT]) is None


def test_ollama_unreachable_is_an_llm_request_error(monkeypatch):
    def refuse(request, timeout=None):
        raise llm.urllib.error.URLError("[Errno 111] Connection refused")

    monkeypatch.setattr(llm.urllib.request, "urlopen", refuse)

    with pytest.raises(llm.LLMRequestError, match="Local model llama3.2:3b unavailable"):
        llm.ollama_complete("p", model="llama3.2:3b", host="http://127.0.0.1:9")


def test_prompt_too_large_stops_the_whole_chain(monkeypatch):
    # A 413 for one prompt over the per-minute budget fails the same way on every key and is not worth minutes of CPU
    monkeypatch.setattr(llm, "ollama_complete", lambda *a, **k: pytest.fail("the local model must not be asked"))
    too_large = ("Error code: 413 - {'error': {'message': 'Request too large for model `qwen/qwen3.8-27b` on tokens per "
                 "minute (TPM): Limit 6000, Requested 9000, please reduce your message size and try again.'}}")
    k1, k2 = _Key(too_large), _Key(answer="never")
    client = make_client(k1, k2, ollama="llama3.2:3b")

    with pytest.raises(llm.LLMRequestError, match="larger than the model's per-minute token budget"):
        client.complete("p")

    # the overshoot (3,000) is larger than the whole reply reservation (at most GROQ_OUTPUT_TPM), so the
    # prompt itself is too big: stop at once, on no other key and without the local model
    assert (k1.calls, k2.calls) == (1, 0) and client.dead == set()


class _SizedKey:
    """Fake ChatGroq that records the max_tokens of every call; raises `errors` in turn, then answers."""

    def __init__(self, *errors, answer="ok"):
        self.errors, self.answer, self.caps = list(errors), answer, []

    def invoke(self, prompt, **kwargs):
        self.caps.append(kwargs.get("max_tokens"))
        if self.errors:
            raise RuntimeError(self.errors.pop(0))
        return _Reply(self.answer)


def test_reply_cap_keeps_prompt_plus_reply_inside_the_minute_budget(monkeypatch):
    # live failure 2026-10-25: no max_tokens -> Groq reserved a large default -> "Request too large" on every key
    monkeypatch.setattr(llm.config, "GROQ_TPM_BUDGET", 8000)
    monkeypatch.setattr(llm.config, "GROQ_OUTPUT_TPM", 100000)      # token budget alone first
    monkeypatch.setattr(llm.config, "GROQ_REPLY_TOKENS", 0)
    room = lambda prompt: 8000 - llm.estimate_tokens(prompt) - llm.REPLY_SAFETY_TOKENS  # noqa: E731

    assert llm.reply_cap("short prompt") == room("short prompt")      # default: as much as fits
    assert llm.reply_cap("x" * 11149) == room("x" * 11149)            # the rerank prompt that failed live
    assert llm.reply_cap("x" * 60000) == llm.MIN_REPLY_TOKENS          # never below the minimum
    assert llm.reply_cap("short prompt", wanted=700) == 700            # a tool's own cap is kept
    monkeypatch.setattr(llm.config, "GROQ_REPLY_TOKENS", 3000)
    assert llm.reply_cap("short prompt") == 3000                       # the setting lowers it
    assert llm.reply_cap("x" * 15000) == room("x" * 15000)            # ... but the budget still wins


def test_reply_cap_never_exceeds_the_output_budget_per_minute(monkeypatch):
    # live failure 2026-10-25: "Request too large ... output tokens per minute (OTPM): Limit 1000, Requested 6000"
    monkeypatch.setattr(llm.config, "GROQ_TPM_BUDGET", 8000)
    monkeypatch.setattr(llm.config, "GROQ_OUTPUT_TPM", 1000)
    monkeypatch.setattr(llm.config, "GROQ_REPLY_TOKENS", 0)

    assert llm.reply_cap("x" * 5247) == 1000                           # the answer prompt that failed live
    assert llm.reply_cap("short", wanted=700) == 700


def test_every_groq_request_reserves_an_explicit_reply_cap(monkeypatch):
    monkeypatch.setattr(llm.config, "GROQ_TPM_BUDGET", 8000)
    monkeypatch.setattr(llm.config, "GROQ_OUTPUT_TPM", 1000)
    monkeypatch.setattr(llm.config, "GROQ_REPLY_TOKENS", 0)
    key = _SizedKey()
    client = make_client(key)

    prompt = "x" * 11149                     # the size of the rerank prompt that failed live
    assert client.complete(prompt) == "ok"
    assert key.caps == [llm.reply_cap(prompt)] == [1000] and llm.estimate_tokens(prompt) + key.caps[0] <= 8000


def test_too_large_shrinks_the_reply_by_the_overshoot_and_retries_the_same_key(monkeypatch):
    monkeypatch.setattr(llm.config, "GROQ_TPM_BUDGET", 8000)
    monkeypatch.setattr(llm.config, "GROQ_OUTPUT_TPM", 100000)
    monkeypatch.setattr(llm.config, "GROQ_REPLY_TOKENS", 4000)
    too_large = "Error code: 413 - Request too large ... (TPM): Limit 8000, Requested 9000, please reduce your message size"
    k1, k2 = _SizedKey(too_large), _SizedKey(answer="never")
    client = make_client(k1, k2)

    assert client.complete("p") == "ok"
    assert k1.caps == [4000, 4000 - 1000 - llm.REPLY_SAFETY_TOKENS] and k2.caps == []
    assert client.last_provider == "groq#1"


# ---- why the local model answered (review finding 2026-10-21) --------------

def test_describe_key_failures_names_only_what_happened():
    limited, rejected = "key 1: " + RATE_LIMITED, "key 2: Error code: 401 - invalid_api_key"

    assert llm.describe_key_failures([], 0, 0) == "No Groq key is configured"
    assert llm.describe_key_failures([limited], 0, 1) == "No Groq key could answer (rate-limited)"
    assert llm.describe_key_failures([rejected], 1, 1) == "No Groq key could answer (rejected)"
    assert llm.describe_key_failures([limited, rejected], 1, 2) == "No Groq key could answer (rate-limited or rejected)"
    assert llm.describe_key_failures(["key 1: timeout", limited], 2, 4) == \
        "No Groq key could answer (rate-limited, rejected or failing)"
    assert llm.describe_key_failures([], 2, 2) == "No Groq key could answer (rejected)"     # dead since an earlier request


def test_fallback_reason_reports_rejected_keys_not_a_rate_limit(monkeypatch):
    monkeypatch.setattr(llm, "ollama_complete", lambda *a, **k: "local")
    client = make_client(_Key("Error code: 401 - invalid_api_key"), _Key("Error code: 403 - forbidden"), ollama="llama3.2:3b")

    assert llm.invoke_with_retry(client, "p", attempts=1) == "local"
    assert llm.last_provider() == "ollama:llama3.2:3b"
    assert llm.last_fallback_reason() == "No Groq key could answer (rejected)"


def test_fallback_reason_is_none_when_groq_answers_or_the_local_model_was_chosen(monkeypatch):
    monkeypatch.setattr(llm, "ollama_complete", lambda *a, **k: "local")

    llm.invoke_with_retry(make_client(_Key(answer="groq")), "p")
    assert llm.last_fallback_reason() is None

    chosen = llm.LLMClient([], ollama_model="llama3.2:3b", model="ollama:llama3.2:3b")
    assert llm.invoke_with_retry(chosen, "p") == "local" and llm.last_fallback_reason() is None

    configured_without_keys = llm.LLMClient([], ollama_model="llama3.2:3b")
    llm.invoke_with_retry(configured_without_keys, "p")
    assert llm.last_fallback_reason() == "No Groq key is configured"
