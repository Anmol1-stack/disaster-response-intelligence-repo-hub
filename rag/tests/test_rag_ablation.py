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
    assert set(baseline["latency"]) == {"mean_s", "median_s", "max_s", "vector_query_mean_ms", "vector_query_max_ms"}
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
