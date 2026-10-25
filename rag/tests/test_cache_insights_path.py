"""Answer cache, Insights / feedback, learning path."""

import pytest

import config
import insights
import rag_api


def _hit(source, score, cls="A", method="run", summary="", doc=False):
    return {"id": source, "repo": "ushahidi", "source": source, "filename": source.rsplit("/", 1)[-1], "namespace": "",
            "class": cls, "class_kind": "class", "method": method, "type": "doc" if doc else "method", "language": "php",
            "start_line": 1, "end_line": 9, "content": "code", "score": score, "similarity": 0.8, "distance": 0.2,
            "summary": summary, "semantic_rank": 1}


class _Retriever:
    def __init__(self, hits):
        self.hits, self.calls = hits, 0

    def search(self, question, **options):
        self.calls += 1
        return {"semantic": self.hits, "hybrid": self.hits, "final": self.hits, "llm_used": False,
                "timings": {"retrieval_ms": 5, "rerank_ms": 0}}


@pytest.fixture
def pipeline(monkeypatch):
    fake = _Retriever([_hit("src/A.php", 0.95)])
    monkeypatch.setattr(rag_api, "get_retriever", lambda: fake)
    answers = []

    def generate_answer(question, results, history=None, model=None, intent=None):
        answers.append(question)
        return {"simple": "s", "technical": "t", "diagram_code": "graph TD; A-->B"}

    monkeypatch.setattr(rag_api, "generate_answer", generate_answer)
    return fake, answers


def test_a_repeated_first_question_is_served_from_the_cache(pipeline, monkeypatch):
    fake, answers = pipeline
    monkeypatch.setattr(config, "ANSWER_CACHE_TTL", 3600)

    first = rag_api.get_rag_answer("Where is X?")
    again = rag_api.get_rag_answer("  where is x? ")          # whitespace and case do not matter

    assert first["cached"] is False and again["cached"] is True and again["cached_at"]
    assert answers == ["Where is X?"] and fake.calls == 1        # no second retrieval, no second LLM call
    assert again["answer"] == first["answer"] and "served_ms" in again["timings"]


def test_follow_ups_failures_and_a_disabled_cache_are_not_cached(pipeline, monkeypatch):
    fake, answers = pipeline
    monkeypatch.setattr(config, "ANSWER_CACHE_TTL", 3600)
    history = [{"role": "user", "content": "Where is X?"}, {"role": "assistant", "content": "In A."}]
    rag_api.get_rag_answer("and where is it called?", history=history)
    rag_api.get_rag_answer("and where is it called?", history=history)
    assert answers == ["and where is it called?"] * 2

    monkeypatch.setattr(rag_api, "generate_answer", lambda *a, **k: (_ for _ in ()).throw(rag_api.GenerationError("down")))
    assert rag_api.get_rag_answer("Q2")["cached"] is False
    assert rag_api.get_rag_answer("Q2")["cached"] is False      # a failed answer is retried, not replayed

    monkeypatch.setattr(config, "ANSWER_CACHE_TTL", 0)
    assert rag_api.get_rag_answer("Where is X?")["cached"] is False


def test_the_cache_is_bounded(pipeline, monkeypatch):
    monkeypatch.setattr(config, "ANSWER_CACHE_TTL", 3600)
    monkeypatch.setattr(config, "ANSWER_CACHE_SIZE", 2)
    for question in ("q1", "q2", "q3"):
        rag_api.get_rag_answer(question)
    assert len(rag_api._ANSWER_CACHE) == 2


def test_every_question_becomes_an_insights_event(pipeline, monkeypatch):
    monkeypatch.setattr(config, "ANSWER_CACHE_TTL", 3600)
    rag_api.get_rag_answer("Where is X?")
    rag_api.get_rag_answer("Where is X?")
    summary = insights.summary()
    assert summary["questions"] == 2 and summary["cached"] == 1 and summary["answered_by_llm"] == 2
    assert summary["intents"] == {"locate": 2} and summary["recent"][0]["cached"] is True
    assert (config.HUB_DATA_DIR / "insights.jsonl").read_text().count("\n") == 2


def test_feedback_is_recorded_and_summarised(tmp_path):
    insights.record_feedback({"question": "Q" * 400, "rating": "up", "intent": "flow", "evidence": "strong"})
    insights.record_feedback({"question": "Other", "rating": "down", "intent": "flow"})
    feedback = insights.summary()["feedback"]
    assert (feedback["up"], feedback["down"]) == (1, 1) and feedback["by_intent"] == {"flow": {"up": 1, "down": 1}}
    assert len(feedback["recent"][1]["question"]) == insights.QUESTION_CHARS      # questions are cut


def test_insights_files_are_capped(monkeypatch):
    monkeypatch.setattr(insights, "MAX_FILE_BYTES", 10)
    insights.record_ask({"question": "first"})
    insights.record_ask({"question": "second"})
    assert (config.HUB_DATA_DIR / "insights.jsonl").read_text().count("\n") == 1
    assert insights.summary()["questions"] == 2                                    # memory still has both


def test_percentiles():
    assert insights.percentile([5, 1, 3, None], 0.5) == 3 and insights.percentile([], 0.5) is None


def test_learning_path_orders_by_layer_and_groups_by_file(monkeypatch):
    hits = [
        _hit("src/Ushahidi/Modules/V5/Repository/PostRepository.php", 0.90, "PostRepository", "find", "Finds posts."),
        _hit("src/Ushahidi/Modules/V5/Http/Controllers/PostController.php", 0.85, "PostController", "index"),
        _hit("docs/posts.md", 0.70, "", "Posts", doc=True),
        _hit("app/Policies/PostPolicy.php", 0.80, "PostPolicy", "update"),
        _hit("src/Ushahidi/Modules/V5/Http/Controllers/PostController.php", 0.60, "PostController", "show"),
    ]
    monkeypatch.setattr(rag_api, "get_retriever", lambda: _Retriever(hits))

    path = rag_api.learning_path("posts")

    assert [s["layer"] for s in path["steps"]] == ["overview", "controllers", "policies", "repositories"]
    assert [s["step"] for s in path["steps"]] == [1, 2, 3, 4]
    controller = path["steps"][1]
    assert [sym["name"] for sym in controller["symbols"]] == ["PostController::index", "PostController::show"]
    assert path["steps"][3]["summary"] == "Finds posts." and path["intent"]["intent"] == "explain"
    assert path["steps"][3]["symbols"][0]["summary"] == ""                # not repeated under the symbol


def test_learning_path_keeps_one_overview_page(monkeypatch):
    hits = [_hit(f"docs/page{i}.md", 0.9 - i / 100, "", f"P{i}", doc=True) for i in range(3)] + [
        _hit("src/X/Http/Controllers/XController.php", 0.5, "XController", "index")]
    monkeypatch.setattr(rag_api, "get_retriever", lambda: _Retriever(hits))
    assert [s["layer"] for s in rag_api.learning_path("x topic")["steps"]] == ["overview", "controllers"]
