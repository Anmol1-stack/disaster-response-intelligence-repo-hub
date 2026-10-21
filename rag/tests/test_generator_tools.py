"""
Unit tests for the LLM-layer helpers added on 2026-10-21: JSON validity,
citation checking, conversation history, explain / refactor parsing and
per-call model selection. Everything runs with fakes (no network, no LLM).
"""

import json

import pytest

import config
import generator
import llm
from generator import (
    GenerationError, answer_json_valid, check_citations, explain_chunk, extract_citations, format_history,
    normalize_history, parse_refactor_reply, suggest_refactor,
)


CHUNK = {
    "id": "42", "repo": "ushahidi", "source": "src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php",
    "namespace": "Ushahidi\\Core\\Usecase\\Concerns", "class": "VerifyEntityLoaded", "method": "verifyEntityLoaded",
    "type": "method", "start_line": 32, "end_line": 53,
    "content": "protected function verifyEntityLoaded(Entity $entity, $lookup)\n{\n    return $entity;\n}",
}

SHOWN = [
    {"source": "src/A.php", "start_line": 1},
    {"source": "src/B.php", "start_line": 10},
    {"source": "src/C.php", "start_line": 20},
]

GOOD_DIFF = (
    "--- a/src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php\n"
    "+++ b/src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php\n"
    "@@ -32,4 +32,4 @@\n"
    "-protected function verifyEntityLoaded(Entity $entity, $lookup)\n"
    "+protected function verifyEntityLoaded(Entity $entity, $lookup): Entity\n"
)


class FakeClient:
    """Stands in for llm.LLMClient: records the prompt, answers with canned text."""

    api_keys = ["k1"]
    ollama_model = ""
    last_provider = "groq#1"

    def __init__(self, text, model=None):
        self.text, self.calls, self.last_model = text, [], model or config.GROQ_MODEL

    def complete(self, prompt, **kwargs):
        self.calls.append((prompt, kwargs))
        return self.text


@pytest.fixture
def fake_llm(monkeypatch):
    """Install a FakeClient as generator.get_llm; returns the holder to set the reply text."""

    holder = {"client": FakeClient("")}

    def get_llm(max_tokens=None, model=None):
        holder["client"].last_model = model or config.GROQ_MODEL
        holder["max_tokens"] = max_tokens
        holder["model"] = model
        return holder["client"]

    monkeypatch.setattr(generator, "get_llm", get_llm)
    return holder


# ---- answer_json_valid -----------------------------------------------------

VALID = json.dumps({"simple": "S", "technical": "T", "diagram_type": "mermaid", "diagram_code": "graph TD"})


@pytest.mark.parametrize("raw", [
    VALID,
    "<think>reasoning 1, 2</think>\n" + VALID,
    "```json\n" + VALID + "\n```",
    "<think>x</think>```\n" + VALID + "```",
])
def test_answer_json_valid_true_cases(raw):
    assert answer_json_valid(raw) is True


@pytest.mark.parametrize("raw", [
    "Sure! Here is the answer: " + VALID,          # prose around the object: parse_answer tolerates it, validity does not
    VALID + "\nHope this helps.",
    '{"simple": "only simple"}',                     # missing contract key
    "[1, 2]",
    "plain text",
    "",
    None,
    '{"simple": "unterminated',
])
def test_answer_json_valid_false_cases(raw):
    assert answer_json_valid(raw) is False


def test_parse_answer_still_recovers_what_answer_json_valid_rejects():
    raw = "Sure! " + VALID
    assert answer_json_valid(raw) is False
    assert generator.parse_answer(raw)["simple"] == "S"


# ---- citations -----------------------------------------------------------

def test_extract_citations_handles_the_forms_models_use():
    answer = {
        "simple": "Parsed in run() (SOURCE 2). See also SOURCES 1 and 3, source 2, 3.",
        "technical": "Defined in A (Source #1).",
    }
    assert extract_citations(answer) == [1, 2, 3]
    assert extract_citations("no citations here") == []
    assert extract_citations({"simple": None, "technical": None}) == []
    # a bare number or the word 'resources' is not a citation
    assert extract_citations("line 12 of the resources 3 file") == []


