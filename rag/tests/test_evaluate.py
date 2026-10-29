import os

import pytest

import config
from evaluate import first_relevant_rank, load_questions, render_markdown, summarize


def test_render_markdown_lists_every_system_and_question():
    summaries = {"semantic": summarize([1, None]), "hybrid": summarize([1, 2])}
    rows = [
        {"question": "q1", "semantic": 1, "hybrid": 1},
        {"question": "q2", "semantic": None, "hybrid": 2},
    ]

    text = render_markdown(summaries, {"mean_s": 1.5, "max_s": 2.0}, rows, ["semantic", "hybrid"], "now")

    assert "| semantic | 0.500 |" in text
    assert "| hybrid | 0.750 |" in text
    assert "| 2 | - | 2 | q2 |" in text
    assert "mean 1.5 s" in text


def test_first_relevant_rank():
    results = [{"source": "a.php"}, {"source": "b.php"}, {"source": "c.php"}]

    assert first_relevant_rank(results, ["b.php", "c.php"]) == 2
    assert first_relevant_rank(results, ["z.php"]) is None
    # Only the top k results count
    assert first_relevant_rank(results, ["c.php"], k=2) is None


def test_summarize_metrics():
    summary = summarize([1, 2, None, 4])

    assert summary["queries"] == 4
    assert summary["mrr"] == pytest.approx((1 + 0.5 + 0 + 0.25) / 4)
    assert summary["hit@1"] == 25.0
    assert summary["hit@3"] == 50.0
    assert summary["hit@5"] == 75.0


def test_summarize_empty():
    assert summarize([])["mrr"] == 0.0


def test_question_dataset_is_well_formed():
    questions = load_questions()

    assert len(questions) >= 30
    assert len({q["question"] for q in questions}) == len(questions)

    for q in questions:
        assert q["question"].strip()
        assert q["relevant"], q["question"]
        assert all("\\" not in path for path in q["relevant"])


@pytest.mark.skipif(
    not config.REPO_PATH.is_dir(),
    reason="Ushahidi repository not cloned",
)
def test_ground_truth_files_exist_in_ushahidi():
    for q in load_questions():
        for path in q["relevant"]:
            assert os.path.exists(config.REPO_PATH / path), path


# ---- ablation flags (2026-10-21) ------------------------------------------

def test_render_markdown_records_label_settings_and_model_only_when_used():
    from evaluate import describe_settings

    summaries = {"semantic": summarize([1]), "hybrid": summarize([1])}
    rows = [{"question": "q1", "semantic": 1, "hybrid": 1}]
    settings = {"store": "faiss", "candidates": 50, "rerank_top_k": None, "docs": False}

    text = render_markdown(summaries, {"mean_s": 1.0, "max_s": 1.0}, rows, ["semantic", "hybrid"], "now",
                           label="phase6 baseline", settings=settings)

    assert "— phase6 baseline" in text
    assert "Settings: store=faiss, candidates=50, docs=False" in text
    assert "LLM (not used)" in text and config.GROQ_MODEL not in text

    with_llm = render_markdown({**summaries, "llm": summarize([1])}, {"mean_s": 1.0, "max_s": 1.0},
                               [{**rows[0], "llm": 1}], ["semantic", "hybrid", "llm"], "now", llm_model="openai/gpt-oss-20b")
    assert "LLM `openai/gpt-oss-20b`" in with_llm
    assert describe_settings({}) == ""


def test_evaluate_main_passes_flags_to_the_retriever(monkeypatch, tmp_path):
    import evaluate

    class Recorder:
        vector_store = "chroma"

        def __init__(self):
            self.calls = []

        def use_store(self, name):
            self.vector_store = name

        def search(self, question, use_llm=True, **options):
            self.calls.append((use_llm, options))
            hit = {"source": "src/Ushahidi/Contracts/EntityExists.php", "start_line": 1}
            return {"semantic": [hit], "hybrid": [hit], "final": [hit], "llm_used": False, "llm_model": None,
                    "timings": {"retrieval_ms": 1, "rerank_ms": 0}}

    recorder = Recorder()
    import retrieval
    monkeypatch.setattr(retrieval, "get_retriever", lambda: recorder)
    monkeypatch.setattr(evaluate, "REPORTS_DIR", tmp_path)
    output = tmp_path / "out.json"

    evaluate.main(["--no-llm", "--questions", "1", "--store", "faiss", "--candidates", "50", "--rerank-top-k", "5",
                   "--no-query-instruction", "--no-docs", "--repo", "ushahidi", "--label", "ablation", "--output", str(output)])

    assert recorder.vector_store == "faiss"
    assert recorder.calls == [(False, {"repo": "ushahidi", "candidates": 50, "rerank_top_k": 5, "use_query_instruction": False, "include_docs": False})]

    import json
    data = json.loads(output.read_text())
    assert data["label"] == "ablation"
    assert data["settings"] == {"store": "faiss", "candidates": 50, "rerank_top_k": 5, "query_instruction": False, "docs": False, "repo": "ushahidi",
                                "questions": "questions.json"}
    assert data["repo"] == "ushahidi" and data["commit"] == evaluate.config.USHAHIDI_COMMIT
    assert data["llm_model"] is None
    assert data["summary"]["hybrid"]["mrr"] == 1.0



