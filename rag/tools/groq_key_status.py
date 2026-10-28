"""
Groq key status: which key is answering right now, and how much of each
key's allowance is left. Keys are named by position ("key 2"), never shown.

For each configured key (GROQ_API_KEYS, in chain order) the tool sends one
tiny request (a 5-token reply, about 20 tokens) to the default model and
reads the rate-limit numbers Groq returns with every reply:

  requests  x-ratelimit-limit/remaining-requests  per day (Groq refills
            them continuously: one every 86.4 s on a 1,000 limit)
  tokens    x-ratelimit-limit/remaining-tokens    per minute

Groq does not report the daily token allowance (TPD) in these headers; it
appears only in the 429 message once a key has used it up ("... tokens per
day (TPD): Limit L, Used U ... try again in 7m12s"), which is parsed here.

Groq applies limits per organization, not per key. A second request on
key 1 after the other keys' requests shows whether the keys share one
organization (and therefore one allowance): key 1's remaining requests then
fall by the other keys' requests too.

"Answering now" is the first key that accepts requests: every call starts
at key 1 and moves on only when a key is refused (llm.LLMClient). The
hub's own log (HUB_DATA_DIR/insights.jsonl) adds which key answered the
recent questions on this server.

    python tools/groq_key_status.py                          # writes reports/groq-keys-<date>.md / .json
    python tools/groq_key_status.py --model openai/gpt-oss-20b
"""

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import config  # noqa: E402

GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

REPORTS_DIR = Path(__file__).resolve().parents[2] / "reports"

# "on tokens per day (TPD): Limit 500000, Used 499120, Requested 1890. Please try again in 7m12.5s."
_LIMIT = re.compile(r"on (?P<what>[a-z ]+?) \((?P<kind>[A-Z]{3})\): Limit (?P<limit>\d+), Used (?P<used>\d+)"
                    r"(?:, Requested (?P<requested>\d+))?", re.IGNORECASE)

_WAIT = re.compile(r"try again in (?P<wait>[0-9hms.]+?)\.?(?:\s|$)", re.IGNORECASE)


def parse_rate_headers(headers):
    """The x-ratelimit-* numbers of one Groq reply (None where a header is missing)."""

    h = {str(k).lower(): v for k, v in dict(headers or {}).items()}

    def number(name):
        try:
            return int(float(h.get(name)))
        except (TypeError, ValueError):
            return None

    return {
        "requests_limit": number("x-ratelimit-limit-requests"),
        "requests_left": number("x-ratelimit-remaining-requests"),
        "requests_reset": h.get("x-ratelimit-reset-requests"),
        "tokens_minute_limit": number("x-ratelimit-limit-tokens"),
        "tokens_minute_left": number("x-ratelimit-remaining-tokens"),
        "tokens_minute_reset": h.get("x-ratelimit-reset-tokens"),
        "retry_after": h.get("retry-after"),
    }


def parse_rate_limit_error(message):
    """
    Which limit a 429 hit, with Groq's limit / used / requested numbers and
    the wait, or None. The organization id in the message is not kept.
    """

    match = _LIMIT.search(message or "")

    if not match:
        return None

    wait = _WAIT.search(message or "")

    return {
        "kind": match["kind"].upper(),
        "what": match["what"].strip(),
        "limit": int(match["limit"]),
        "used": int(match["used"]),
        "requested": int(match["requested"]) if match["requested"] else None,
        "try_again_in": wait["wait"] if wait else None,
    }


def send_tiny_request(api_key, model, timeout=30):
    """One 5-token request; returns (HTTP status, headers, body). Network errors raise."""

    body = json.dumps({"model": model, "messages": [{"role": "user", "content": "Reply with OK."}], "max_tokens": 5}).encode()
    request = urllib.request.Request(GROQ_URL, data=body, headers={
        "Authorization": f"Bearer {api_key}", "Content-Type": "application/json", "User-Agent": "drih-key-status"})

    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, dict(response.headers), json.load(response)
    except urllib.error.HTTPError as error:
        return error.code, dict(error.headers or {}), error.read().decode("utf-8", "replace")


def probe_key(position, api_key, model, send=send_tiny_request):
    """Status of one key: "ok", "rate limited", "rejected" or "error", with the parsed numbers."""

    try:
        status, headers, body = send(api_key, model)
    except Exception as error:   # DNS, timeout: report it, keep probing the other keys
        return {"key": position, "status": "error", "http": None, "note": str(error)[:120], **parse_rate_headers({})}

    result = {"key": position, "http": status, **parse_rate_headers(headers), "limit_hit": None, "note": ""}

    if status == 200:
        usage = body.get("usage") if isinstance(body, dict) else None
        result.update(status="ok", probe_tokens=(usage or {}).get("total_tokens"))
    elif status == 429:
        text = body if isinstance(body, str) else json.dumps(body)
        result.update(status="rate limited", limit_hit=parse_rate_limit_error(text))
    elif status in (401, 403):
        result.update(status="rejected", note="Groq rejected the key (revoked or mistyped)")
    else:
        result.update(status="error", note=f"HTTP {status}")

    return result


