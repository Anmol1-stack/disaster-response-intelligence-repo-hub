import json

import pytest

import sourcegraph
from tests.test_sourcegraph import FakeClient
from tools import sourcegraph_eval


QUESTIONS = [
    {"number": 1, "question": "Which use cases call verifyEntityLoaded?", "category": "A",
     "relevant": ["src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php"]},
    {"number": 2, "question": "Show me zzqq nothing", "category": "A",
     "relevant": ["src/whatever.php"]},
    {"number": 3, "question": "Where is the EntityExists contract defined?", "category": "B",
     "relevant": ["src/Ushahidi/Contracts/EntityExists.php"]},
]


@pytest.fixture(autouse=True)
def clear_cache():
    sourcegraph._cache.clear()
    yield
    sourcegraph._cache.clear()


def test_evaluate_rows_record_rank_query_and_empty_results():
    rows = sourcegraph_eval.evaluate_sourcegraph(QUESTIONS[:2], client=FakeClient(), pause=0, progress=lambda *_: None)

    assert rows[0]["sourcegraph"] == 1
    assert rows[0]["intent"] == "usage"
    assert rows[0]["attempts"] == 1
    assert rows[0]["top_result"].startswith("src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php:")
    assert rows[0]["error"] is None

    assert rows[1]["sourcegraph"] is None
    assert rows[1]["match_count"] == 0
    assert rows[1]["attempts"] >= 1


def test_request_errors_do_not_stop_the_run():
    client = FakeClient()

    def boom(*args):
        raise sourcegraph.SourcegraphError("offline")

    client._fetch = boom

    rows = sourcegraph_eval.evaluate_sourcegraph(QUESTIONS, client=client, pause=0, progress=lambda *_: None)

    assert len(rows) == 3
    assert all(row["error"] == "offline" and row["sourcegraph"] is None for row in rows)


def test_rag_ranks_from_file_and_latest(tmp_path):
    older = tmp_path / "a.json"
    newer = tmp_path / "b.json"

    older.write_text(json.dumps({"when": "2026-01-01 10:00", "questions": [{"question": "q", "semantic": 2, "hybrid": 1}]}))
    newer.write_text(json.dumps({"when": "2026-02-01 10:00", "questions": [{"question": "q", "semantic": 3, "hybrid": 2, "llm": 1}]}))
    (tmp_path / "noranks.json").write_text(json.dumps({"when": "2026-03-01", "questions": [{"question": "q"}]}))

    assert sourcegraph_eval.latest_rag_results(tmp_path) == newer
    assert sourcegraph_eval.rag_ranks_from_file(newer) == {"q": {"semantic": 3, "hybrid": 2, "llm": 1}}
    assert sourcegraph_eval.latest_rag_results(tmp_path / "missing") is None


def test_report_lists_systems_summary_and_head_to_head():
    rows = sourcegraph_eval.evaluate_sourcegraph(QUESTIONS, client=FakeClient(), pause=0, progress=lambda *_: None)

    rag_ranks = {
        QUESTIONS[0]["question"]: {"semantic": 3, "hybrid": 2, "llm": 1},
        QUESTIONS[1]["question"]: {"semantic": None, "hybrid": 4, "llm": 2},
        QUESTIONS[2]["question"]: {"semantic": 1, "hybrid": 1, "llm": 1},
    }

    systems, summaries = sourcegraph_eval.build_summaries(rows, rag_ranks)

    assert systems == ["sourcegraph", "semantic", "hybrid", "llm"]
    assert summaries["sourcegraph"]["queries"] == 3
    assert summaries["hybrid"]["mrr"] == pytest.approx((1 / 2 + 1 / 4 + 1) / 3)

    report = sourcegraph_eval.render_markdown(rows, rag_ranks, "now", "https://sourcegraph.com", "`x.json`")

    assert "| sourcegraph |" in report and "| hybrid |" in report
    assert "## Head to head" in report
    assert "## By query type" in report
    assert "| usage |" in report
    assert "`verifyEntityLoaded`" in report              # query shown without the repo/scope prefix
    assert "Which use cases call verifyEntityLoaded?" in report


def test_better_rank_comparison():
    assert sourcegraph_eval._better(1, 2)
    assert sourcegraph_eval._better(3, None)
    assert not sourcegraph_eval._better(None, 1)
    assert not sourcegraph_eval._better(2, 2)


def test_parse_subset():
    questions = [{"question": str(i)} for i in range(1, 6)]

    assert [q["question"] for q in sourcegraph_eval.parse_subset("2, 5", questions)] == ["2", "5"]
    assert sourcegraph_eval.parse_subset("", questions) == questions
