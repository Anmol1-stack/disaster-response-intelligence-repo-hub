"""
tools/rag_ablation.py without a database: the configuration matrix, the
measurement loop over a fake retriever, and the findings that are written
from the numbers.
"""

import json

import pytest

import config
from tools import rag_ablation


HIT = {"source": "src/Ushahidi/Contracts/EntityExists.php", "start_line": 1, "type": "method", "repo": "ushahidi"}

MISS = {"source": "src/Other.php", "start_line": 1, "type": "doc", "repo": "ushahidi"}


class FakeRetriever:
    """Answers depend on the store and the search options so every configuration is distinguishable."""

    def __init__(self):
        self.vector_store = "chroma"
        self.stores = []
        self.calls = []
        self._faiss = type("F", (), {"build_ms": 42})()

    def use_store(self, name):
        self.vector_store = name
        self.stores.append(name)

    def search(self, question, use_llm=True, **options):
        self.calls.append((use_llm, dict(options)))
        semantic = [MISS, HIT] if options.get("include_docs", True) else [HIT, MISS]
        hybrid = [HIT, MISS] if options.get("candidates") != 10 else [MISS, MISS, HIT]
        return {"semantic": semantic, "hybrid": hybrid, "final": hybrid, "llm_used": False, "llm_model": None,
                "timings": {"retrieval_ms": 5, "rerank_ms": 0, "embed_ms": 4, "query_ms": 1}}

    def stats(self):
        return {"chunks": 2, "repos": {"ushahidi": {"chunks": 2, "commit": "78f81b4b"}}}


QUESTIONS = [
    {"question": "Where is the EntityExists contract defined?", "relevant": ["src/Ushahidi/Contracts/EntityExists.php"]},
    {"question": "second", "relevant": ["src/Ushahidi/Contracts/EntityExists.php"]},
]


def test_default_configurations_cover_every_axis():
    configurations = rag_ablation.default_configurations()

    assert [group for _, group, _, _ in configurations] == ["baseline", "store", "candidates", "candidates", "docs", "instruction", "repo"]
    assert configurations[1][3] == "faiss"
    assert all(store == "chroma" for name, _, _, store in configurations if name != "store=faiss")
    assert {kwargs.get("candidates") for _, group, kwargs, _ in configurations if group == "candidates"} == {10, 50}
    assert configurations[4][2]["include_docs"] is False
    assert configurations[5][2]["use_query_instruction"] is False
    assert configurations[6][2]["repo"] == config.DEFAULT_REPO


def test_run_ablation_measures_every_configuration_and_restores_chroma():
    retriever = FakeRetriever()

    results = rag_ablation.run_ablation(retriever, QUESTIONS, rag_ablation.default_configurations(), progress=lambda *_: None)

    assert len(results) == 7 and all(call[0] is False for call in retriever.calls)
    assert retriever.stores[-1] == "chroma" and "faiss" in retriever.stores
    baseline, faiss, c10 = results[0], results[1], results[2]
    assert baseline["summary"]["hybrid"]["mrr"] == 1.0 and baseline["summary"]["semantic"]["mrr"] == 0.5
    assert c10["summary"]["hybrid"]["mrr"] == pytest.approx(1 / 3)
    assert faiss["faiss_build_ms"] == 42 and baseline["faiss_build_ms"] is None
    assert results[4]["summary"]["semantic"]["mrr"] == 1.0                      # no docs -> HIT first
    assert set(baseline["latency"]) == {"mean_s", "median_s", "max_s", "vector_query_mean_ms", "vector_query_max_ms",
                                        "embed_mean_ms", "embed_max_ms"}
    assert baseline["latency"]["embed_mean_ms"] == 4 and baseline["latency"]["vector_query_mean_ms"] == 1
    assert baseline["rows"][0]["top"] == "src/Ushahidi/Contracts/EntityExists.php:1"
    assert json.dumps(results)                                                 # serialisable


def test_changed_questions_treats_missing_as_rank_k_plus_one():
    improved, worsened = rag_ablation.changed_questions([None, 1, 3, 2], [2, 1, None, 1])

    assert improved == [1, 4] and worsened == [3]


def test_findings_are_written_from_the_numbers():
    retriever = FakeRetriever()
    results = rag_ablation.run_ablation(retriever, QUESTIONS, rag_ablation.default_configurations(), progress=lambda *_: None)

    findings = rag_ablation.write_findings(results)

    assert 5 <= len(findings) <= 10
    assert findings[0].startswith("Baseline") and "0.500 (semantic) to 1.000" in findings[0]
    assert any("FAISS" in f and "every question keeps its rank" in f and "42 ms to build" in f for f in findings)
    assert any("Candidates: 10 -> hybrid MRR@10 0.333 (-0.667" in f for f in findings)
    assert any(f.startswith("Repository filter (repo=ushahidi)") for f in findings)
    assert any("Best hybrid MRR@10" in f for f in findings)


