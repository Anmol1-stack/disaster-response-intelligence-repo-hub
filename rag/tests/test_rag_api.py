import pytest

import config
import generator
import llm
import prompts
import rag_api
from rag_api import build_fallback_diagram, mermaid_label, search_code


def hit(source, start, **extra):
    base = {
        "id": f"{source}:{start}", "repo": "ushahidi", "source": source, "filename": source.rsplit("/", 1)[-1],
        "namespace": "N", "class": "A", "class_kind": "class", "method": "run", "type": "method",
        "start_line": start, "end_line": start + 8, "content": "code", "score": 0.91, "similarity": 0.8,
        "distance": 0.2, "exact_identifier_score": 1, "identifier_matches": ["run"], "code_matches": [],
        "structural_matches": ["method"], "implementation_score": 0, "semantic_rank": 1,
    }
    base.update(extra)
    return base


A, B, C, D = (hit("src/A.php", 1), hit("src/B.php", 10, similarity=0.7, semantic_rank=2),
              hit("src/C.php", 20, semantic_rank=3), hit("src/D.php", 30, semantic_rank=4))


class FakeRetriever:
    """
    Implements the retrieval contract (search / get_chunk / find_chunk /
    stats) without a database. search(..., context=) is the 2026-10-21
    contract: the context feeds the question EMBEDDING only, so the fake
    records the question and the context separately.
    """

    def __init__(self, llm_used=False):
        self.calls = []
        self.found = []
        self.llm_used = llm_used

    def search(self, question, use_llm=True, repo=None, model=None, context=None, **kwargs):
        self.calls.append({"question": question, "use_llm": use_llm, "repo": repo, "model": model, "context": context})
        # the reranker moved C from hybrid #3 to final #1
        return {"semantic": [A, B, C, D], "hybrid": [A, B, C, D], "final": [C, A, B, D] if self.llm_used else [A, B, C, D],
                "llm_used": self.llm_used, "timings": {"retrieval_ms": 12, "rerank_ms": 0}}

    def get_chunk(self, chunk_id):
        return {A["id"]: A, B["id"]: B}.get(chunk_id)

    def find_chunk(self, repo, file, start_line):
        self.found.append(repo)
        return next((r for r in (A, B, C, D) if r["source"] == file and r["start_line"] == start_line), None)

    def stats(self):
        return {"chunks": 4, "repos": {"ushahidi": {"chunks": 4}}}


@pytest.fixture
def retriever(monkeypatch):
    fake = FakeRetriever()
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)
    return fake


# ---- search -----------------------------------------------------------------

def test_search_code_skips_llm_and_limits_results(retriever):
    out = search_code("where is sms parsed", k=2)

    assert retriever.calls == [
        {"question": "where is sms parsed", "use_llm": False, "repo": config.DEFAULT_REPO, "model": None, "context": None},
    ]
    assert len(out["results"]) == 2
    assert out["results"][0]["file"] == "src/A.php"
    assert out["results"][0]["id"] == "src/A.php:1" and out["results"][0]["repo"] == "ushahidi"
    assert out["timings"]["retrieval_ms"] == 12

    # k is clamped to the allowed range
    assert len(search_code("x", k=0)["results"]) == 1


def test_search_code_forwards_repo(retriever):
    search_code("x", repo="self")

    assert retriever.calls[-1]["repo"] == "self"


def test_search_works_with_a_retriever_that_predates_repo_support(monkeypatch):
    class Old:
        def search(self, question, use_llm=True):
            return {"semantic": [A], "hybrid": [A], "final": [A], "llm_used": False, "timings": {}}

    monkeypatch.setattr(rag_api, "get_retriever", lambda: Old())

    assert search_code("x")["results"][0]["file"] == "src/A.php"


def test_to_source_defaults_id_and_repo_for_legacy_rows():
    out = rag_api.to_source({"source": "a.php", "start_line": 1, "end_line": 2, "class": "", "method": "",
                             "type": "file", "score": 0.5, "content": "c"})

    assert out["id"] is None and out["repo"] == getattr(config, "DEFAULT_REPO", "ushahidi")


# ---- diagrams ----------------------------------------------------------------

