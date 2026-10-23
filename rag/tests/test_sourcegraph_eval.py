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


# ---- saved-run choice, coverage, repo, limits (2026-10-22) ---------------------------

def write_run(directory, name, when, questions, settings="missing", llm=False):
    data = {"when": when, "questions": [
        {"question": q, "semantic": 2, "hybrid": 1, **({"llm": 1} if llm else {})} for q in questions
    ]}
    if settings != "missing":
        data["settings"] = settings
    path = directory / name
    path.write_text(json.dumps(data))
    return path


def test_saved_run_choice_needs_every_question_and_prefers_the_repo(tmp_path):
    texts = [q["question"] for q in QUESTIONS]
    legacy = write_run(tmp_path, "legacy.json", "2026-10-07 18:00", texts)                        # no settings: Ushahidi-only era
    ushahidi = write_run(tmp_path, "ushahidi.json", "2026-10-21 21:40", texts, {"repo": "ushahidi"})
    everything = write_run(tmp_path, "all.json", "2026-10-21 21:50", texts, {"repo": None})
    subset = write_run(tmp_path, "subset.json", "2026-10-22 09:00", texts[:1], {"repo": "ushahidi"})

    # The newest file covers 1 of 3 questions: never chosen for the whole set
    assert sourcegraph_eval.latest_rag_results(tmp_path, questions=QUESTIONS, repo="ushahidi") == ushahidi
    assert sourcegraph_eval.latest_rag_results(tmp_path, questions=QUESTIONS, repo="all") == everything
    # No run of that repo: the newest complete run is the fallback
    assert sourcegraph_eval.latest_rag_results(tmp_path, questions=QUESTIONS, repo="self") == everything
    # A subset the small run covers can use it
    assert sourcegraph_eval.latest_rag_results(tmp_path, questions=QUESTIONS[:1], repo="ushahidi") == subset
    assert sourcegraph_eval.latest_rag_results(tmp_path, questions=["nobody asked this"]) is None

    assert sourcegraph_eval.run_repo(json.loads(legacy.read_text())) == "ushahidi"
    assert sourcegraph_eval.run_repo(json.loads(everything.read_text())) == "all"
    legacy.write_text(json.dumps({**json.loads(legacy.read_text()), "when": "2026-10-23 00:00"}))
    assert sourcegraph_eval.latest_rag_results(tmp_path, questions=QUESTIONS, repo="ushahidi") == legacy


def test_the_real_subset_run_is_never_picked_for_the_full_benchmark():
    from evaluate import load_questions

    questions = load_questions()
    chosen = sourcegraph_eval.latest_rag_results(questions=questions, repo="ushahidi")

    assert chosen is not None and chosen.name != "rerank25-subset.json"
    assert {q["question"] for q in questions} <= set(sourcegraph_eval.rag_ranks_from_file(chosen))


def canned_rows(questions, ranks=None):
    ranks = ranks or {}
    return [{"number": q["number"], "question": q["question"], "category": q.get("category", ""), "intent": "keywords",
             "query": "repo:x foo", "attempts": 1, "match_count": 10, "duration_ms": 100, "skipped": [], "limit_hit": False,
             "partial": [], "sourcegraph": ranks.get(q["number"]), "top_result": None, "error": None, "seconds": 0.1}
            for q in questions]