def test_llm_rows_record_whether_the_rerank_happened(monkeypatch, tmp_path):
    import json

    import evaluate
    import retrieval

    hit = {"source": "src/Ushahidi/Contracts/EntityExists.php", "start_line": 1}
    outcomes = iter([True, False])

    class Flaky:
        vector_store = "chroma"

        def use_store(self, name):
            self.vector_store = name

        def search(self, question, use_llm=True, **options):
            used = next(outcomes)
            return {"semantic": [hit], "hybrid": [hit], "final": [hit], "llm_used": used,
                    "llm_model": "qwen/qwen3.8-27b" if used else None, "timings": {"retrieval_ms": 1, "rerank_ms": 0}}

    monkeypatch.setattr(retrieval, "get_retriever", lambda: Flaky())
    monkeypatch.setenv("GROQ_API_KEYS", "k1")
    output = tmp_path / "out.json"

    evaluate.main(["--questions", "1,2", "--output", str(output)])

    data = json.loads(output.read_text())
    assert [row["llm_used"] for row in data["questions"]] == [True, False]
    assert data["questions"][0]["llm_model"] == "qwen/qwen3.8-27b"
    assert data["summary"]["llm"]["reranked"] == 1 and data["summary"]["llm"]["fallbacks"] == 1


# ---- repository default of the entry points (2026-10-22) ------------------------

class RepoRecorder:
    """Retriever stand-in that records the repo of every search."""
    vector_store = "chroma"

    def __init__(self):
        self.repos = []

    def use_store(self, name):
        self.vector_store = name

    def search(self, question, use_llm=True, repo="unset", **options):
        self.repos.append(repo)
        hit = {"repo": repo or "ushahidi", "source": "src/Ushahidi/Contracts/EntityExists.php", "start_line": 1, "end_line": 9,
               "semantic_rank": 1, "namespace": "", "class": "", "class_kind": "", "method": "", "type": "method",
               "score": 1.0, "similarity": 1.0, "identifier_matches": [], "code_matches": [], "structural_matches": [],
               "content": "..."}
        return {"semantic": [hit], "hybrid": [hit], "final": [hit], "llm_used": False, "llm_model": None,
                "timings": {"retrieval_ms": 1, "rerank_ms": 0}}


def test_evaluate_main_searches_the_api_default_repo_unless_told_all(monkeypatch, tmp_path):
    import json

    import evaluate
    import retrieval

    recorder = RepoRecorder()
    monkeypatch.setattr(retrieval, "get_retriever", lambda: recorder)
    monkeypatch.setattr(config, "DEFAULT_REPO", "ushahidi")
    output = tmp_path / "out.json"

    evaluate.main(["--no-llm", "--questions", "1", "--output", str(output)])
    assert recorder.repos == ["ushahidi"]
    assert json.loads(output.read_text())["settings"]["repo"] == "ushahidi"

    evaluate.main(["--no-llm", "--questions", "1", "--repo", "all", "--output", str(output)])
    assert recorder.repos[-1] is None                                          # no filter
    assert json.loads(output.read_text())["settings"]["repo"] == "all"         # recorded, not None

    # It follows the configured default, it does not hard-code Ushahidi
    monkeypatch.setattr(config, "DEFAULT_REPO", "self")
    evaluate.main(["--no-llm", "--questions", "1", "--output", str(output)])
    assert recorder.repos[-1] == "self"

    with pytest.raises(SystemExit) as exit_info:
        evaluate.main(["--no-llm", "--questions", "1", "--repo", "nope", "--output", str(output)])
    assert exit_info.value.code == 2


def test_search_cli_searches_the_api_default_repo(monkeypatch, capsys):
    import retrieval
    import search

    recorder = RepoRecorder()
    monkeypatch.setattr(retrieval, "get_retriever", lambda: recorder)
    monkeypatch.setattr(config, "DEFAULT_REPO", "ushahidi")

    search.main(["--no-llm", "where", "is", "sms", "parsed"])
    assert recorder.repos == ["ushahidi"]
    out = capsys.readouterr().out
    assert "repository: ushahidi" in out and "Source: ushahidi:src/Ushahidi/Contracts/EntityExists.php:1-9" in out
    assert "where is sms parsed" in out

    search.main(["--no-llm", "--repo", "all", "x"])
    assert recorder.repos[-1] is None and "repository: all repositories" in capsys.readouterr().out

    search.main(["--no-llm", "--repo", "self", "x"])
    assert recorder.repos[-1] == "self"

    with pytest.raises(SystemExit):
        search.main(["--repo", "nope", "x"])


def test_search_cli_without_a_database_prints_the_reason_and_exits_1(monkeypatch, capsys):
    # Patch proposed by tools/ai_fix.py (reports/ai-fix-2026-10-22-rag-search-py-crashes-with-a-python.md),
    # reviewed and merged by hand; this test pins it
    import retrieval
    import search

    def missing():
        raise retrieval.DatabaseNotReadyError("Vector database not found: build it with python ingestion.py")

    monkeypatch.setattr(retrieval, "get_retriever", missing)

    with pytest.raises(SystemExit) as exit_info:
        search.main(["--no-llm", "where", "is", "sms", "parsed"])

    assert exit_info.value.code == 1
    captured = capsys.readouterr()
    assert "build it with python ingestion.py" in captured.err
    assert "Traceback" not in captured.err