RESULTS = [
    {"class": "TwilioController", "method": "handleRequest", "type": "method",
     "source": "src/Ushahidi/DataSource/Twilio/TwilioController.php", "start_line": 17},
    {"class": "", "method": "", "type": "file", "source": "routes/api.php", "start_line": 1},
]


def test_fallback_diagram_lists_retrieved_units_and_files():
    code = build_fallback_diagram(RESULTS)

    assert code.startswith("graph TD")
    assert '["TwilioController::handleRequest"]' in code
    assert '["TwilioController.php:17"]' in code
    # A whole-file chunk has no class/method, so its type is used
    assert '["file"]' in code
    assert '["api.php:1"]' in code


def test_mermaid_label_removes_characters_that_break_quoted_labels():
    assert mermaid_label('say "hi" <b>') == "say 'hi' b"
    assert len(mermaid_label("x" * 200)) == 60
    assert mermaid_label(None) == ""


# ---- follow-up questions (retrieval context) -------------------------------------
# Review finding 2026-10-21: a follow-up used to be rewritten into
# "question + previous turn" and passed AS the question, so the previous
# turn's file name became a hard filename filter. Now the question stays
# the question and the previous turn goes to the embedding only (context=).

@pytest.mark.parametrize("question, expected", [
    ("where is it validated?", True),                     # referring pronoun, no identifier
    ("who calls that method?", True),                     # referring determiner
    ("Does that return null?", True),
    ("Explain that again", True),
    ("what happens there?", True),
    ("and where are its tests?", True),
    ("Where are they stored?", True),
    ("Is there a test for it?", True),                    # existential "there" ignored, "it" still refers back
    ("Is there a test that covers that?", True),          # the clause "that" ignored, the final "that" refers back
    ("Who uses that class?", True),                       # "class" is a noun, not a clause verb
    ("Who parses that SMS?", True),
    ("Who reads that feed?", True),
    ("Where is an incoming SMS report parsed?", False),   # the confirmed failing input: no referring word
    ("Where is SMS parsed?", False),                      # short and standalone (the old 4-word rule said follow-up)
    ("and the tests?", True),                             # elliptical: continues the previous turn
    ("show me more", True),
    ("What about the controller?", True),
    ("How about in the frontend?", True),
    ("Where is SMS parsed?", False),                      # short but complete: stands alone
    ("Is there a rate limit on SMS sending?", False),     # existential "there"
    ("Show me the code that validates user permissions.", False),               # relative "that" (benchmark question)
    ("How does the system verify that an entity was actually loaded?", False),  # complement "that" (benchmark question)
    ("How does this project rerank results?", False),     # "this project" = the indexed code base
    ("Where does SMSSyncController validate it?", False),  # pronoun but anchored by an identifier
    ("how does this relate to verifyEntityLoaded", False),
    ("where is `incoming` called from there?", False),    # a backticked name is the user's own code reference
    ("Where is the incoming SMS webhook payload parsed and stored", False),
])
def test_needs_conversation_context(question, expected):
    assert rag_api.needs_conversation_context(question) is expected


def test_no_standalone_benchmark_question_is_treated_as_a_follow_up():
    import json
    from pathlib import Path

    questions = json.loads((Path(rag_api.__file__).parent / "eval" / "questions.json").read_text(encoding="utf-8"))

    assert [q["question"] for q in questions["questions"] if rag_api.needs_conversation_context(q["question"])] == []


def test_retrieval_context_is_the_previous_user_turn_only_for_followups():
    history = [{"role": "user", "content": "Where is the SMS webhook parsed? " + "y" * 500},
               {"role": "assistant", "content": "SMSSyncController"}]

    context = rag_api.retrieval_context("where is it validated?", history)

    assert context.startswith("Where is the SMS webhook parsed?") and len(context) == rag_api.FOLLOWUP_CONTEXT_CHARS

    assert rag_api.retrieval_context("Where is the incoming SMS webhook payload parsed and stored", history) is None
    assert rag_api.retrieval_context("where is it?", None) is None
    assert rag_api.retrieval_context("where is it?", [{"role": "user", "content": "where is it?"}]) is None