def organization_verdict(first_left, second_left, other_keys):
    """
    "shared" / "separate" / "unclear" / "unknown" from key 1's remaining
    requests before and after the other keys' probes. Separate: key 1
    drops by its own second request (1, or 0 when a request was refilled
    meanwhile). Shared: it also drops by the other keys' requests.
    """

    if first_left is None or second_left is None or other_keys < 1:
        return "unknown"

    drop = first_left - second_left

    if drop > 1:
        return "shared"

    if drop <= 0 or other_keys >= 2:
        return "separate"

    return "unclear"


def active_key(results):
    """Position of the first key that accepted a request: the key that answers new calls now."""

    for r in results:
        if r["status"] == "ok":
            return r["key"]

    return None


def answered_by(path):
    """How many logged answers each provider (groq#N / ollama:...) gave, from the hub's insights log."""

    try:
        rows = [json.loads(line) for line in Path(path).read_text(encoding="utf-8").splitlines() if line.strip()]
    except (OSError, ValueError):
        return {}

    return dict(Counter(r["provider"] for r in rows if r.get("provider")))


def fmt(left, limit):
    if left is None or limit is None:
        return "not reported"
    return f"{left:,} of {limit:,}"


def render(model, results, verdict, now_key, log_counts, when):
    """The Markdown report; contains no key and no organization id."""

    lines = [f"# Groq key status — {when}", "",
             f"Model `{model}`. One 5-token request per key (about 20 tokens each), keys in chain order.",
             f"Command: `python tools/groq_key_status.py --model {model}` (from `rag/`).", "",
             "| key | status | requests left today | tokens left this minute | daily tokens | note |",
             "|---|---|---|---|---|---|"]

    for r in results:
        hit = r.get("limit_hit")
        daily = (f"{hit['used']:,} of {hit['limit']:,} used (exhausted)" if hit and hit["kind"] == "TPD"
                 else "not reported by Groq while the key works")
        note = r.get("note") or ""
        if hit:
            note = f"{hit['what']} limit hit; try again in {hit['try_again_in'] or '?'}"
        lines.append(f"| key {r['key']} | {r['status']} | {fmt(r.get('requests_left'), r.get('requests_limit'))} | "
                     f"{fmt(r.get('tokens_minute_left'), r.get('tokens_minute_limit'))} | {daily} | {note} |")

    lines += ["", f"**Answering new calls now:** {'key ' + str(now_key) if now_key else 'no key (all refused)'} "
                  "(every call starts at key 1 and moves on only when a key is refused).",
              "", f"**Shared Groq organization:** {verdict} "
                  "(Groq limits apply per organization; keys of one organization share one allowance).",
              "", "**Answered by, in this server's log:** "
                  + (", ".join(f"{p}: {n}" for p, n in sorted(log_counts.items())) if log_counts else "no answers logged"), ""]

    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--model", default=config.GROQ_MODEL)
    parser.add_argument("--no-report", action="store_true", help="print only, write nothing to reports/")
    args = parser.parse_args()

    keys = config.groq_api_keys()
    if not keys:
        sys.exit("No Groq keys configured (GROQ_API_KEYS / GROQ_API_KEY).")

    results = [probe_key(i + 1, key, args.model) for i, key in enumerate(keys)]
    verdict = "unknown"
    if len(keys) > 1 and results[0]["status"] == "ok":
        again = probe_key(1, keys[0], args.model)
        verdict = organization_verdict(results[0].get("requests_left"), again.get("requests_left"), len(keys) - 1)

    when = datetime.now().strftime("%Y-%m-%d %H:%M")
    report = render(args.model, results, verdict, active_key(results),
                    answered_by(Path(config.HUB_DATA_DIR) / "insights.jsonl"), when)
    print(report)

    if not args.no_report:
        REPORTS_DIR.mkdir(exist_ok=True)
        stem = REPORTS_DIR / f"groq-keys-{when[:10]}"
        stem.with_suffix(".md").write_text(report, encoding="utf-8")
        stem.with_suffix(".json").write_text(json.dumps({"model": args.model, "when": when, "keys": results,
                                                         "organization": verdict}, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
