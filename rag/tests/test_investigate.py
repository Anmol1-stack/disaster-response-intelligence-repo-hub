"""Investigate (investigate.py): rule-based trace, tool text, the crew's LLM adapter helpers, fallback behaviour."""

import pytest

import investigate


HIT = {"id": "x", "repo": "ushahidi", "file": "src/Ushahidi/DataSource/Twilio/TwilioController.php", "start_line": 27, "end_line": 83,
       "namespace": "", "class": "TwilioController", "method": "handleRequest", "type": "method", "score": 0.9, "content": "code",
       "summary": "Handles incoming SMS from Twilio."}
DOC = {**HIT, "id": "d", "file": "docs/sms.md", "class": "", "method": "SMS", "type": "doc", "summary": "About SMS."}
IMPACT = {"target": {"class": "TwilioController", "method": "handleRequest", "source": HIT["file"], "start_line": 27, "end_line": 83, "type": "method"},
          "risk": "medium", "reasons": ["reached from 1 API endpoint"],
          "callers": [{"class": "DataSourceController", "method": "handle", "certainty": "certain", "file": "src/x.php", "start_line": 5}],
          "possible_callers": 2, "endpoints": [{"method": "POST", "path": "/sms/twilio", "via": ""}],
          "tests": [{"file": "tests/Integration/twilio.feature", "mentions": "endpoint"}],
          "history": {"commits": 12, "last": "2024-03-01", "last_author": "Mh-Asmi", "first": "2019-01-01", "top_authors": [["Mh-Asmi", 9]],
                      "recent": [{"sha": "abc1234567", "date": "2024-03-01", "author": "Mh-Asmi", "subject": "fix twilio parsing"}]}}


@pytest.fixture
def hub(monkeypatch):
    import rag_api
    seen_repos = []
    monkeypatch.setattr(rag_api, "search_code", lambda q, k=6, repo=None: seen_repos.append(repo) or
                        {"results": [HIT, DOC], "intent": {"intent": "locate"}, "evidence": {"level": "moderate"}})
    monkeypatch.setattr(rag_api, "matching_endpoints", lambda q, repo=None, limit=6: [{"method": "POST", "path": "/sms/twilio", "controller": "TwilioController",
                                                                                       "action": "handleRequest", "handler": {"file": HIT["file"], "start_line": 27, "end_line": 83}}])
    rag_api.seen_repos = seen_repos
    monkeypatch.setattr(rag_api, "impact_of", lambda file, start_line, repo=None: IMPACT if file == HIT["file"] else (_ for _ in ()).throw(KeyError(file)))
    monkeypatch.setattr(rag_api, "file_history", lambda file, repo=None: IMPACT["history"] if file == HIT["file"] else None)
    return rag_api


def test_tools_return_compact_text(hub):
    assert "TwilioController::handleRequest: Handles incoming SMS from Twilio." in investigate.tool_search("twilio")
    assert "POST /sms/twilio -> TwilioController::handleRequest (handler" in investigate.tool_endpoints("twilio")
    text = investigate.tool_impact(HIT["file"], 27)
    assert "risk medium" in text and "DataSourceController::handle [certain]" in text and "twilio.feature" in text and "12 commits" in text
    assert investigate.tool_impact("nope.php", 1).startswith("No indexed code at nope.php:1")
    assert "12 commits from 2019-01-01 to 2024-03-01" in investigate.tool_history(HIT["file"])
    assert investigate.tool_history("nope.php") == "No history recorded for nope.php."


def test_rules_trace_builds_evidence_and_a_report_with_the_headings(hub):
    out = investigate.run_investigation("SMS reports from Twilio are arriving empty", use_ai=False)

    assert out["mode"] == "rules" and out["warning"] is None and out["steps"] == []
    assert [e["file"] for e in out["evidence"]] == [HIT["file"], DOC["file"]]
    assert out["endpoints"][0]["path"] == "/sms/twilio" and out["intent"] == {"intent": "locate"}
    for heading in investigate.REPORT_HEADINGS:
        assert heading in out["report"]
    assert "Open `src/Ushahidi/DataSource/Twilio/TwilioController.php` at line 27" in out["report"]
    assert "Run `tests/Integration/twilio.feature`" in out["report"] and "Check commit abc1234" in out["report"]
    assert out["timings"]["agents_ms"] == 0 and "total_ms" in out["timings"]