def test_standalone_question_after_a_file_question_keeps_its_own_retrieval(retriever, fake_generation):
    # Confirmed live 2026-10-21: all 10 results came from UpdateUsecase.php
    history = [{"role": "user", "content": "What does UpdateUsecase.php do?"},
               {"role": "assistant", "content": "It updates an entity."}]

    out = rag_api.get_rag_answer("Where is an incoming SMS report parsed?", history=history)

    assert retriever.calls[0]["question"] == "Where is an incoming SMS report parsed?"
    assert retriever.calls[0]["context"] is None
    assert "UpdateUsecase" not in str(retriever.calls[0])
    assert out["retrieval_query"] == "Where is an incoming SMS report parsed?" and out["retrieval_context"] is None
    # the generator still gets the conversation, to resolve references in its answer
    assert fake_generation["history"] == history


def test_pronoun_follow_up_sends_the_previous_turn_as_embedding_context_only(retriever, fake_generation):
    history = [{"role": "user", "content": "What does UpdateUsecase.php do?"},
               {"role": "assistant", "content": "It updates an entity."}]

    out = rag_api.get_rag_answer("where is it validated?", history=history)

    # the question is never rewritten: identifiers, file names and the reranker see only the user's words
    assert retriever.calls[0]["question"] == "where is it validated?"
    assert retriever.calls[0]["context"] == "What does UpdateUsecase.php do?"
    assert out["retrieval_query"] == "where is it validated?"
    assert out["retrieval_context"] == "What does UpdateUsecase.php do?"
    assert fake_generation["question"] == "where is it validated?"


def test_follow_up_through_the_real_retriever_embeds_the_context_but_never_filters_by_it(fake_retriever, monkeypatch):
    """
    The whole chain on the real Retriever.search (conftest: fake collection, fixed
    embedding, no model, no LLM). The previous turn names PostRepository.php; with the
    old rewrite that name reached detect_filename() and pinned every result to it.
    """
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake_retriever)
    monkeypatch.setattr(rag_api, "generate_answer", lambda *a, **k: None)
    monkeypatch.setattr(llm, "get_llm", lambda *a, **k: None)          # no reranker either
    history = [{"role": "user", "content": "What does PostRepository.php do?"}]

    standalone = rag_api.get_rag_answer("Where are posts stored?", history=history, repo="all")

    assert fake_retriever.embeddings[-1][0] == "Where are posts stored?"
    assert {s["file"] for s in standalone["sources"]} - {"src/PostRepository.php"}

    follow_up = rag_api.get_rag_answer("where is it called?", history=history, repo="all")

    assert fake_retriever.embeddings[-1][0] == "where is it called? What does PostRepository.php do?"
    assert {s["file"] for s in follow_up["sources"]} - {"src/PostRepository.php"}
    assert follow_up["retrieval_context"] == "What does PostRepository.php do?"


def test_follow_up_context_is_not_claimed_when_the_retriever_cannot_take_it(monkeypatch, fake_generation):
    class Old:
        def __init__(self):
            self.calls = []

        def search(self, question, use_llm=True, repo=None, model=None):
            self.calls.append(question)
            return {"semantic": [A], "hybrid": [A], "final": [A], "llm_used": False, "timings": {}}

    old = Old()
    monkeypatch.setattr(rag_api, "get_retriever", lambda: old)

    out = rag_api.get_rag_answer("where is it validated?", history=[{"role": "user", "content": "Where is SMS parsed?"}])

    assert old.calls == ["where is it validated?"]
    assert out["retrieval_context"] is None


# ---- get_rag_answer ----------------------------------------------------------

ANSWER = {"simple": "Parsed in A::run (SOURCE 1) and (SOURCE 4).", "technical": "", "diagram_type": None, "diagram_code": None}


GROQ_ONLY_MODELS = ["qwen/qwen3.8-27b", "openai/gpt-oss-20b"]


@pytest.fixture
def fake_generation(monkeypatch):
    """
    generate_answer stand-in that answers like a Groq key would. Tests set
    seen["provider"] / seen["answer"] / seen["fallback_reason"] first to
    play the local model or an answer with its own diagram.
    """
    seen = {}

    def generate_answer(question, results, history=None, model=None):
        seen.update(question=question, results=results, history=history, model=model)
        local = str(seen.get("provider", "")).startswith("ollama")
        generator._LAST_PROMPT.version = "local_answer@v2" if local else "answer@v3"
        llm._LAST_PROVIDER.name = seen.get("provider", "groq#1")
        llm._LAST_PROVIDER.model = model or config.GROQ_MODEL
        llm._LAST_PROVIDER.fallback_reason = seen.get("fallback_reason")
        return dict(seen.get("answer", ANSWER))

    monkeypatch.setattr(rag_api, "generate_answer", generate_answer)
    # The model list differs per machine (.env adds "ollama:<OLLAMA_MODEL>"); pin it
    monkeypatch.setattr(config, "LLM_MODELS", GROQ_ONLY_MODELS + ["ollama:llama3.2:3b"])
    return seen


