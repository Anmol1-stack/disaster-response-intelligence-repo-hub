"""
Built-in observability and answer feedback (no external service: the
Langfuse / LangSmith role, kept on the server).

- record_ask(event): one entry per /api/ask - question type, evidence
  level, refusal, cache hit, provider and model, milliseconds per stage
  (retrieval, rerank, generation) and the tokens Groq reported.
- record_feedback(entry): a thumbs up / down on an answer, with what the
  hub knew about it (question type, evidence level, model, prompt).
- summary(): what the Insights page shows - counts, p50 / p95 latency per
  stage, tokens per model, refusal and cache-hit rates, feedback totals.

Events live in memory (the last MAX_EVENTS) and are appended as JSON lines
to config.HUB_DATA_DIR (insights.jsonl, feedback.jsonl), each file capped
at MAX_FILE_BYTES so a busy or abused server never fills its disk. No IP
address or token is ever stored; questions are cut to QUESTION_CHARS.
"""

import json
import threading
import time
from collections import Counter, deque
from pathlib import Path

import config

MAX_EVENTS = 1000
MAX_FILE_BYTES = 5_000_000
QUESTION_CHARS = 300

_EVENTS = deque(maxlen=MAX_EVENTS)
_FEEDBACK = deque(maxlen=MAX_EVENTS)
_LOCK = threading.Lock()
_LOADED = False


def data_dir():
    return Path(config.HUB_DATA_DIR)


def _append(name, entry):
    """Append one JSON line, unless the file reached MAX_FILE_BYTES (then memory only)."""

    try:
        folder = data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        path = folder / name
        if path.exists() and path.stat().st_size >= MAX_FILE_BYTES:
            return False
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")
        return True
    except OSError as error:
        print(f"insights: could not write {name}: {error}")
        return False


def _load():
    """Read earlier events back once, so the page survives a restart."""

    global _LOADED
    if _LOADED:
        return
    _LOADED = True
    for name, target in (("insights.jsonl", _EVENTS), ("feedback.jsonl", _FEEDBACK)):
        path = data_dir() / name
        if not path.is_file():
            continue
        try:
            for line in path.read_text(encoding="utf-8").splitlines()[-MAX_EVENTS:]:
                try:
                    target.append(json.loads(line))
                except ValueError:
                    continue
        except OSError:
            continue


def short(text, limit=QUESTION_CHARS):
    text = " ".join(str(text or "").split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def record_ask(event):
    entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **event, "question": short(event.get("question"))}
    with _LOCK:
        _load()
        _EVENTS.append(entry)
    _append("insights.jsonl", entry)
    return entry


def record_feedback(entry):
    entry = {"at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **entry,
             "question": short(entry.get("question")), "comment": short(entry.get("comment"), 500)}
    with _LOCK:
        _load()
        _FEEDBACK.append(entry)
    _append("feedback.jsonl", entry)
    return entry


def percentile(values, share):
    values = sorted(v for v in values if isinstance(v, (int, float)))
    if not values:
        return None
    return values[min(len(values) - 1, int(round(share * (len(values) - 1))))]


def summary(recent=12):
    with _LOCK:
        _load()
        events, feedback = list(_EVENTS), list(_FEEDBACK)
    answered = [e for e in events if not e.get("cached")]
    stages = {}
    for stage in ("retrieval_ms", "rerank_ms", "generation_ms", "total_ms"):
        values = [(e.get("timings") or {}).get(stage) for e in answered]
        values = [v for v in values if isinstance(v, (int, float)) and (stage != "rerank_ms" or v > 0)]
        stages[stage] = {"p50": percentile(values, 0.5), "p95": percentile(values, 0.95), "n": len(values)}
    tokens = {}
    for event in answered:
        for call in (event.get("usage") or {}).get("calls", []):
            model = call.get("model") or "?"
            bucket = tokens.setdefault(model, {"calls": 0, "prompt": 0, "completion": 0})
            bucket["calls"] += 1
            bucket["prompt"] += int(call.get("prompt") or 0)
            bucket["completion"] += int(call.get("completion") or 0)
    ratings = Counter(f.get("rating") for f in feedback)
    by_intent = {}
    for f in feedback:
        bucket = by_intent.setdefault(f.get("intent") or "?", {"up": 0, "down": 0})
        if f.get("rating") in bucket:
            bucket[f["rating"]] += 1
    total = len(events)
    return {
        "since": events[0]["at"] if events else None,
        "questions": total,
        # fresh answers only: a cached repeat made no LLM call
        "answered_by_llm": sum(1 for e in events if e.get("llm_used") and not e.get("cached")),
        "abstained": sum(1 for e in events if e.get("abstained")),
        "cached": sum(1 for e in events if e.get("cached")),
        "failed": sum(1 for e in events if not e.get("llm_used") and not e.get("abstained") and not e.get("cached")),
        "intents": dict(Counter(e.get("intent") or "?" for e in events)),
        "evidence": dict(Counter(e.get("evidence") or "?" for e in events)),
        "providers": dict(Counter(e.get("provider") or "none" for e in answered)),
        "latency": stages,
        "tokens": tokens,
        "feedback": {"up": ratings.get("up", 0), "down": ratings.get("down", 0), "by_intent": by_intent,
                     "recent": [{k: f.get(k) for k in ("at", "rating", "question", "intent", "evidence", "comment")}
                                for f in feedback[-recent:]][::-1]},
        "recent": [{k: e.get(k) for k in ("at", "question", "intent", "evidence", "abstained", "cached", "llm_used", "model")}
                   | {"total_ms": (e.get("timings") or {}).get("total_ms")} for e in events[-recent:]][::-1],
    }