def test_check_citations_grounded_when_every_citation_is_shown():
    out = check_citations({"simple": "(SOURCE 1) and (SOURCE 3)", "technical": ""}, SHOWN)

    assert out == {
        "cited": [1, 3], "invalid": [], "cited_files": ["src/A.php", "src/C.php"],
        "uncited_sources": [2], "grounded": True,
    }


def test_check_citations_flags_numbers_beyond_the_shown_results():
    out = check_citations({"simple": "see SOURCE 2 and SOURCE 5", "technical": "SOURCE 0"}, SHOWN)

    assert out["cited"] == [0, 2, 5] and out["invalid"] == [0, 5]
    assert out["cited_files"] == ["src/B.php"] and out["grounded"] is False


def test_check_citations_not_grounded_without_any_citation():
    out = check_citations({"simple": "I could not determine this.", "technical": ""}, SHOWN)

    assert out["cited"] == [] and out["grounded"] is False and out["uncited_sources"] == [1, 2, 3]
    assert check_citations({"simple": "SOURCE 1"}, [])["invalid"] == [1]


# ---- conversation history -------------------------------------------------

def test_normalize_history_caps_turns_and_length_and_drops_junk():
    history = [{"role": "user", "content": f"turn {i} " + "y" * 2000} for i in range(10)]
    history += ["not a dict", {"role": "assistant", "content": ""}, {"role": "Assistant", "content": "last"}]

    turns = normalize_history(history)

    assert len(turns) == generator.HISTORY_TURNS == 6
    assert turns[-1] == {"role": "assistant", "content": "last"}
    assert all(len(t["content"]) <= generator.HISTORY_CHARS for t in turns)
    assert turns[0]["content"].startswith("turn 5 ")           # newest turns are kept
    assert normalize_history(None) == [] and normalize_history("oops") == []


def test_format_history_block():
    block = format_history([{"role": "user", "content": "Where is SMS parsed?"}, {"role": "assistant", "content": "In X"}])

    assert block.startswith("\nPREVIOUS CONVERSATION")
    assert "User: Where is SMS parsed?\nAssistant: In X\n" in block
    assert format_history([]) == ""


def test_generate_answer_with_history_uses_v2_and_counts_it_in_the_prompt(fake_llm):
    fake_llm["client"] = FakeClient(VALID)
    history = [{"role": "user", "content": "Where is SMS parsed?"}, {"role": "assistant", "content": "SMSSyncController"}]

    answer = generator.generate_answer("where is it validated?", [CHUNK], history=history)

    assert answer["simple"] == "S"
    prompt = fake_llm["client"].calls[0][0]
    assert "PREVIOUS CONVERSATION" in prompt and "User: Where is SMS parsed?" in prompt
    assert generator.last_prompt_version() == "answer@v2"

    generator.generate_answer("q", [CHUNK])
    assert generator.last_prompt_version() == "answer@v1"


# ---- model selection ------------------------------------------------------

def test_generate_answer_forwards_the_model(fake_llm):
    fake_llm["client"] = FakeClient(VALID)
    model = config.LLM_MODELS[-1]

    generator.generate_answer("q", [CHUNK], model=model)

    assert fake_llm["model"] == model


def test_generate_answer_rejects_unknown_model(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "k1")

    with pytest.raises(GenerationError, match="Unknown model 'nope'. Allowed models: " + config.LLM_MODELS[0]):
        generator.generate_answer("q", [CHUNK], model="nope")


# ---- explain ---------------------------------------------------------------

