"""Question-type routing (intent.py) and evidence confidence (rag_api.assess_evidence)."""

import pytest

import config
import generator
import intent
import rag_api


# ---- detection ----------------------------------------------------------------

@pytest.mark.parametrize("question, expected", [
    ("Where is the permission to create a post checked?", "permission"),
    ("How does the API prevent unauthorized access to usecases?", "permission"),   # security beats "API"
    ("Where are the V5 API routes for posts defined?", "api"),
    ("Which endpoint returns the list of surveys?", "api"),
    ("What happens after an entity is loaded in UpdateUsecase?", "flow"),
    ("Walk me through the steps of saving a post", "flow"),
    ("Where is an incoming SMS report parsed?", "locate"),
    ("Show me the code for the UpdateUsecase class.", "locate"),
    ("verifyEntityLoaded implementation", "locate"),
    ("Explain what the ReadUsecase does.", "explain"),
    ("", "explain"),
])
def test_detect_intent(question, expected):
    found = intent.detect_intent(question)
    assert found["intent"] == expected
    assert found["label"] == intent.INTENTS[expected]["label"]
    assert (found["matched"] == "") == (expected == "explain")


def test_post_the_domain_noun_is_not_an_http_verb():
    # "post" is Ushahidi's report entity: only "POST /..." means the HTTP method
    assert intent.detect_intent("How is a post saved?")["intent"] != "api"
    assert intent.detect_intent("What does POST /api/v5/posts do?")["intent"] == "api"


def test_chunk_patterns_follow_naming_conventions():
    policy = {"source": "app/Policies/PostPolicy.php", "class": "PostPolicy", "filename": "PostPolicy.php"}
    aggregate = {"source": "src/Core/Aggregate.php", "class": "Aggregate", "filename": "Aggregate.php"}
    routes = {"source": "routes/api.php", "class": "", "filename": "api.php"}
    controller = {"source": "src/App/Http/Controllers/PostController.php", "class": "PostController"}

    assert intent.chunk_matches("permission", policy) and not intent.chunk_matches("permission", aggregate)
    assert intent.chunk_matches("api", routes) and intent.chunk_matches("api", controller)
    assert not intent.chunk_matches("api", policy)
    # types without a home in the code base never add a bonus
    assert intent.intent_bonus("flow", policy) == intent.intent_bonus("locate", routes) == 0.0
    assert intent.intent_bonus("permission", policy) == intent.INTENT_BONUS
    assert intent.intent_bonus("nonsense", policy) == 0.0


def test_answer_fields_default_to_explain():
    assert intent.answer_fields(None) == intent.answer_fields("explain")
    assert intent.answer_fields("flow")["intent_label"] == "Trace a flow"


def _chunk(source, score=0.9):
    """A complete retrieved chunk, as Retriever.search returns them."""
    return {"id": source, "repo": "ushahidi", "source": source, "filename": source.rsplit("/", 1)[-1], "namespace": "",
            "class": "A", "class_kind": "class", "method": "run", "type": "method", "language": "php",
            "start_line": 1, "end_line": 5, "content": "code", "score": score, "similarity": 0.7, "distance": 0.3,
            "exact_identifier_score": 0, "identifier_matches": [], "code_matches": [], "structural_matches": [],
            "implementation_score": 0, "semantic_rank": 1}


def test_answer_prompt_v4_carries_the_question_type():
    chunk = _chunk("src/A.php")
    text, tag = generator.answer_prompt("Where is x?", [chunk], intent="locate")
    assert tag == "answer@v5"
    assert "QUESTION TYPE: Find code" in text and intent.INTENTS["locate"]["instruction"] in text
    text, _ = generator.answer_prompt("Where is x?", [chunk])
    assert "QUESTION TYPE: Explain" in text


# ---- retrieval: bonus + skipped reranker ------------------------------------------

def _candidate(source, score, cls=""):
    return {"id": source, "source": source, "class": cls, "filename": source.rsplit("/", 1)[-1], "score": score,
            "distance": 0.3, "similarity": 0.7, "type": "class"}


def test_intent_bonus_reorders_close_candidates(fake_retriever, monkeypatch):
    plain = _candidate("src/PostService.php", 0.80)
    policy = _candidate("app/Policies/PostPolicy.php", 0.78, "PostPolicy")
    monkeypatch.setattr(fake_retriever, "semantic_search", lambda *a, **k: [plain, policy])
    monkeypatch.setattr(fake_retriever, "identifier_candidates", lambda *a, **k: [])

    out = fake_retriever.search("who may edit a post", use_llm=False, intent="permission")

    assert [r["source"] for r in out["hybrid"]] == ["app/Policies/PostPolicy.php", "src/PostService.php"]
    assert policy["intent_bonus"] == intent.INTENT_BONUS and "intent_bonus" not in plain
    assert out["intent"] == "permission"