def test_get_rag_answer_reports_model_prompt_citations_and_why(monkeypatch, fake_generation):
    fake = FakeRetriever(llm_used=True)
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)
    history = [{"role": "user", "content": "Where is the SMS webhook parsed?"}, {"role": "assistant", "content": "A"}]
    model = GROQ_ONLY_MODELS[1]

    out = rag_api.get_rag_answer("where is it validated?", history=history, repo="ushahidi", model=model)

    # retrieval got the question unchanged plus the previous turn as embedding context;
    # the generator the original question + history + model
    assert out["retrieval_query"] == "where is it validated?"
    assert out["retrieval_context"] == "Where is the SMS webhook parsed?"
    assert fake.calls[0] == {"question": "where is it validated?", "use_llm": True, "repo": "ushahidi", "model": model,
                             "context": "Where is the SMS webhook parsed?"}
    assert fake_generation["question"] == "where is it validated?" and fake_generation["history"] == history
    assert fake_generation["model"] == model and len(fake_generation["results"]) == rag_api.ANSWER_CONTEXT_K

    assert out["llm_used"] is True and out["llm_model"] == model and out["prompt_version"] == "answer@v3"
    assert out["warning"] is None
    assert out["answer"]["citations"] == {
        "cited": [1, 4], "invalid": [4], "cited_files": ["src/C.php"], "uncited_sources": [2, 3], "grounded": False,
    }
    assert out["answer"]["diagram_code"].startswith("graph TD")      # fallback diagram filled in

    # "why" breakdown: C was hybrid #3 and reranked to final #1
    why = out["sources"][0]["why"]
    assert out["sources"][0]["file"] == "src/C.php" and out["sources"][0]["id"] == "src/C.php:20"
    assert why == {
        "similarity": 0.8, "distance": 0.2, "exact_identifier_score": 1, "identifier_matches": ["run"],
        "code_matches": [], "structural_matches": ["method"], "implementation_score": 0,
        "verbatim_identifiers": [], "defined_identifiers": [], "intent_bonus": 0.0,
        "semantic_rank": 3, "hybrid_rank": 3, "final_rank": 1, "reranked_by_llm": True,
    }
    assert [s["why"]["final_rank"] for s in out["sources"]] == [1, 2, 3, 4]
    assert out["timings"]["retrieval_ms"] == 12 and "total_ms" in out["timings"]

    # sources are the top EVIDENCE_K; only the first ANSWER_CONTEXT_K were in the prompt
    assert [s["in_prompt"] for s in out["sources"]] == [True, True, True, False]
    assert [s["file"] for s in out["sources"] if s["in_prompt"]] == [r["source"] for r in fake_generation["results"]]


def test_get_rag_answer_without_history_or_model(retriever, fake_generation):
    out = rag_api.get_rag_answer("Where is the SMS webhook parsed?")

    assert out["retrieval_query"] == "Where is the SMS webhook parsed?" and out["retrieval_context"] is None
    assert retriever.calls[0] == {"question": out["retrieval_query"], "use_llm": True, "repo": config.DEFAULT_REPO,
                                  "model": None, "context": None}
    assert out["prompt_version"] == "answer@v3" and out["llm_model"] == config.GROQ_MODEL
    assert out["sources"][0]["why"]["reranked_by_llm"] is False and out["warning"] is None


def test_get_rag_answer_keeps_the_diagram_the_llm_wrote(retriever, fake_generation):
    own = "graph TD\n    A[\"SMSSyncController::incoming\"] --> B[\"Message\"]"
    fake_generation["answer"] = {**ANSWER, "diagram_type": "mermaid", "diagram_code": own}

    answer = rag_api.get_rag_answer("Where is the SMS webhook parsed?")["answer"]

    assert answer["diagram_code"] == own and answer["diagram_type"] == "mermaid"
    # the backup built from the retrieved code is still sent for a diagram that fails to render
    assert answer["fallback_diagram_code"].startswith("graph TD") and answer["fallback_diagram_code"] != own