def test_partial_rag_run_is_scored_on_the_covered_questions_without_crashing():
    rows = canned_rows(QUESTIONS, {1: 1, 2: None, 3: 2})
    rag_ranks = {QUESTIONS[0]["question"]: {"semantic": 2, "hybrid": 3, "llm": 1}}       # 1 of 3 questions

    systems, summaries = sourcegraph_eval.build_summaries(rows, rag_ranks)
    report = sourcegraph_eval.render_markdown(rows, rag_ranks, "now", "https://sourcegraph.com", "`subset.json`",
                                              rag_repo="ushahidi")

    assert systems == ["sourcegraph", "semantic", "hybrid", "llm"]
    assert {s["queries"] for s in summaries.values()} == {1}                                # same questions for every system
    assert summaries["hybrid"]["mrr"] == pytest.approx(1 / 3) and summaries["sourcegraph"]["mrr"] == 1.0
    assert "The RAG ranks cover 1 of the 3 questions" in report
    assert "Sourcegraph on all 3: MRR@10 0.500" in report
    assert "on **1** question(s): #1" in report and "Tie on 0 (of the 1 questions with RAG ranks)." in report
    assert "| 2 | - | n/a | n/a | n/a |" in report                                         # no RAG rank != not found


def test_the_real_subset_run_renders(tmp_path):
    from evaluate import load_questions

    questions = load_questions()
    for number, item in enumerate(questions, 1):
        item["number"] = number
    subset = sourcegraph_eval.EVAL_DIR / "rerank25-subset.json"
    if not subset.exists():
        pytest.skip("reports/eval/rerank25-subset.json is not available here (e.g. inside the CI image)")
    rag_ranks = sourcegraph_eval.rag_ranks_from_file(subset)

    report = sourcegraph_eval.render_markdown(canned_rows(questions), rag_ranks, "now", "x", "`rerank25-subset.json`")

    assert "The RAG ranks cover 7 of the 33 questions" in report and "## Head to head" in report


def test_count_limit_is_reported_apart_from_partial_results():
    rows = canned_rows(QUESTIONS + [{"number": 4, "question": "q4", "relevant": []}])
    rows[0].update(skipped=["shard-match-limit"], match_count=10)              # old shape: own count: limit
    rows[1].update(skipped=[], limit_hit=True, match_count=10)                  # new shape
    rows[2].update(skipped=["shard-timeout"], match_count=4)                   # real partial result
    rows[3].update(skipped=["shard-match-limit"], match_count=3)               # stopped below the count: partial

    report = sourcegraph_eval.render_markdown(rows, {}, "now", "x", "none found")

    assert ("2 with partial results (server-side skips: shard-match-limit, shard-timeout), "
            "2 with the limit reached (only the first 10 matches requested)") in report
    assert sourcegraph_eval.skip_state(["display"], False, 3, 10) == (True, [])
    assert sourcegraph_eval.skip_state(["document-match-limit", "shard-timeout"], False, 12, 10) == (True, ["shard-timeout"])
    assert sourcegraph_eval.skip_state(None, None, 0, 10) == (False, [])


def test_evaluate_rows_classify_skips_for_both_result_shapes(monkeypatch):
    results = iter([
        {"skipped": ["shard-match-limit"], "limit_hit": False, "match_count": 10},   # before the client change
        {"skipped": [], "limit_hit": True, "match_count": 10},                       # after it
        {"skipped": ["shard-timeout"], "limit_hit": False, "match_count": 2},
    ])

    def fake_search(question, k=10, client=None, llm_complete=None):
        return {"formulation": {"intent": "keywords"}, "query": "q", "attempts": [{}], "duration_ms": 5,
                "results": [], **next(results)}

    monkeypatch.setattr(sourcegraph, "search_question", fake_search)

    rows = sourcegraph_eval.evaluate_sourcegraph(QUESTIONS, pause=0, progress=lambda *_: None)

    assert [(row["limit_hit"], row["partial"]) for row in rows] == [(True, []), (True, []), (False, ["shard-timeout"])]
    assert rows[0]["skipped"] == ["shard-match-limit"]                          # raw value kept in the JSON


