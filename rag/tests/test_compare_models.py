"""
Unit tests for tools/compare_models.py: model selection and skips, the
Hugging Face client, retrieval mapping, metrics, the comparison loop and
the report - all with fakes (no network, no LLM, no app, no waiting).

Groq models run through the REAL llm.LLMClient key chain; only
llm.make_groq_client is replaced by FakeChat, whose .invoke(prompt)
returns an object with .content like langchain's ChatGroq.
"""

import io
import json
import urllib.error

import pytest

import config
import llm
from tools import compare_models as cm


QWEN, GPT = "qwen/qwen3.8-27b", "openai/gpt-oss-20b"

QUESTIONS = [
    (1, {"question": "Where is verifyEntityLoaded declared?", "category": "A", "relevant": ["src/B.php"]}),
    (2, {"question": "Which use cases call verifyEntityLoaded?", "category": "B", "relevant": ["src/Missing.php"]}),
]


def candidate(source, start=1):
    return {
        "source": source, "namespace": "Ushahidi\\Core", "class": "C", "method": "m", "type": "method",
        "start_line": start, "end_line": start + 5, "content": f"function m() {{ /* {source} */ }}",
    }


CANDIDATES = [candidate("src/A.php"), candidate("src/B.php", 10), candidate("src/C.php", 20)]

VALID_ANSWER = json.dumps({
    "simple": "It is declared in B (SOURCE 2).", "technical": "See SOURCE 2.", "diagram_type": "mermaid", "diagram_code": "graph TD",
})


class Reply:
    def __init__(self, content):
        self.content = content