def test_crew_report_replaces_the_rules_report(hub, monkeypatch):
    report = "## Likely cause\nThe parser.\n## Where the data enters\n...\n## What to check first\n1. open it"
    calls = [{"model": "qwen/qwen3.8-27b", "prompt": 1500, "completion": 200}, {"model": "qwen/qwen3.8-27b", "prompt": 900, "completion": 300}]
    crews = []
    monkeypatch.setattr(investigate, "run_crew", lambda incident, model=None, repository=None: crews.append(repository) or
                        (report, [{"agent": "finder", "role": "Entry-point finder", "output": "found"}], calls))

    out = investigate.run_investigation("SMS reports from Twilio are arriving empty", use_ai=True)

    assert out["mode"] == "agents" and out["report"] == report and out["steps"][0]["agent"] == "finder"
    assert out["repo"] == "ushahidi" and crews == ["the Ushahidi crisis-mapping platform"]   # the agents are told which code base
    assert out["prompt_version"] == "investigate@v1" and out["llm_model"] == "qwen/qwen3.8-27b"
    # usage comes from the crew's own call list (the per-thread counter misses CrewAI's worker threads)
    assert out["usage"] == {"calls": calls, "prompt_tokens": 2400, "completion_tokens": 500}
    assert out["evidence"][0]["file"] == HIT["file"]            # the cards still come from the rule-based trace


@pytest.mark.parametrize("error, phrase", [
    (ImportError("No module named crewai"), "not installed"),
    (RuntimeError("rate limit"), "could not finish (rate limit)"),
])
def test_crew_failure_falls_back_to_the_rules_report(hub, monkeypatch, error, phrase):
    monkeypatch.setattr(investigate, "run_crew", lambda incident, model=None, repository=None: (_ for _ in ()).throw(error))

    out = investigate.run_investigation("SMS reports from Twilio are arriving empty", use_ai=True)

    assert out["mode"] == "rules" and phrase in out["warning"] and "## What to check first" in out["report"]


def test_a_report_without_the_headings_is_rejected(hub, monkeypatch):
    monkeypatch.setattr(investigate, "run_crew", lambda incident, model=None, repository=None: ("I give up.", [], []))
    out = investigate.run_investigation("SMS reports from Twilio are arriving empty", use_ai=True)
    assert out["mode"] == "rules" and "did not produce the report headings" in out["warning"]


def test_llm_adapter_helpers():
    messages = [{"role": "system", "content": "You are X."}, {"role": "user", "content": [{"type": "text", "text": "Go"}]}]
    assert investigate.join_messages(messages) == "[SYSTEM]\nYou are X.\n\n[USER]\nGo"
    assert investigate.join_messages("plain") == "plain"
    assert investigate.truncate_at_observation("Thought: a\nAction: search_code\nAction Input: {\"query\": \"x\"}\nObservation: made up") == \
        "Thought: a\nAction: search_code\nAction Input: {\"query\": \"x\"}"
    assert investigate.truncate_at_observation("Final Answer: done") == "Final Answer: done"


def test_prompt_registry_has_the_crew():
    import prompts
    assert prompts.DEFAULTS["investigate"] == "v1"
    assert set(prompts.INVESTIGATE_AGENTS_V1) == {"finder", "tracer", "checker", "writer"}
    for spec in prompts.INVESTIGATE_AGENTS_V1.values():
        assert {"role", "goal", "backstory", "task", "expected"} <= set(spec)
    assert "## What to check first" in prompts.INVESTIGATE_AGENTS_V1["writer"]["task"]