def test_corpus_sentence_matches_the_rag_repository(monkeypatch):
    monkeypatch.setattr(sourcegraph_eval.config, "SOURCEGRAPH_REPO", "github.com/ushahidi/platform")
    assert sourcegraph_eval.sourcegraph_repo_name() == "ushahidi"

    rows = canned_rows(QUESTIONS)
    ranks = {q["question"]: {"semantic": 1, "hybrid": 1} for q in QUESTIONS}

    def report(repo):
        return sourcegraph_eval.render_markdown(rows, ranks, "now", "x", "y", rag_repo=repo)

    assert "Both search the same code" in report("ushahidi")
    assert "Both search the same code" not in report("all") and "every indexed repository" in report("all")
    assert "not comparable" in report("self")
    assert "same code" not in sourcegraph_eval.render_markdown(rows, {}, "now", "x", "none found")


class RecordingRetriever:
    def __init__(self):
        self.repos = []

    def search(self, question, use_llm=True, repo="unset", **options):
        self.repos.append(repo)
        hit = {"source": "src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php"}
        return {"semantic": [hit], "hybrid": [hit], "final": [hit], "llm_used": False}


def test_live_rag_ranks_pass_the_repository(monkeypatch):
    import retrieval

    recorder = RecordingRetriever()
    monkeypatch.setattr(retrieval, "get_retriever", lambda: recorder)

    ranks = sourcegraph_eval.live_rag_ranks(QUESTIONS[:1], repo="ushahidi")

    assert recorder.repos == ["ushahidi"] and ranks[QUESTIONS[0]["question"]] == {"semantic": 1, "hybrid": 1}


def test_main_defaults_the_rag_side_to_the_api_repository(monkeypatch, tmp_path):
    import retrieval

    recorder = RecordingRetriever()
    monkeypatch.setattr(retrieval, "get_retriever", lambda: recorder)
    monkeypatch.setattr(sourcegraph_eval.config, "DEFAULT_REPO", "ushahidi")
    monkeypatch.setattr(sourcegraph_eval, "load_questions", lambda: [dict(q) for q in QUESTIONS])
    monkeypatch.setattr(sourcegraph_eval, "evaluate_sourcegraph", lambda questions, **kw: canned_rows(questions))
    output = tmp_path / "sg.md"

    report = sourcegraph_eval.main(["--live-rag", "--pause", "0", "--output", str(output)])

    assert recorder.repos == ["ushahidi"] * 3
    assert "live retrieval run (no LLM, repo=ushahidi)" in report and "Both search the same code" in report
    data = json.loads(output.with_suffix(".json").read_text())
    assert data["rag_repo"] == "ushahidi" and data["rag_coverage"] == {"covered": 3, "questions": 3}

    recorder.repos.clear()
    report = sourcegraph_eval.main(["--live-rag", "--repo", "all", "--pause", "0", "--output", str(output)])
    assert recorder.repos == [None] * 3 and "every indexed repository" in report

    with pytest.raises(SystemExit):
        sourcegraph_eval.main(["--repo", "nope", "--output", str(output)])


def test_main_saved_run_choice_and_its_label(monkeypatch, tmp_path):
    texts = [q["question"] for q in QUESTIONS]
    write_run(tmp_path, "all.json", "2026-10-21 21:50", texts, {"repo": None})
    monkeypatch.setattr(sourcegraph_eval, "EVAL_DIR", tmp_path)
    monkeypatch.setattr(sourcegraph_eval.config, "DEFAULT_REPO", "ushahidi")
    monkeypatch.setattr(sourcegraph_eval, "load_questions", lambda: [dict(q) for q in QUESTIONS])
    monkeypatch.setattr(sourcegraph_eval, "evaluate_sourcegraph", lambda questions, **kw: canned_rows(questions))
    output = tmp_path / "out" / "sg.md"

    report = sourcegraph_eval.main(["--pause", "0", "--output", str(output)])

    assert "`all.json` (repo=all); no complete saved run searched repo=ushahidi" in report
    assert "every indexed repository" in report

    write_run(tmp_path, "ushahidi.json", "2026-10-21 21:40", texts, {"repo": "ushahidi"})
    report = sourcegraph_eval.main(["--pause", "0", "--output", str(output)])
    assert "`ushahidi.json` (repo=ushahidi)." in report and "Both search the same code" in report
