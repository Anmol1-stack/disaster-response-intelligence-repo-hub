"""tools/groq_key_status.py: header and 429 parsing, the shared-organization test, the report (never a key)."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tools"))

import groq_key_status as status  # noqa: E402

HEADERS = {"x-ratelimit-limit-requests": "1000", "x-ratelimit-remaining-requests": "999", "x-ratelimit-reset-requests": "1m26.4s",
           "x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "7979", "x-ratelimit-reset-tokens": "157ms"}

TPD_429 = ('{"error":{"message":"Rate limit reached for model `qwen/qwen3.8-27b` in organization `org_SECRET123` service tier '
           '`on_demand` on tokens per day (TPD): Limit 500000, Used 499120, Requested 1890. Please try again in 7m12.5s. '
           'Need more tokens?","type":"tokens","code":"rate_limit_exceeded"}}')


def test_headers_are_parsed_case_insensitively():
    out = status.parse_rate_headers({k.upper(): v for k, v in HEADERS.items()})
    assert out["requests_left"] == 999 and out["requests_limit"] == 1000 and out["requests_reset"] == "1m26.4s"
    assert out["tokens_minute_left"] == 7979 and out["tokens_minute_limit"] == 8000
    assert status.parse_rate_headers({})["requests_left"] is None


def test_daily_limit_message_is_parsed_without_the_organization():
    hit = status.parse_rate_limit_error(TPD_429)
    assert hit == {"kind": "TPD", "what": "tokens per day", "limit": 500000, "used": 499120, "requested": 1890, "try_again_in": "7m12.5s"}
    assert "org_" not in str(hit)
    assert status.parse_rate_limit_error("something else") is None


def test_probe_reports_ok_rate_limited_rejected_and_network_errors():
    ok = status.probe_key(1, "gsk_SECRET", "m", send=lambda k, m: (200, HEADERS, {"usage": {"total_tokens": 18}}))
    assert ok["status"] == "ok" and ok["requests_left"] == 999 and ok["probe_tokens"] == 18
    limited = status.probe_key(2, "gsk_SECRET", "m", send=lambda k, m: (429, {"retry-after": "432"}, TPD_429))
    assert limited["status"] == "rate limited" and limited["limit_hit"]["kind"] == "TPD"
    assert status.probe_key(3, "k", "m", send=lambda k, m: (401, {}, "invalid api key"))["status"] == "rejected"

    def boom(k, m):
        raise OSError("timed out")

    assert status.probe_key(4, "k", "m", send=boom)["status"] == "error"


def test_organization_verdict():
    assert status.organization_verdict(999, 998, 3) == "separate"     # only key 1's own second request
    assert status.organization_verdict(999, 999, 3) == "separate"     # ... with one request refilled meanwhile
    assert status.organization_verdict(999, 995, 3) == "shared"       # keys 2-4 counted against key 1 too
    assert status.organization_verdict(999, 998, 1) == "unclear"      # one other key: 1 is ambiguous
    assert status.organization_verdict(None, 998, 3) == "unknown"


def test_active_key_is_the_first_that_accepts():
    results = [{"key": 1, "status": "rate limited"}, {"key": 2, "status": "ok"}, {"key": 3, "status": "ok"}]
    assert status.active_key(results) == 2
    assert status.active_key([{"key": 1, "status": "rejected"}]) is None


def test_report_never_contains_a_key_or_the_organization(tmp_path):
    log = tmp_path / "insights.jsonl"
    log.write_text('{"provider": "groq#1"}\n{"provider": "groq#1"}\n{"provider": "groq#2"}\n{"other": 1}\n')
    results = [
        status.probe_key(1, "gsk_SECRET", "m", send=lambda k, m: (429, {}, TPD_429)),
        status.probe_key(2, "gsk_SECRET", "m", send=lambda k, m: (200, HEADERS, {"usage": {"total_tokens": 18}})),
    ]
    text = status.render("m", results, "separate", status.active_key(results), status.answered_by(log), "2026-10-28 10:00")
    assert "gsk_" not in text and "org_" not in text
    assert "| key 1 | rate limited | not reported | not reported | 499,120 of 500,000 used (exhausted) | tokens per day limit hit; try again in 7m12.5s |" in text
    assert "| key 2 | ok | 999 of 1,000 | 7,979 of 8,000 | not reported by Groq while the key works |  |" in text
    assert "**Answering new calls now:** key 2" in text and "groq#1: 2, groq#2: 1" in text