def test_explicitly_chosen_local_model_gets_a_neutral_note(retriever, fake_generation):
    fake_generation["provider"] = "ollama:llama3.2:3b"

    out = rag_api.get_rag_answer("Where is SMS parsed?", model="ollama:llama3.2:3b")

    assert out["warning"].startswith("Answered by the local llama3.2:3b model as requested")
    assert "rate-limited" not in out["warning"] and "Groq" in out["warning"]
    assert out["llm_provider"] == "ollama:llama3.2:3b" and out["prompt_version"] == "local_answer@v2"
    # the compact local prompt holds only LOCAL_CONTEXT_CHUNKS chunks
    assert [s["in_prompt"] for s in out["sources"]] == [True] * generator.LOCAL_CONTEXT_CHUNKS + [False, False]


def test_local_answer_citing_a_chunk_outside_its_compact_prompt_is_invalid(retriever, fake_generation):
    """
    The citation check must see the same chunks the model read: the local
    prompt holds LOCAL_CONTEXT_CHUNKS (2), so "(SOURCE 3)" cites code the
    model never saw and is invalid, like the UI's toast says (review 2026-10-23).
    """
    fake_generation["provider"] = "ollama:llama3.2:3b"
    fake_generation["answer"] = {**ANSWER, "simple": "Parsed in A::run (SOURCE 1); validated in (SOURCE 3)."}

    out = rag_api.get_rag_answer("Where is SMS parsed?", model="ollama:llama3.2:3b")

    assert [s["in_prompt"] for s in out["sources"]] == [True, True, False, False]
    assert out["answer"]["citations"] == {
        "cited": [1, 3], "invalid": [3], "cited_files": ["src/A.php"], "uncited_sources": [2], "grounded": False,
    }


@pytest.mark.parametrize("reason", [
    "No Groq key could answer (rejected)",
    "No Groq key could answer (rate-limited or rejected)",
    "No Groq key is configured",
])
def test_local_fallback_note_is_worded_from_the_actual_key_errors(retriever, fake_generation, reason):
    fake_generation["provider"] = "ollama:llama3.2:3b"
    fake_generation["fallback_reason"] = reason

    warning = rag_api.get_rag_answer("Where is SMS parsed?")["warning"]

    assert warning.startswith(reason + ", so the local llama3.2:3b model wrote this short answer")
    assert "Every Groq key is rate-limited" not in warning


def test_get_rag_answer_no_llm_keeps_sources_and_sets_nulls(retriever, monkeypatch):
    monkeypatch.setattr(rag_api, "generate_answer", lambda *a, **k: None)

    out = rag_api.get_rag_answer("q")

    assert out["answer"] is None and out["llm_used"] is False
    assert out["llm_model"] is None and out["prompt_version"] is None
    assert "No LLM configured" in out["warning"] and len(out["sources"]) == 4
    assert not any(s["in_prompt"] for s in out["sources"])


def test_get_rag_answer_generation_error_becomes_warning(retriever, monkeypatch):
    def broken(*a, **k):
        raise generator.GenerationError("Groq request failed on all 4 key(s).")

    monkeypatch.setattr(rag_api, "generate_answer", broken)

    out = rag_api.get_rag_answer("q")

    assert out["answer"] is None and out["warning"] == "Groq request failed on all 4 key(s)."


def test_get_rag_answer_never_goes_dark_with_the_real_generator(retriever, monkeypatch):
    """The real generate_answer, a client whose every call fails: search results plus the reason, no exception."""

    class Failing:
        api_keys, ollama_model = ["k1"], ""

        def complete(self, prompt, **kwargs):
            raise llm.LLMRequestError("Groq rate limit reached on all 4 key(s) (HTTP 429). Wait a minute and try again.")

    monkeypatch.setattr(generator, "get_llm", lambda *a, **k: Failing())

    out = rag_api.get_rag_answer("Where is SMS parsed?")

    assert out["answer"] is None and out["llm_used"] is False and out["llm_provider"] is None
    assert out["warning"].startswith("Groq rate limit reached on all 4 key(s)")
    assert [s["file"] for s in out["sources"]] == ["src/A.php", "src/B.php", "src/C.php", "src/D.php"]
    assert not any(s["in_prompt"] for s in out["sources"])