class FakeChat:
    """Stands in for langchain's ChatGroq (one per key): the reply depends on the model and the prompt type."""

    def __init__(self, model, script, calls):
        self.model, self.script, self.calls = model, script, calls

    def invoke(self, prompt):
        kind = "rerank" if "RETRIEVED RESULTS:" in prompt else "answer"
        self.calls.append((self.model, kind))
        reply = self.script[(self.model, kind)]
        if isinstance(reply, Exception):
            raise reply
        return Reply(reply)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    """No keys from .env, no real sleeping, no network, a fresh dead-key set."""
    for name in ("GROQ_API_KEYS", "GROQ_API_KEY", "OLLAMA_MODEL"):
        monkeypatch.setenv(name, "")
    monkeypatch.delenv("HF_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setattr(llm, "_DEAD_KEYS", set())
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    pauses = []
    monkeypatch.setattr(cm, "sleep", pauses.append)

    def no_network(*args, **kwargs):
        raise AssertionError("unexpected network call")

    monkeypatch.setattr(cm, "urlopen", no_network)
    return pauses


@pytest.fixture
def groq(monkeypatch):
    """Two fake Groq keys whose replies come from `script[(model, kind)]`; returns (script, calls)."""
    monkeypatch.setenv("GROQ_API_KEYS", "gsk_fake_1,gsk_fake_2")
    script, calls = {}, []
    monkeypatch.setattr(llm, "make_groq_client", lambda api_key, max_tokens=None, model=None: FakeChat(model, script, calls))
    return script, calls


def search(question):
    return [dict(c) for c in CANDIDATES]


# ---- model ids and clients --------------------------------------------------

def test_parse_hf_model_ids():
    assert cm.is_hf_model("hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale") and not cm.is_hf_model(QWEN) and not cm.is_hf_model(None)
    assert cm.parse_hf_model("hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale") == ("Qwen/Qwen2.5-Coder-7B-Instruct", "nscale")
    assert cm.parse_hf_model("hf:bigcode/starcoder2-15b") == ("bigcode/starcoder2-15b", "")

    with pytest.raises(ValueError, match="expected hf:<org>/<repo>"):
        cm.parse_hf_model("hf:starcoder2")


def test_make_client_explains_every_skip(monkeypatch):
    client, note = cm.make_client(QWEN)
    assert client is None and "no Groq key" in note and "no OLLAMA_MODEL" in note

    # Only the local model configured: a Groq id must be skipped, not run into
    # guaranteed "local model not allowed" failures
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:3b")
    client, note = cm.make_client(QWEN)
    assert client is None and note == "skipped: no Groq key (GROQ_API_KEYS/GROQ_API_KEY) for a Groq model"

    # The whole id is quoted (it contains dots; the old note was cut at the first one)
    client, note = cm.make_client("qwen/qwen3.9-27b")
    assert client is None and "'qwen/qwen3.9-27b'" in note and "not in config.LLM_MODELS" in note

    client, note = cm.make_client("hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale")
    assert client is None and "HF_TOKEN is not set" in note

    monkeypatch.setenv("HF_TOKEN", "hf_fake")
    client, note = cm.make_client("hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale")
    assert isinstance(client, cm.HFClient) and client.model == "Qwen/Qwen2.5-Coder-7B-Instruct:nscale" and "nscale" in note
    assert cm.make_client("hf:nonsense")[0] is None


def test_make_client_builds_groq_and_local_clients(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "k1,k2")
    client, note = cm.make_client(GPT)
    assert isinstance(client, llm.LLMClient) and client.model == GPT and note == "Groq, 2 key(s) in the chain"
    assert not cm.allow_local(GPT)

    monkeypatch.setattr(config, "LLM_MODELS", config.LLM_MODELS + ["ollama:llama3.2:3b"])
    client, note = cm.make_client("ollama:llama3.2:3b")
    assert client.api_keys == [] and client.ollama_model == "llama3.2:3b" and client.max_tokens == cm.LOCAL_MAX_TOKENS
    assert "local Ollama model" in note and cm.allow_local("ollama:llama3.2:3b")


# ---- Hugging Face client ---------------------------------------------------

class FakeResponse:
    def __init__(self, body):
        self.body = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


def http_error(code, body=b"busy"):
    return urllib.error.HTTPError("https://router", code, "error", {}, io.BytesIO(body))


def test_hf_client_request_shape_and_provenance(monkeypatch):
    seen = {}

    def fake_urlopen(request, timeout=None):
        seen.update(url=request.full_url, body=json.loads(request.data), auth=request.get_header("Authorization"), timeout=timeout)
        return FakeResponse({"choices": [{"message": {"content": "2, 1"}}]})

    monkeypatch.setattr(cm, "urlopen", fake_urlopen)
    client = cm.HFClient("hf:org/coder:prov", "hf_secret", max_tokens=77, endpoint="https://router/v1/chat", timeout=9)

    assert llm.invoke_with_retry(client, "rank these", attempts=2, max_wait=10, fallback=False) == "2, 1"
    assert seen["url"] == "https://router/v1/chat" and seen["auth"] == "Bearer hf_secret" and seen["timeout"] == 9
    assert seen["body"] == {
        "model": "org/coder:prov", "messages": [{"role": "user", "content": "rank these"}],
        "max_tokens": 77, "temperature": 0, "stream": False,
    }
    assert llm.last_model() == "hf:org/coder:prov" and llm.last_provider() == "hf:prov"


def test_hf_client_retries_busy_then_reports_a_rate_limit(monkeypatch, isolated):
    attempts = []

    def busy(request, timeout=None):
        attempts.append(1)
        raise http_error(429, b'{"error": "Please try again in 2s"}')

    monkeypatch.setattr(cm, "urlopen", busy)

    with pytest.raises(llm.LLMRequestError, match="after 2 attempt") as info:
        cm.HFClient("hf:org/coder", "t").complete("p", attempts=2, max_wait=20)

    assert len(attempts) == 2 and isolated == [2.5]           # one wait, from the hint (+0.5 s)
    assert llm.is_rate_limit(str(info.value))


def test_hf_client_fails_fast_on_other_errors(monkeypatch, isolated):
    def broken(request, timeout=None):
        raise http_error(500, b"internal")

    monkeypatch.setattr(cm, "urlopen", broken)

    with pytest.raises(llm.LLMRequestError, match="HTTP 500 internal"):
        cm.HFClient("hf:org/coder", "t").complete("p")

    assert isolated == []

    monkeypatch.setattr(cm, "urlopen", lambda request, timeout=None: FakeResponse({"error": "model not supported"}))

    with pytest.raises(llm.LLMRequestError, match="model not supported"):
        cm.HFClient("hf:org/coder", "t").complete("p")

    monkeypatch.setattr(cm, "urlopen", lambda request, timeout=None: FakeResponse(["not", "an", "object"]))

    with pytest.raises(llm.LLMRequestError, match="not a JSON object"):
        cm.HFClient("hf:org/coder", "t").complete("p")


# ---- retrieval ---------------------------------------------------------------

def test_api_search_maps_results_to_retriever_shape(monkeypatch):
    seen = {}
    item = {"id": "7", "repo": "ushahidi", "file": "src/Post/PostRepository.php", "start_line": 3, "end_line": 9,
            "class": "PostRepository", "method": "get", "type": "method", "score": 0.7, "content": "function get() {}"}

    def fake_urlopen(url, timeout=None):
        seen["url"] = url
        return FakeResponse({"results": [item]})

    monkeypatch.setattr(cm, "urlopen", fake_urlopen)

    hits = cm.api_search("where is a post stored?", api="http://hub:8080/", k=25, repo="ushahidi")

    assert seen["url"] == "http://hub:8080/api/search?q=where+is+a+post+stored%3F&k=25&repo=ushahidi"
    assert hits == [{
        "id": "7", "repo": "ushahidi", "source": "src/Post/PostRepository.php", "filename": "PostRepository.php",
        "namespace": "", "class": "PostRepository", "class_kind": "", "method": "get", "type": "method",
        "start_line": 3, "end_line": 9, "content": "function get() {}", "score": 0.7,
    }]
    # the prompts can be built from the mapped shape
    assert "Source: src/Post/PostRepository.php" in llm.build_rerank_prompt("q", hits)


def test_container_search_treats_all_as_every_repository(monkeypatch):
    calls = []

    class FakeRetriever:
        def search(self, question, use_llm=True, repo=None):
            calls.append((question, use_llm, repo))
            return {"hybrid": CANDIDATES}

    monkeypatch.setattr(cm.retrieval, "get_retriever", lambda: FakeRetriever())

    assert cm.container_search("q", k=2, repo="all") == CANDIDATES[:2]
    assert cm.container_search("q", k=5, repo="self") == CANDIDATES
    assert calls == [("q", False, None), ("q", False, "self")]


# ---- metrics -------------------------------------------------------------------

def test_metric_helpers():
    assert cm.percentile([100, 300, 200, None], 95) == 300
    assert cm.percentile([100, 200, 300, 400], 50) == 200          # nearest rank
    assert cm.percentile([], 95) is None and cm.mean([None]) is None
    assert cm.mean([1, 2, None, 3]) == 2
    assert cm.rate([True, False, False, True]) == 0.5 and cm.rate([]) is None
    assert cm.estimate_tokens("abcd" * 10, None, "xy") == 10
    assert cm.pct(0.756) == "76%" and cm.pct(None) == "n/a"
    assert cm.fmt_ms(950) == "950 ms" and cm.fmt_ms(1500) == "1.5 s" and cm.fmt_num(None) == "n/a"
    assert cm.cell("a | b\nc") == "a \\| b c"


def test_select_questions_and_parse_list():
    questions = [{"question": str(i)} for i in range(1, 6)]

    assert [n for n, _ in cm.select_questions([5, 2], questions)] == [5, 2]
    assert cm.parse_list(" a, ,b ,") == ["a", "b"]

    with pytest.raises(ValueError, match="question 6 does not exist"):
        cm.select_questions([6], questions)


# ---- one model on one question ----------------------------------------------

def test_run_rerank_and_answer_measure_order_json_and_citations(groq):
    script, _ = groq
    script[(QWEN, "rerank")] = "<think>B looks best</think>\n2, 1, 3"
    script[(QWEN, "answer")] = VALID_ANSWER
    client, _ = cm.make_client(QWEN)

    record, reordered = cm.run_rerank(client, "q", CANDIDATES, ["src/B.php"])

    assert record["ok"] and record["order"] == [2, 1, 3] and record["served_by"] == QWEN
    assert (record["hybrid_rank"], record["rank"]) == (2, 1) and record["top_result"] == "src/B.php:10"
    assert [c["source"] for c in reordered] == ["src/B.php", "src/A.php", "src/C.php"]

    answer = cm.run_answer(client, "q", CANDIDATES, ["src/B.php"])

    assert answer["ok"] and answer["json_valid"] and answer["grounded"] and answer["cites_correct_file"]
    assert answer["cited"] == [2] and answer["cited_files"] == ["src/B.php"] and answer["has_diagram"]
    assert answer["preview"] == "It is declared in B (SOURCE 2)." and answer["tokens_est"] > 0


def test_rerank_failure_keeps_the_hybrid_order(groq):
    script, _ = groq
    script[(QWEN, "rerank")] = RuntimeError("Error code: 429 - rate_limit_exceeded. Please try again in 0.01s")
    client, _ = cm.make_client(QWEN)

    record, reordered = cm.run_rerank(client, "q", CANDIDATES, ["src/B.php"])

    assert not record["ok"] and record["rate_limited"] and record["served_by"] is None
    assert record["rank"] == record["hybrid_rank"] == 2 and reordered == CANDIDATES
    assert "rate limit" in record["error"]


# ---- the comparison loop + report ---------------------------------------------

def run_two_models(groq, pause=3):
    script, calls = groq
    script.update({
        (QWEN, "rerank"): "2, 1, 3",
        (QWEN, "answer"): VALID_ANSWER,
        (GPT, "rerank"): "I cannot rank these.",                       # no usable order
        (GPT, "answer"): "The answer is in C (SOURCE 4).",            # not JSON, cites a source it never saw
    })
    results = cm.compare([QWEN, GPT, "qwen/qwen3.9-27b"], QUESTIONS, search, pause=pause, progress=lambda *a: None)
    return results, calls


def test_compare_measures_each_model_on_identical_context(groq, isolated):
    results, calls = run_two_models(groq)

    assert results["llm_calls"] == 8 and len(calls) == 8
    assert isolated == [3] * 7                                         # a pause between calls, none before the first
    assert results["skipped"] == {"qwen/qwen3.9-27b": cm.make_client("qwen/qwen3.9-27b")[1]}
    assert [q["hybrid_rank"] for q in results["questions"]] == [2, None]
    assert all("_hits" not in q for q in results["questions"])

    qwen, gpt, skipped = results["models"]

    assert qwen["rerank"]["mrr"] == pytest.approx(0.5) and qwen["rerank"]["hybrid_mrr"] == pytest.approx(0.25)
    assert qwen["answer"]["json_valid_rate"] == 1.0 and qwen["answer"]["grounded_rate"] == 1.0
    assert qwen["answer"]["correct_file_rate"] == 0.5                  # Q2's relevant file was never retrieved
    assert qwen["failures"] == 0 and qwen["served_by"] == [QWEN]

    assert gpt["rerank"]["ok"] == 0 and gpt["rerank"]["mrr"] == pytest.approx(0.25)   # hybrid order kept
    assert gpt["answer"]["json_valid_rate"] == 0.0 and gpt["answer"]["grounded_rate"] == 0.0
    assert gpt["failures"] == 2 and gpt["rate_limit_events"] == 0
    assert skipped["rerank"]["runs"] == 0 and skipped["questions"] == 0

    best, reason = cm.pick_default(results["models"])
    assert best["model"] == QWEN and "JSON validity 100%" in reason and "0 failure(s)" in reason
    assert cm.successful_calls(results) == 6


def test_report_is_derived_from_the_measurements(groq):
    results, _ = run_two_models(groq, pause=2.5)
    results.update(when="2026-10-21 23:00", json_file="reports/model-comparison-test.json", settings={
        "retrieval": "GET http://localhost:8080/api/search", "repo": "ushahidi", "candidates": 25, "answer_k": 3,
        "pause_s": 2.5, "skip_rerank": False, "skip_answer": False, "benchmark_questions": 33,
    })

    report = cm.render_markdown(results)

    assert report.startswith("# Code model comparison — 2026-10-21 23:00")
    assert "Steps: rerank + answer." in report and "2.5 s between LLM calls" in report
    assert "| `qwen/qwen3.8-27b` | qwen/qwen3.8-27b | 0.500 (0.250) | 50% |" in report
    assert "| `qwen/qwen3.9-27b` | - | skipped: unknown model id" in report
    assert "Reranking: `qwen/qwen3.8-27b` reaches the best MRR@10 of 0.500" in report
    assert "JSON contract: `qwen/qwen3.8-27b` 100%; `openai/gpt-oss-20b` 0%" in report
    assert "`openai/gpt-oss-20b` 2 failed call(s), 0 rate-limit event(s)" in report
    assert "Default recommendation: `qwen/qwen3.8-27b`" in report
    assert "a full 33-question run needs up to ~" in report
    assert "the other 31 of the 33 benchmark questions" in report and "each question costs 2 LLM call(s)" in report
    assert "27 benchmark" not in report and "over 6 calls" not in report
    assert "`Namespace:` lines are empty" in report
    assert "### Q1 (A): Where is verifyEntityLoaded declared?" in report
    assert "- `qwen/qwen3.8-27b`: It is declared in B (SOURCE 2)." in report
    assert "reply held no usable order (kept hybrid order)" in report


def test_findings_for_one_model_and_for_nothing(groq):
    script, _ = groq
    script.update({(QWEN, "rerank"): "1", (QWEN, "answer"): VALID_ANSWER})
    results = cm.compare([QWEN], QUESTIONS[:1], search, pause=0, progress=lambda *a: None)

    findings = " ".join(cm.write_findings(results["models"], {}, QUESTIONS[:1], pause=0))

    assert "weakest reranker" not in findings and "slower" not in findings
    assert "Speed: `qwen/qwen3.8-27b` answers in" in findings
    assert "No call failed and no rate limit was hit with the 0-second pause" in findings
    assert cm.write_findings([], {"x": "skipped: y"}, []) == [
        "No model produced a measurement in this run; see the skipped list for the reasons."
    ]


def test_questions_without_candidates_are_not_sent_to_the_model(groq):
    _, calls = groq
    results = cm.compare([QWEN], QUESTIONS, lambda q: [], pause=0, progress=lambda *a: None)

    assert calls == [] and results["llm_calls"] == 0
    assert results["rows"] == [{"model": QWEN, "number": 1, "rerank": None, "answer": None},
                               {"model": QWEN, "number": 2, "rerank": None, "answer": None}]


# ---- main ---------------------------------------------------------------------------

def test_main_without_any_key_explains_and_writes_nothing(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(cm, "REPORTS_DIR", tmp_path)

    assert cm.main(["--questions", "1", "--models", QWEN]) == 0

    out = capsys.readouterr().out
    assert "nothing to compare, no report written" in out and "no Groq key" in out
    assert list(tmp_path.iterdir()) == []


def test_main_rejects_bad_arguments(capsys):
    for argv in (["--skip-rerank", "--skip-answer"], ["--candidates", "40"], ["--pause", "-1"], ["--models", " , "]):
        with pytest.raises(SystemExit) as info:
            cm.main(argv)
        assert info.value.code == 2

    assert cm.main(["--questions", "99"]) == 2 and "question 99 does not exist (1..33)" in capsys.readouterr().out
    assert cm.main(["--questions", "x"]) == 2


def test_main_stops_when_the_app_is_down(groq, monkeypatch, tmp_path, capsys):
    def down(url, timeout=None):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(cm, "urlopen", down)
    monkeypatch.setattr(cm, "REPORTS_DIR", tmp_path)

    assert cm.main(["--questions", "1", "--models", QWEN]) == 1
    assert "did not answer /api/search" in capsys.readouterr().out
    assert list(tmp_path.iterdir()) == []


def api_with(candidates):
    def fake_urlopen(url, timeout=None):
        return FakeResponse({"results": [{**c, "file": c["source"]} for c in candidates]})
    return fake_urlopen


def test_main_writes_markdown_and_json(groq, monkeypatch, tmp_path, capsys):
    script, calls = groq
    script.update({(QWEN, "rerank"): "3, 1", (QWEN, "answer"): VALID_ANSWER})
    monkeypatch.setattr(cm, "urlopen", api_with(CANDIDATES))

    assert cm.main(["--questions", "3", "--models", QWEN, "--pause", "0", "--output", str(tmp_path / "cmp.v1")]) == 0

    data = json.loads((tmp_path / "cmp.v1.json").read_text())
    report = (tmp_path / "cmp.v1.md").read_text()

    assert data["settings"]["benchmark_questions"] == 33 and data["settings"]["models_requested"] == [QWEN]
    assert data["llm_calls"] == 2 and data["questions"][0]["number"] == 3
    assert data["json_file"] == str(tmp_path / "cmp.v1.json")
    assert report.startswith("# Code model comparison") and "Report written to" in capsys.readouterr().out
    assert calls == [(QWEN, "rerank"), (QWEN, "answer")]


def test_main_writes_no_report_when_every_call_failed(groq, monkeypatch, tmp_path, capsys):
    script, _ = groq
    script.update({(QWEN, "rerank"): RuntimeError("Error code: 500 - upstream"), (QWEN, "answer"): RuntimeError("Error code: 500 - upstream")})
    monkeypatch.setattr(cm, "urlopen", api_with(CANDIDATES))

    assert cm.main(["--questions", "1", "--models", QWEN, "--pause", "0", "--output", str(tmp_path / "cmp")]) == 1

    out = capsys.readouterr().out
    assert "No LLM call succeeded (2 attempted); no report written." in out and "Groq request failed" in out
    assert list(tmp_path.iterdir()) == []


def test_report_paths(tmp_path):
    import datetime

    now = datetime.datetime(2026, 10, 21, 23, 5)

    assert cm.report_paths(None, now) == (cm.REPORTS_DIR / "model-comparison-2026-10-21.md", cm.REPORTS_DIR / "model-comparison-2026-10-21.json")
    assert cm.report_paths(str(tmp_path / "x.md"), now) == (tmp_path / "x.md", tmp_path / "x.json")
    assert cm.report_paths(str(tmp_path / "run.qwen3.8"), now) == (tmp_path / "run.qwen3.8.md", tmp_path / "run.qwen3.8.json")


def test_default_models_leave_out_the_local_model(monkeypatch):
    monkeypatch.setattr(config, "LLM_MODELS", [QWEN, GPT, "ollama:llama3.2:3b"])

    assert cm.default_models() == [QWEN, GPT]


def test_api_search_rejects_a_non_object_reply(monkeypatch):
    monkeypatch.setattr(cm, "urlopen", lambda url, timeout=None: FakeResponse([1, 2]))

    with pytest.raises(ValueError, match="did not answer with a JSON object"):
        cm.api_search("q")


def test_main_in_container_retrieves_through_the_retriever(groq, monkeypatch, tmp_path):
    script, _ = groq
    script.update({(QWEN, "rerank"): "1", (QWEN, "answer"): VALID_ANSWER})
    seen = []

    class FakeRetriever:
        def search(self, question, use_llm=True, repo=None):
            seen.append((use_llm, repo))
            return {"hybrid": [dict(c) for c in CANDIDATES] * 20}

    monkeypatch.setattr(cm.retrieval, "get_retriever", lambda: FakeRetriever())

    # more than the API's 30 candidates is fine in the container
    argv = ["--in-container", "--candidates", "40", "--repo", "all", "--questions", "1", "--models", QWEN, "--pause", "0",
            "--skip-answer", "--output", str(tmp_path / "c")]
    assert cm.main(argv) == 0

    data = json.loads((tmp_path / "c.json").read_text())
    assert seen == [(False, None)] and len(data["questions"][0]["candidates"]) == 40
    assert data["settings"]["retrieval"] == "retrieval.get_retriever() (in container)"
    assert "Steps: rerank." in (tmp_path / "c.md").read_text() and data["rows"][0].get("answer") is None