def test_explain_chunk_prompts_with_the_chunk_and_returns_markdown(fake_llm):
    fake_llm["client"] = FakeClient("<think>plan</think>\n## Purpose\n- Guards loaded entities (`VerifyEntityLoaded.php:34`)")

    out = explain_chunk(CHUNK, question="why throw?")

    assert out == {
        "explanation": "## Purpose\n- Guards loaded entities (`VerifyEntityLoaded.php:34`)",
        "prompt_version": "explain@v1",
    }
    prompt, kwargs = fake_llm["client"].calls[0]
    assert "FILE: src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php (lines 32-53)" in prompt
    assert "UNIT: VerifyEntityLoaded::verifyEntityLoaded (method)" in prompt
    assert "FOCUS QUESTION: why throw?" in prompt and "protected function verifyEntityLoaded" in prompt
    assert "senior PHP engineer" in prompt
    # interactive: never the 85-s local model, short waits, capped reply
    assert kwargs["fallback"] is False and kwargs["attempts"] == 2 and kwargs["max_wait"] == 10
    assert fake_llm["max_tokens"] == generator.TOOL_MAX_TOKENS <= 700


def test_explain_chunk_truncates_big_chunks_and_omits_empty_question(fake_llm):
    fake_llm["client"] = FakeClient("ok")

    explain_chunk(dict(CHUNK, content="z" * 10000), question="  ")

    prompt = fake_llm["client"].calls[0][0]
    assert "z" * generator.TOOL_CODE_CHARS in prompt and "z" * (generator.TOOL_CODE_CHARS + 1) not in prompt
    assert "[CONTENT TRUNCATED FOR SIZE]" in prompt and "FOCUS QUESTION" not in prompt


def test_explain_chunk_empty_reply_is_an_error(fake_llm):
    fake_llm["client"] = FakeClient("<think>only thoughts")

    with pytest.raises(GenerationError, match="empty explanation"):
        explain_chunk(CHUNK)


def test_explain_chunk_wraps_llm_failures(fake_llm):
    class Failing(FakeClient):
        def complete(self, prompt, **kwargs):
            raise llm.LLMRequestError("Groq request failed on all 4 key(s). [key 4: timeout]")

    fake_llm["client"] = Failing("")

    with pytest.raises(GenerationError, match="Groq request failed"):
        explain_chunk(CHUNK)