def test_get_rag_answer_rejects_unknown_model_before_retrieval(retriever):
    with pytest.raises(llm.UnknownModelError, match="Allowed models"):
        rag_api.get_rag_answer("q", model="not-a-model")

    assert retriever.calls == []


def test_score_breakdown_tolerates_legacy_rows():
    ranks = {"semantic": {}, "hybrid": {("f", 1): 1}, "final": {("f", 1): 1}}
    why = rag_api.score_breakdown({"source": "f", "start_line": 1}, ranks, llm_used=True)

    assert why["similarity"] == 0 and why["identifier_matches"] == [] and why["semantic_rank"] is None
    assert why["reranked_by_llm"] is True


def test_only_the_hybrid_top_rerank_top_k_count_as_reranked(monkeypatch):
    # The reranker sees hybrid ranks 1..RERANK_TOP_K (25, measured 2026-10-07); rank 26 kept its place
    monkeypatch.setattr(config, "RERANK_TOP_K", 25)
    ranks = {"semantic": {}, "hybrid": {("last", 1): 25, ("next", 1): 26}, "final": {}}

    def reranked(source, llm_used=True):
        return rag_api.score_breakdown({"source": source, "start_line": 1}, ranks, llm_used=llm_used)["reranked_by_llm"]

    assert reranked("last") is True
    assert reranked("next") is False
    assert reranked("last", llm_used=False) is False
    assert reranked("not ranked") is False


# ---- stats ---------------------------------------------------------------------

def test_get_stats_lists_models_and_prompt_versions(retriever, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "k1,k2")

    stats = rag_api.get_stats()

    assert stats["chunks"] == 4 and stats["llm_keys"] == 2 and stats["llm_configured"] is True
    assert stats["models"] == config.LLM_MODELS and stats["default_model"] == config.GROQ_MODEL
    assert stats["prompt_versions"]["answer"] == {
        "default": "v5", "versions": ["v1", "v2", "v3", "v4", "v5"], "purpose": prompts.PROMPTS["answer"]["v5"]["purpose"],
    }
    assert stats["prompt_versions"]["rerank"]["default"] == "v1"
    assert stats["prompt_versions"]["refactor"]["default"] == "v1"


# ---- explain / refactor ------------------------------------------------------

def test_explain_source_by_chunk_id(retriever, monkeypatch):
    seen = {}

    def explain_chunk(chunk, question=None, model=None):
        seen.update(chunk=chunk, question=question, model=model)
        llm._LAST_PROVIDER.model = "openai/gpt-oss-20b"
        return {"explanation": "## Purpose\n- x", "prompt_version": "explain@v1"}

    monkeypatch.setattr(rag_api, "explain_chunk", explain_chunk)

    out = rag_api.explain_source(chunk_id="src/B.php:10", question="why?", model=config.LLM_MODELS[0])

    assert seen["chunk"] is B and seen["question"] == "why?" and seen["model"] == config.LLM_MODELS[0]
    assert out["chunk"]["file"] == "src/B.php" and out["chunk"]["id"] == "src/B.php:10"
    assert out["explanation"] == "## Purpose\n- x" and out["prompt_version"] == "explain@v1"
    assert out["llm_model"] == "openai/gpt-oss-20b" and "generation_ms" in out["timings"]


def test_refactor_source_by_file_and_line(retriever, monkeypatch):
    diff = "--- a/src/C.php\n+++ b/src/C.php\n@@ -20 +20 @@\n-a\n+b\n"
    monkeypatch.setattr(rag_api, "suggest_refactor",
                        lambda chunk, goal=None, model=None: {"diff": diff, "rationale": f"{chunk['source']} {goal}",
                                                              "prompt_version": "refactor@v1"})

    out = rag_api.refactor_source(file="src/C.php", start_line=20, end_line=28, goal="tidy")

    assert out["chunk"]["file"] == "src/C.php" and out["diff"] == diff
    assert out["rationale"] == "src/C.php tidy" and out["prompt_version"] == "refactor@v1"