def test_weak_evidence_skips_the_llm_reranker(fake_retriever, monkeypatch):
    import llm

    weak = _candidate("src/Unrelated.php", 0.40)
    monkeypatch.setattr(fake_retriever, "semantic_search", lambda *a, **k: [weak])
    monkeypatch.setattr(fake_retriever, "identifier_candidates", lambda *a, **k: [])
    monkeypatch.setattr(llm, "rerank", lambda *a, **k: pytest.fail("no LLM call for evidence that will not be answered"))

    out = fake_retriever.search("how do I bake a cake", use_llm=True, skip_rerank_below=0.60)

    assert out["llm_used"] is False and out["timings"]["rerank_ms"] == 0


# ---- evidence levels ---------------------------------------------------------------

@pytest.fixture
def thresholds(monkeypatch):
    monkeypatch.setattr(config, "EVIDENCE_ABSTAIN_SCORE", 0.60)
    monkeypatch.setattr(config, "EVIDENCE_WEAK_SCORE", 0.70)
    monkeypatch.setattr(config, "EVIDENCE_STRONG_SCORE", 0.85)


def _retrieval(score):
    return {"hybrid": [_candidate("src/A.php", score)]}


@pytest.mark.parametrize("score, level", [(0.40, "insufficient"), (0.65, "weak"), (0.80, "moderate"), (0.95, "strong")])
def test_evidence_level_from_the_best_score(thresholds, score, level):
    evidence = rag_api.assess_evidence(_retrieval(score))
    assert evidence["level"] == level and evidence["label"] == rag_api.EVIDENCE_LABELS[level]
    assert evidence["score"] == score and evidence["reasons"]


def test_a_follow_up_is_never_refused(thresholds):
    assert rag_api.assess_evidence(_retrieval(0.40), follow_up=True)["level"] == "weak"


def test_answer_checks_lower_the_level(thresholds):
    grounded = {"simple": "x", "technical": "y", "citations": {"grounded": True, "cited": [1]}}
    ungrounded = {"simple": "x", "technical": "y", "citations": {"grounded": False, "cited": []}}
    unsure = {"simple": "I could not determine this from the retrieved repository context.", "technical": "",
              "citations": {"grounded": True, "cited": [1]}}

    assert rag_api.assess_evidence(_retrieval(0.95), answer=grounded)["level"] == "strong"
    assert rag_api.assess_evidence(_retrieval(0.95), answer=ungrounded)["level"] == "moderate"
    assert rag_api.assess_evidence(_retrieval(0.95), answer=unsure)["level"] == "weak"
    assert rag_api.assess_evidence({"hybrid": []})["level"] == "insufficient"


# ---- the Ask pipeline refuses without spending a key ---------------------------------

class _ScoredRetriever:
    def __init__(self, score):
        self.score, self.options = score, []

    def search(self, question, **options):
        self.options.append(options)
        hit = _chunk("src/A.php", self.score)
        return {"semantic": [hit], "hybrid": [hit], "final": [hit], "llm_used": False,
                "timings": {"retrieval_ms": 3, "rerank_ms": 0}}


def test_off_topic_question_is_refused_without_any_llm_call(thresholds, monkeypatch):
    monkeypatch.setattr(config, "GENERAL_ANSWERS", False)
    fake = _ScoredRetriever(0.45)
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)
    monkeypatch.setattr(rag_api, "generate_answer", lambda *a, **k: pytest.fail("no answer call for weak evidence"))

    out = rag_api.get_rag_answer("How do I bake a chocolate cake?")

    assert out["abstained"] is True and out["answer"] is None and out["llm_used"] is False
    assert out["warning"] == rag_api.ABSTAIN_WARNING and out["evidence"]["level"] == "insufficient"
    assert out["intent"]["intent"] == "explain" and out["sources"][0]["in_prompt"] is False
    # the retriever was told not to rerank such weak evidence either
    assert fake.options[0]["skip_rerank_below"] == 0.60 and fake.options[0]["intent"] == "explain"


def test_follow_up_with_weak_evidence_is_still_answered(thresholds, monkeypatch):
    fake = _ScoredRetriever(0.45)
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)
    asked = []

    def generate_answer(question, results, history=None, model=None, intent=None):
        asked.append(intent)
        return {"simple": "s", "technical": "t", "diagram_code": "graph TD; A-->B"}

    monkeypatch.setattr(rag_api, "generate_answer", generate_answer)
    history = [{"role": "user", "content": "Where is verifyEntityLoaded implemented?"},
               {"role": "assistant", "content": "In VerifyEntityLoaded."}]

    out = rag_api.get_rag_answer("and where is it called?", history=history)

    assert out["abstained"] is False and asked == ["locate"]
    assert "skip_rerank_below" not in fake.options[0]
    assert out["evidence"]["level"] == "weak"