def test_render_markdown_has_results_findings_and_per_question_table():
    retriever = FakeRetriever()
    results = rag_ablation.run_ablation(retriever, QUESTIONS, rag_ablation.default_configurations(), progress=lambda *_: None)
    findings = rag_ablation.write_findings(results)

    text = rag_ablation.render_markdown(results, findings, "2026-10-21 12:00", QUESTIONS, retriever.stats())

    assert text.startswith("# RAG retrieval ablation — 2026-10-21 12:00")
    assert "ushahidi 2 chunks (78f81b4b)" in text
    assert "| store=faiss | faiss | 0.500 | 1.000 |" in text
    assert "| candidates=10 | chroma | 0.500 | 0.333 |" in text
    assert "## Findings" in text and "1. Baseline" in text
    assert "| 1 | 1 | 1 | 3 | 1 | 1 | 1 | 1 | Where is the EntityExists contract defined? |" in text


def test_main_writes_dated_json_and_markdown(monkeypatch, tmp_path):
    import retrieval

    retriever = FakeRetriever()
    monkeypatch.setattr(retrieval, "get_retriever", lambda: retriever)
    monkeypatch.setattr(rag_ablation, "load_questions", lambda: QUESTIONS)

    rag_ablation.main(["--output-dir", str(tmp_path), "--questions", "1"])

    written = sorted(p.name for p in tmp_path.iterdir())
    assert len(written) == 2 and written[0].startswith("rag-ablation-") and written[0].endswith(".json")
    data = json.loads((tmp_path / written[0]).read_text())
    assert data["questions"] == 1 and len(data["configurations"]) == 7 and len(data["findings"]) >= 5
    assert data["collection"]["repos"]["ushahidi"]["chunks"] == 2



# ---- wording from the moved questions, measured latency, labelled setting (2026-10-22) ----

def result(name, group, hybrid, semantic=None, store="chroma", search=None, embed_ms=None, query_ms=5.0, mean_s=0.06):
    """One measured configuration as run_configuration returns it, from hybrid ranks per question."""
    from evaluate import summarize

    semantic = semantic or hybrid
    latency = {"mean_s": mean_s, "median_s": mean_s, "max_s": mean_s * 2, "vector_query_mean_ms": query_ms, "vector_query_max_ms": query_ms}
    if embed_ms is not None:
        latency.update(embed_mean_ms=embed_ms, embed_max_ms=embed_ms)
    return {
        "name": name, "group": group, "store": store, "search": search or {"candidates": 30},
        "summary": {"semantic": summarize(semantic), "hybrid": summarize(hybrid)},
        "ranks": {"semantic": list(semantic), "hybrid": list(hybrid)},
        "rows": [{"question": f"q{i}", "semantic": s, "hybrid": h} for i, (s, h) in enumerate(zip(semantic, hybrid, strict=True), 1)],
        "latency": latency, "faiss_build_ms": 42 if store == "faiss" else None, "elapsed_s": 1.0,
    }


def study(c50, c10=None, embed_ms=None, repo_search=None):
    base = [1, 2, 9, None]
    return [
        result("baseline (chroma, 30 cand., docs, instruction, all repos)", "baseline", base, embed_ms=embed_ms, mean_s=0.05),
        result("store=faiss", "store", base, store="faiss", embed_ms=embed_ms),
        result("candidates=10", "candidates", c10 or base, search={"candidates": 10}),
        result("candidates=50", "candidates", c50, search={"candidates": 50}),
        result("repo=ushahidi", "repo", base, search=repo_search or {"candidates": 30, "repo": "ushahidi"}),
    ]


def candidates_finding(findings):
    return next(f for f in findings if f.startswith("Candidates:"))


def test_moved_questions_at_equal_mrr_are_not_called_unchanged():
    # q1 and q2 swap ranks 1 <-> 2: MRR@10 is exactly the same, two questions moved
    results = study(c50=[2, 1, 9, None])
    assert results[3]["summary"]["hybrid"]["mrr"] == results[0]["summary"]["hybrid"]["mrr"]

    text = candidates_finding(rag_ablation.write_findings(results))
    fifty = text.split("Going to 50", 1)[1]

    assert "changes nothing" not in fifty and "keeps its rank" not in fifty
    assert "Going to 50: 2 question(s) move (1 up and 1 down: q1 1->2, q2 2->1)" in text
    assert "a net MRR change of only +0.000: the moves up and down cancel out." in text