def test_resolve_chunk_errors(retriever):
    with pytest.raises(rag_api.ChunkNotFoundError, match="No indexed chunk with id"):
        rag_api.explain_source(chunk_id="missing")

    with pytest.raises(ValueError, match="chunk_id, or a file and start_line"):
        rag_api.explain_source()

    with pytest.raises(rag_api.ChunkNotFoundError, match="No indexed chunk or repository file"):
        rag_api.explain_source(file="src/Nope.php", start_line=1)


def test_resolve_chunk_falls_back_to_the_repository_checkout(retriever, monkeypatch, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "New.php").write_text("<?php\nline2\nline3\nline4\n", encoding="utf-8")
    monkeypatch.setattr(config, "REPO_PATH", tmp_path)
    monkeypatch.setattr(config, "REPOS", {"ushahidi": {**config.REPOS["ushahidi"], "path": tmp_path}})

    chunk = rag_api.resolve_chunk(file="src/New.php", start_line=2, end_line=3)

    assert chunk["content"] == "line2\nline3" and chunk["type"] == "selection"
    assert chunk["start_line"] == 2 and chunk["end_line"] == 3 and chunk["id"] is None

    # paths outside the checkout are refused
    assert rag_api.read_repo_span("../etc/passwd", 1, 2) is None


@pytest.mark.parametrize("scope", ["all", "ALL", " All "])
def test_explain_with_repo_all_looks_in_every_repository(retriever, monkeypatch, scope):
    # Review finding 2026-10-21: "all" reached find_chunk as a repository name and every request answered 404
    monkeypatch.setattr(rag_api, "explain_chunk", lambda chunk, question=None, model=None: {
        "explanation": chunk["source"], "prompt_version": "explain@v1"})

    out = rag_api.explain_source(file="src/C.php", start_line=20, repo=scope)

    assert retriever.found == [None]               # None = every repository for find_chunk
    assert out["chunk"]["file"] == "src/C.php" and out["explanation"] == "src/C.php"


def test_repo_all_reads_an_unindexed_span_from_the_default_checkout(retriever, monkeypatch, tmp_path):
    (tmp_path / "src").mkdir()
    (tmp_path / "src" / "New.php").write_text("<?php\nline2\nline3\n", encoding="utf-8")
    monkeypatch.setattr(config, "REPOS", {**config.REPOS, config.DEFAULT_REPO: {**config.REPOS[config.DEFAULT_REPO], "path": tmp_path}})
    seen = []
    monkeypatch.setattr(rag_api, "suggest_refactor", lambda chunk, goal=None, model=None: seen.append(chunk) or {
        "diff": "--- a/src/New.php\n+++ b/src/New.php\n@@ -2 +2 @@\n-line2\n+line two\n", "rationale": "r",
        "prompt_version": "refactor@v1"})

    out = rag_api.refactor_source(file="src/New.php", start_line=2, end_line=3, repo="all")

    assert retriever.found == [None]
    assert seen[0]["content"] == "line2\nline3" and seen[0]["repo"] == config.DEFAULT_REPO
    assert out["chunk"]["repo"] == config.DEFAULT_REPO and out["diff"].startswith("--- a/src/New.php")


def test_named_repo_is_still_passed_through(retriever):
    rag_api.resolve_chunk(file="src/C.php", start_line=20, repo="self")
    rag_api.resolve_chunk(file="src/C.php", start_line=20)

    assert retriever.found == ["self", None]


def test_refactor_with_the_local_model_is_a_model_choice_error(retriever, monkeypatch):
    # 422 in app.py (UnknownModelError is a ValueError), not a 502 GenerationError
    monkeypatch.setattr(config, "LLM_MODELS", GROQ_ONLY_MODELS + ["ollama:llama3.2:3b"])

    with pytest.raises(llm.UnknownModelError, match="pick a Groq model for Suggest refactor") as info:
        rag_api.refactor_source(chunk_id="src/A.php:1", model="ollama:llama3.2:3b")

    assert isinstance(info.value, llm.ModelNotAllowedError) and isinstance(info.value, ValueError)
    assert not isinstance(info.value, generator.GenerationError)