def test_explain_and_refactor_without_llm_raise_instead_of_returning_none(monkeypatch):
    for name in ("GROQ_API_KEY", "GROQ_API_KEYS", "OLLAMA_MODEL"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(GenerationError, match="No LLM configured"):
        explain_chunk(CHUNK)

    with pytest.raises(GenerationError, match="No LLM configured"):
        suggest_refactor(CHUNK)


def test_explain_with_explicit_local_model_allows_the_fallback(fake_llm, monkeypatch):
    monkeypatch.setattr(config, "LLM_MODELS", config.LLM_MODELS + ["ollama:tiny"])
    fake_llm["client"] = FakeClient("## Purpose\n- x", model="ollama:tiny")

    out = explain_chunk(CHUNK, model="ollama:tiny")

    assert out["explanation"].startswith("## Purpose")
    assert fake_llm["client"].calls[0][1]["fallback"] is True


# ---- refactor ---------------------------------------------------------------

def test_parse_refactor_reply_accepts_the_json_contract():
    raw = "<think>t</think>```json\n" + json.dumps({"diff": GOOD_DIFF, "rationale": "Adds a return type."}) + "\n```"

    out = parse_refactor_reply(raw, CHUNK["source"])

    assert out == {"diff": GOOD_DIFF, "rationale": "Adds a return type."}


def test_parse_refactor_reply_accepts_a_bare_diff_with_fences():
    out = parse_refactor_reply("Here you go:\n```diff\n" + GOOD_DIFF + "```", CHUNK["source"])

    assert out["diff"] == GOOD_DIFF and out["rationale"] == ""


def test_parse_refactor_reply_salvages_a_broken_json_wrapper():
    raw = '{"diff": "' + GOOD_DIFF + '", "rationale": "unescaped newlines broke the JSON"}'

    out = parse_refactor_reply(raw, CHUNK["source"])

    assert out["diff"] == GOOD_DIFF and out["rationale"] == ""


def test_parse_refactor_reply_accepts_git_header_and_hunk_only_diffs():
    git = "diff --git a/x/VerifyEntityLoaded.php b/x/VerifyEntityLoaded.php\n" + GOOD_DIFF
    assert parse_refactor_reply(git, CHUNK["source"])["diff"].startswith("diff --git")

    hunk = "@@ -32,2 +32,2 @@ VerifyEntityLoaded.php\n-a\n+b\n"
    assert parse_refactor_reply(hunk, CHUNK["source"])["diff"] == hunk


@pytest.mark.parametrize("raw, reason", [
    ("I would rename the variable for clarity.", "did not return a unified diff"),
    ('{"rationale": "no diff key"}', "did not return a unified diff"),
    ('{"diff": "protected function x() {}", "rationale": "r"}', "no ---/\\+\\+\\+/@@ header"),
    ("--- a/src/Other.php\n+++ b/src/Other.php\n@@ -1 +1 @@\n-a\n+b\n", "never mentions it"),
    ("", "did not return a unified diff"),
])
def test_parse_refactor_reply_rejects_non_diffs(raw, reason):
    with pytest.raises(GenerationError, match=reason):
        parse_refactor_reply(raw, CHUNK["source"])


def test_suggest_refactor_prompts_with_goal_and_returns_diff(fake_llm):
    fake_llm["client"] = FakeClient(json.dumps({"diff": GOOD_DIFF, "rationale": "Safe: adds a return type only."}))

    out = suggest_refactor(CHUNK, goal="add a return type")

    assert out == {"diff": GOOD_DIFF, "rationale": "Safe: adds a return type only.", "prompt_version": "refactor@v1"}
    prompt, kwargs = fake_llm["client"].calls[0]
    assert "GOAL: add a return type" in prompt and "--- a/src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php" in prompt
    assert "@@ -32,N +32,M @@" in prompt and kwargs["fallback"] is False


def test_suggest_refactor_default_goal_forbids_behaviour_changes(fake_llm):
    fake_llm["client"] = FakeClient(GOOD_DIFF)

    out = suggest_refactor(CHUNK)

    assert out["rationale"] == "" and out["diff"] == GOOD_DIFF
    assert "GOAL: Improve readability or robustness without changing behaviour." in fake_llm["client"].calls[0][0]


def test_suggest_refactor_bad_output_is_a_generation_error(fake_llm):
    fake_llm["client"] = FakeClient("Just rename $arr to $parts.")

    with pytest.raises(GenerationError, match="model did not return a unified diff"):
        suggest_refactor(CHUNK)


def test_chunk_labels():
    assert generator.chunk_language({"source": "a/b.py"}) == "Python"
    assert generator.chunk_language({"source": "x.txt"}) == "software"
    assert generator.chunk_unit({"class": "", "method": "", "type": "file"}) == "(whole file) (file)"
    assert generator.chunk_unit({"class": "A", "method": "", "type": "class", "class_kind": "interface"}) == "A (class)"



def test_local_model_is_capped_for_explain_and_refused_for_refactor(monkeypatch):
    import config
    import generator

    calls = []

    def fake_invoke(llm, prompt, attempts=4, max_wait=65, fallback=True, local_prompt=None, local_max_tokens=None):
        calls.append({"fallback": fallback, "local_max_tokens": local_max_tokens})
        return "**Purpose** loads an entity"

    monkeypatch.setattr(generator, "get_llm", lambda max_tokens=None, model=None: object())
    monkeypatch.setattr(generator, "invoke_with_retry", fake_invoke)
    monkeypatch.setattr(config, "LLM_MODELS", list(config.LLM_MODELS) + ["ollama:tiny"])

    chunk = {"source": "src/A.php", "start_line": 1, "end_line": 3, "class": "A", "method": "run",
             "type": "method", "content": "function run() {}"}

    out = generator.explain_chunk(chunk, model="ollama:tiny")
    assert out["explanation"].startswith("**Purpose**")
    assert calls[-1] == {"fallback": True, "local_max_tokens": config.OLLAMA_MAX_TOKENS}

    generator.explain_chunk(chunk, model=None)
    assert calls[-1] == {"fallback": False, "local_max_tokens": None}

    with pytest.raises(generator.GenerationError, match="pick a Groq model for Suggest refactor"):
        generator.suggest_refactor(chunk, model="ollama:tiny")