def test_small_moves_in_one_direction_are_named_with_their_ranks():
    # The 2026-10-21 pattern: three questions slip at ranks 7-10, MRR -0.004
    base = [1] * 30 + [9, 9, 7]
    results = [result("baseline", "baseline", base), result("candidates=10", "candidates", base, search={"candidates": 10}),
               result("candidates=50", "candidates", [1] * 30 + [10, None, 8], search={"candidates": 50})]

    text = candidates_finding(rag_ablation.write_findings(results))

    assert "Going to 50: 3 question(s) move (3 down: q31 9->10, q32 9->-, q33 7->8)" in text
    assert "every move is at rank 7 or lower" in text and "changes nothing" not in text
    assert "Ten candidates: every question keeps its rank." in text


def test_unchanged_ranks_are_the_only_case_called_unchanged():
    text = candidates_finding(rag_ablation.write_findings(study(c50=[1, 2, 9, None])))

    assert "Going to 50: every question keeps its rank" in text


def test_latency_claims_come_from_measured_timings():
    without = next(f for f in rag_ablation.write_findings(study(c50=[1, 2, 9, None])) if f.startswith("FAISS"))
    assert "dominated" not in without and "embedding the question" not in without
    assert "End-to-end 0.05 s (Chroma) vs 0.06 s (FAISS) per question." in without

    measured = next(f for f in rag_ablation.write_findings(study(c50=[1, 2, 9, None], embed_ms=40.0)) if f.startswith("FAISS"))
    assert "embedding the question takes 40 ms of the 50 ms (80%) and the vector query 5 ms" in measured


def test_service_setting_is_labelled_and_matched_to_its_row(monkeypatch):
    import retrieval

    monkeypatch.setattr(config, "VECTOR_STORE", "chroma")
    monkeypatch.setattr(config, "DEFAULT_REPO", "ushahidi")
    monkeypatch.setattr(retrieval, "CANDIDATES", 30)

    last = rag_ablation.write_findings(study(c50=[1, 2, 9, None]))[-1]
    assert "set in config.py / retrieval.py, not chosen by this script" in last and "'repo=ushahidi' row" in last
    assert "production setting" not in last

    other = rag_ablation.write_findings(study(c50=[1, 2, 9, None], repo_search={"candidates": 30, "repo": "self"}))[-1]
    assert "is not among the measured configurations" in other


def test_rerender_from_json_rewrites_findings_and_markdown_only(tmp_path):
    retriever = FakeRetriever()
    results = rag_ablation.run_ablation(retriever, QUESTIONS, rag_ablation.default_configurations(), progress=lambda *_: None)
    saved = tmp_path / "rag-ablation-2026-10-21.json"
    saved.write_text(json.dumps({"when": "2026-10-21 21:39", "questions": 2, "k": 10,
                                 "collection": {"chunks": 2, "repos": {"ushahidi": {"chunks": 2, "commit": "78f81b4b"}}},
                                 "embedding_model": "BAAI/bge-base-en-v1.5", "configurations": results,
                                 "findings": ["Going to 50 changes nothing: stale wording"]}, indent=2))

    findings = rag_ablation.main(["--from-json", str(saved)])

    data = json.loads(saved.read_text())
    assert data["findings"] == findings and "stale wording" not in json.dumps(data["findings"])
    assert data["configurations"] == json.loads(json.dumps(results)) and data["findings_rerendered"]
    text = saved.with_suffix(".md").read_text()
    assert text.startswith("# RAG retrieval ablation — 2026-10-21 21:39")
    assert "Findings re-rendered on" in text and "the measurements are those of the run above" in text
    assert "| 1 | 1 | 1 | 3 | 1 | 1 | 1 | 1 | Where is the EntityExists contract defined? |" in text


def test_the_published_ablation_names_the_questions_that_moved(tmp_path):
    """reports/rag-ablation-2026-10-21.json: candidates=50 moved q18, q24, q26 at ~equal MRR."""
    import shutil

    source = config.PROJECT_DIR / "reports" / "rag-ablation-2026-10-21.json"
    if not source.exists():
        pytest.skip("reports/rag-ablation-2026-10-21.json is not available here (e.g. inside the CI image)")
    copy = tmp_path / "rag-ablation-2026-10-21.json"
    shutil.copy(source, copy)

    text = candidates_finding(rag_ablation.rerender(copy, progress=lambda *_: None))

    assert "changes nothing" not in text
    assert "q18 9->10, q24 9->-, q26 7->8" in text