def test_explain_source_without_llm_raises_generation_error(retriever, monkeypatch):
    for name in ("GROQ_API_KEY", "GROQ_API_KEYS", "OLLAMA_MODEL"):
        monkeypatch.delenv(name, raising=False)

    with pytest.raises(generator.GenerationError, match="No LLM configured"):
        rag_api.explain_source(chunk_id="src/A.php:1")

    with pytest.raises(llm.UnknownModelError):
        rag_api.refactor_source(chunk_id="src/A.php:1", model="bogus")



# ------------------------------------------------------------
# Repository filter defaults (measured: all-repo search hurts Ushahidi accuracy)
# ------------------------------------------------------------

def test_effective_repo_rules():
    assert rag_api.effective_repo(None) == config.DEFAULT_REPO
    assert rag_api.effective_repo("") == config.DEFAULT_REPO
    assert rag_api.effective_repo(" ALL ") is None
    assert rag_api.effective_repo("self") == "self"


def test_omitted_repo_defaults_to_the_default_repo(monkeypatch):
    fake = FakeRetriever()
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)
    monkeypatch.delenv("GROQ_API_KEYS", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("OLLAMA_MODEL", raising=False)

    response = rag_api.get_rag_answer("Where is EntityExists defined?")

    assert fake.calls[0]["repo"] == config.DEFAULT_REPO
    assert response["repo"] == config.DEFAULT_REPO


def test_all_searches_every_repository(monkeypatch):
    fake = FakeRetriever()
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)

    response = search_code("rerank", repo="all")

    assert fake.calls[0]["repo"] is None      # None = no filter for the retriever
    assert response["repo"] == "all"

    response = search_code("rerank", repo="self")

    assert fake.calls[1]["repo"] == "self"
    assert response["repo"] == "self"



def test_repo_span_reads_only_indexed_files_of_the_right_checkout(monkeypatch, tmp_path):
    ushahidi, project = tmp_path / "ushahidi", tmp_path / "project"
    for path, text in {
        ushahidi / "src" / "A.php": "<?php\nfunction a() {}\n",
        ushahidi / ".git" / "config": "[remote]\n",
        ushahidi / "vendor" / "lib.php": "<?php\n",
        project / "rag" / "app.py": "import os\nprint(1)\n",
        project / "README.md": "# Readme\n",
        project / ".env": "GROQ_API_KEY=secret\n",
        project / "rag" / "chroma_db" / "x.py": "x = 1\n",
    }.items():
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    monkeypatch.setattr(config, "REPOS", {
        "ushahidi": {**config.REPOS["ushahidi"], "path": ushahidi},
        "self": {**config.REPOS["self"], "path": project},
    })

    assert rag_api.read_repo_span("src/A.php", 2, 2)["content"] == "function a() {}"
    assert rag_api.read_repo_span(".git/config", 1, 1) is None             # hidden
    assert rag_api.read_repo_span("vendor/lib.php", 1, 1) is None          # not an indexed directory
    assert rag_api.read_repo_span("rag/app.py", 1, 2) is None              # wrong checkout for the default repo

    own = rag_api.read_repo_span("rag/app.py", 2, 2, repo="self")
    assert own["content"] == "print(1)" and own["repo"] == "self" and own["source"] == "rag/app.py"
    assert rag_api.read_repo_span("README.md", 1, 1, repo="self")["content"] == "# Readme"   # "." = root files
    assert rag_api.read_repo_span(".env", 1, 1, repo="self") is None       # secrets never leave the disk
    assert rag_api.read_repo_span("rag/chroma_db/x.py", 1, 1, repo="self") is None
    assert rag_api.read_repo_span("../ushahidi/src/A.php", 1, 1, repo="self") is None
    assert rag_api.read_repo_span("src/A.php", 1, 1, repo="unknown") is None



def test_to_source_keeps_the_namespace_for_rerank_prompts():
    # Tools that rebuild rerank prompts from /api/search results need it
    with_ns = rag_api.to_source({**A, "namespace": "Ushahidi\\Core\\Usecase"})
    assert with_ns["namespace"] == "Ushahidi\\Core\\Usecase"

    legacy = rag_api.to_source({"source": "a.php", "start_line": 1, "end_line": 2, "class": "", "method": "",
                                "type": "file", "score": 0.5, "content": "c"})
    assert legacy["namespace"] == ""