# ---- general-knowledge answers for in-scope questions the code cannot answer (2026-10-27) ----

@pytest.fixture
def weak_evidence(thresholds, monkeypatch):
    fake = _ScoredRetriever(0.45)
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)
    monkeypatch.setattr(rag_api, "generate_answer", lambda *a, **k: pytest.fail("the code answer must not run on weak evidence"))
    monkeypatch.setattr(config, "GENERAL_ANSWERS", True)
    return fake


def test_in_scope_question_without_evidence_gets_a_general_answer(weak_evidence, monkeypatch):
    asked = []

    def general_answer(question, project_facts, history=None, repository="x", model=None):
        asked.append((question, project_facts, repository))
        return {"in_scope": True, "answer": "You are working on the Ushahidi platform repository.", "prompt_version": "general@v1"}

    monkeypatch.setattr(rag_api.generator, "general_answer", general_answer)

    out = rag_api.get_rag_answer("What repository are we working on?")

    assert out["general"] is True and out["abstained"] is True and out["out_of_scope"] is False
    assert out["answer"]["simple"].startswith("You are working on") and out["answer"]["general"] is True
    assert out["answer"]["citations"]["grounded"] is False and out["answer"]["fallback_diagram_code"] == ""
    assert out["warning"] == rag_api.GENERAL_WARNING and out["llm_used"] is True
    assert all(s["in_prompt"] is False for s in out["sources"])          # no code was read for this answer
    assert "Disaster Response Intelligence Repo Hub" in asked[0][1] and "ushahidi" in asked[0][1]


def test_out_of_scope_question_is_refused(weak_evidence, monkeypatch):
    monkeypatch.setattr(rag_api.generator, "general_answer",
                        lambda *a, **k: {"in_scope": False, "answer": "", "prompt_version": "general@v1"})

    out = rag_api.get_rag_answer("Who is the Prime Minister of India?")

    assert out["out_of_scope"] is True and out["general"] is False and out["answer"] is None
    assert out["warning"] == rag_api.OUT_OF_SCOPE_WARNING and out["llm_used"] is False


def test_general_answer_failure_falls_back_to_the_plain_refusal(weak_evidence, monkeypatch):
    monkeypatch.setattr(rag_api.generator, "general_answer",
                        lambda *a, **k: (_ for _ in ()).throw(rag_api.GenerationError("rate limited")))

    out = rag_api.get_rag_answer("What is OAuth?")

    assert out["abstained"] is True and out["general"] is False and out["out_of_scope"] is False
    assert out["answer"] is None and out["warning"] == rag_api.ABSTAIN_WARNING


def test_project_facts_name_the_repository_and_the_hub(monkeypatch):
    class Stats:
        def stats(self):
            return {"repos": {"ushahidi": {"chunks": 5697}}}

    monkeypatch.setattr(rag_api, "get_retriever", lambda: Stats())
    facts = rag_api.project_facts("ushahidi")
    assert "github.com/ushahidi/platform" in facts and "5,697" in facts and "crisis-mapping" in facts



def test_answers_carry_the_project_facts(thresholds, monkeypatch):
    fake = _ScoredRetriever(0.80)
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)
    monkeypatch.setattr(rag_api, "project_facts", lambda repo: f"- facts for {repo}")
    seen = {}

    def generate_answer(question, results, history=None, model=None, intent=None, project_facts=None):
        seen["facts"] = project_facts
        return {"simple": "s", "technical": "t", "diagram_type": "mermaid", "diagram_code": "graph TD"}

    monkeypatch.setattr(rag_api, "generate_answer", generate_answer)
    rag_api.get_rag_answer("What repository are we working on?")
    assert seen["facts"] == "- facts for ushahidi"


def test_project_facts_are_cached_only_when_complete(monkeypatch):
    calls = []

    class Stats:
        def __init__(self, chunks):
            self.chunks = chunks

        def stats(self):
            calls.append(1)
            return {"repos": {"ushahidi": {"chunks": self.chunks}}}

    monkeypatch.setattr(rag_api, "_PROJECT_FACTS", {})
    monkeypatch.setattr(rag_api, "get_retriever", lambda: Stats(None))
    assert "chunks" not in rag_api.project_facts("ushahidi") and rag_api._PROJECT_FACTS == {}   # incomplete: not cached
    monkeypatch.setattr(rag_api, "get_retriever", lambda: Stats(5697))
    first = rag_api.project_facts("ushahidi")
    assert "5,697" in first and ("Investigate" in first) == ("investigate" not in rag_api.config.UI_HIDDEN_FEATURES)   # hidden tabs are not named
    assert rag_api.project_facts("ushahidi") is first and len(calls) == 2                        # second call served from cache
