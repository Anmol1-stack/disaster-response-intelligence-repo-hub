"""
Compare code models on the same benchmark questions (course topic:
"evaluate the capabilities of different code models").

For every model and every selected question of eval/questions.json the
tool runs the two LLM steps of the pipeline on IDENTICAL retrieved
context and measures them:

  rerank  - the 25 hybrid candidates are re-ordered by the model
            (same prompt and parsing as llm.rerank, unrolled here so the
            raw reply, the latency and the failure reason can be
            recorded); scored with evaluate.first_relevant_rank ->
            MRR@10 / Hit@1 against the hybrid baseline
  answer  - the answer prompt (generator.build_answer_prompt) over the
            top 3 HYBRID chunks (the same for every model, so answer
            quality is not mixed up with the model's own rerank; the
            app answers from the reranked order); the RAW reply is kept
            so the JSON contract can be checked with
            generator.answer_json_valid, then the parsed answer is
            checked with generator.check_citations (grounding) and
            against the question's relevant files (cites the right file)

Per model: latency mean / p95, JSON validity rate, grounding rate,
correct-file rate, rerank MRR@10 / Hit@1, answer length, failures and
rate-limit events, estimated tokens (chars / 4). Retrieval runs ONCE per
question through the running app (GET /api/search, no torch on the host)
or, with --in-container, through retrieval.get_retriever().

Model ids: anything in config.LLM_MODELS (Groq ids, "ollama:<name>"), plus
"hf:<repo_id>:<provider>" for Hugging Face inference providers through
their OpenAI-compatible router (needs HF_TOKEN; skipped with a note
otherwise), e.g. hf:codellama/CodeLlama-7b-Instruct-hf:featherless-ai or
hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale.

Usage (from rag/, with the app running on http://localhost:8080):
    python tools/compare_models.py                       # the Groq models of config.LLM_MODELS, 6 questions
    python tools/compare_models.py --models qwen/qwen3.8-27b,openai/gpt-oss-20b --questions 3,8,31
    python tools/compare_models.py --skip-answer --pause 10
    python tools/compare_models.py --in-container        # inside the phase6 image

Without any usable model (no Groq key, no OLLAMA_MODEL, no HF_TOKEN) the
script explains and exits 0; a Groq id is skipped when only OLLAMA_MODEL
is set (it never falls back to the local model here). A run in which no
call succeeded writes no report and exits 1, so an outage can never
replace a real measurement. Reports: reports/model-comparison-<date>.md + .json.
"""

import argparse
import datetime
import json
import math
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath

RAG_DIR = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(RAG_DIR))

import config  # noqa: E402
import evaluate  # noqa: E402
import generator  # noqa: E402
import llm as llm_module  # noqa: E402
import retrieval  # noqa: E402
from llm import LLMRequestError, UnknownModelError, invoke_with_retry  # noqa: E402


REPORTS_DIR = config.PROJECT_DIR / "reports"

# Six questions spanning the four benchmark categories: three the hybrid
# ranking already answers at rank 1 (3, 13, 31: answer grounding is
# measurable), two it ranks low (8 at rank 8, 21 at rank 5: room for the
# reranker to help or hurt) and one in between (27 at rank 3). Ranks
# from reports/eval/2026-10-21-2140-semantic-hybrid.json.
DEFAULT_QUESTIONS = [3, 8, 13, 21, 27, 31]

# How many hybrid candidates the reranker sees (the app's setting) and
# how many chunks the answer prompt gets (rag_api.ANSWER_CONTEXT_K)
RERANK_CANDIDATES = config.RERANK_TOP_K

ANSWER_K = 3

# Seconds between two LLM calls. One rerank prompt is ~3K tokens and one
# answer prompt up to ~3.5K; the free tier allows 8K tokens/min per key,
# so 8 s keeps a single key under the limit even before the key chain
# rotates (2026-10-21).
DEFAULT_PAUSE = 8

# Where the running app answers GET /api/search (env HUB_API overrides)
DEFAULT_API = os.environ.get("HUB_API", "http://localhost:8080")

API_TIMEOUT = 60

# GET /api/search accepts k in 1..30 (app.py); more candidates need --in-container
API_MAX_K = 30

# Hugging Face inference providers: OpenAI-compatible chat completions
HF_PREFIX = "hf:"

HF_ENDPOINT = os.environ.get("HF_ENDPOINT", "https://router.huggingface.co/v1/chat/completions")

HF_TIMEOUT = int(os.environ.get("HF_TIMEOUT", "120"))

# Reply budget for providers that need one (HF, local Ollama). 1,200 is
# Ollama's default here (llm.ollama_complete); on this CPU the 3B model
# writes ~1 token/s, so a local answer is capped lower to keep one run
# under ~7 minutes per question (2026-10-21).
HF_MAX_TOKENS = 1200

LOCAL_MAX_TOKENS = 400

# Preview of each answer kept in the JSON / Markdown detail
PREVIEW_CHARS = 220

# Ollama pull sizes quoted in the "how to add" section (ollama.com, 2026-10)
OLLAMA_CODE_MODELS = [
    ("codellama:7b-instruct", "3.8 GB", "Code Llama 7B Instruct (Meta)"),
    ("starcoder2:3b", "1.7 GB", "StarCoder2 3B (BigCode; completion model, weak at JSON instructions)"),
    ("deepseek-coder:6.7b-instruct", "3.8 GB", "DeepSeek Coder 6.7B Instruct"),
]

HF_CODE_MODELS = [
    "hf:codellama/CodeLlama-7b-Instruct-hf:featherless-ai",
    "hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale",
    "hf:deepseek-ai/deepseek-coder-6.7b-instruct:featherless-ai",
    "hf:bigcode/starcoder2-15b:featherless-ai",
]

# Swappable for tests (no network, no waiting)
urlopen = urllib.request.urlopen

sleep = time.sleep


# ============================================================
# 1. Hugging Face inference providers (OpenAI-compatible router)
# ============================================================

def is_hf_model(model):

    return str(model or "").startswith(HF_PREFIX)


def parse_hf_model(spec):
    """"hf:org/repo:provider" -> ("org/repo", "provider"); the provider may be omitted (router default)."""

    body = spec[len(HF_PREFIX):] if is_hf_model(spec) else spec

    repo_id, _, provider = body.partition(":")

    if not repo_id or "/" not in repo_id:

        raise ValueError(f"Bad Hugging Face model id {spec!r}: expected hf:<org>/<repo>[:<provider>]")

    return repo_id, provider


def post_json(url, payload, headers, timeout):
    """POST a JSON body and return the parsed JSON reply (urllib only, no SDK)."""

    request = urllib.request.Request(
        url, data=json.dumps(payload).encode("utf-8"), headers={"Content-Type": "application/json", **headers}, method="POST",
    )

    with urlopen(request, timeout=timeout) as response:

        return json.loads(response.read().decode("utf-8"))


class HFClient:
    """
    Minimal client for https://router.huggingface.co/v1/chat/completions
    with the same `complete()` contract as llm.LLMClient, so
    llm.invoke_with_retry drives it and records last_provider/last_model.
    One retry on HTTP 429/503 (the router returns a "retry-after" style
    hint in the body for some providers, otherwise 5 s).
    """

    def __init__(self, spec, token, max_tokens=HF_MAX_TOKENS, endpoint=HF_ENDPOINT, timeout=HF_TIMEOUT):

        self.spec = spec

        self.repo_id, self.provider = parse_hf_model(spec)

        self.model = f"{self.repo_id}:{self.provider}" if self.provider else self.repo_id

        self.token = token

        self.max_tokens = max_tokens

        self.endpoint = endpoint

        self.timeout = timeout

        # Non-empty so callers that test `api_keys` treat this as a remote model
        self.api_keys = ["hf"]

        self.last_provider = None

        self.last_model = None

    def complete(self, prompt, attempts=2, max_wait=20, fallback=True, local_prompt=None, local_max_tokens=None):
        """Reply text; `fallback` / `local_*` exist for llm.invoke_with_retry's call signature and are ignored."""

        attempts = max(1, int(attempts))

        payload = {
            "model": self.model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": self.max_tokens,
            "temperature": 0,
            "stream": False,
        }

        last_error = ""

        for attempt in range(1, attempts + 1):

            try:

                body = post_json(self.endpoint, payload, {"Authorization": f"Bearer {self.token}"}, self.timeout)

            except urllib.error.HTTPError as error:

                detail = ""

                try:

                    detail = error.read().decode("utf-8", errors="replace")[:300]

                except Exception:  # noqa: BLE001 - the body is only for the message

                    pass

                last_error = f"HTTP {error.code} {detail}".strip()

                if error.code not in (429, 503):

                    raise LLMRequestError(f"Hugging Face request failed for {self.spec}: {last_error}") from error

                if attempt < attempts:

                    wait = min(max_wait, (llm_module.retry_after_seconds(detail) or 5.0) + 0.5)

                    print(f"Hugging Face {self.model}: HTTP {error.code}, waiting {wait:.1f}s before retrying.")

                    sleep(wait)

                continue

            except (urllib.error.URLError, OSError, ValueError) as error:

                raise LLMRequestError(f"Hugging Face request failed for {self.spec}: {error}") from error

            if not isinstance(body, dict):

                raise LLMRequestError(f"Hugging Face reply for {self.spec} is not a JSON object")

            choices = body.get("choices") or []

            message = (choices[0].get("message") or {}) if choices and isinstance(choices[0], dict) else {}

            text = message.get("content") or ""

            if not text and body.get("error"):

                raise LLMRequestError(f"Hugging Face error for {self.spec}: {body['error']}")

            self.last_provider = f"hf:{self.provider or 'router'}"

            self.last_model = self.spec

            return text

        # Every attempt was answered with HTTP 429/503 (the text keeps the
        # status code, so llm.is_rate_limit counts a 429 as a rate limit)
        raise LLMRequestError(f"Hugging Face request failed for {self.spec} after {attempts} attempt(s): {last_error}")


# ============================================================
# 2. Clients per model id
# ============================================================

def make_client(model, max_tokens=None):
    """
    (client, note): the client that answers for `model`, or None with a
    one-line reason it is skipped (no HF_TOKEN, unknown id, nothing
    configured). Never raises for a bad id, so one typo does not stop
    the whole comparison.
    """

    if is_hf_model(model):

        token = os.environ.get("HF_TOKEN", "").strip()

        if not token:

            return None, "skipped: HF_TOKEN is not set (Hugging Face inference providers need a token)"

        try:

            return HFClient(model, token, max_tokens=max_tokens or HF_MAX_TOKENS), f"Hugging Face router, provider {parse_hf_model(model)[1] or 'auto'}"

        except ValueError as error:

            return None, f"skipped: {error}"

    local = llm_module.is_local_model(model)

    if local:

        max_tokens = max_tokens or LOCAL_MAX_TOKENS

    try:

        client = llm_module.get_llm(max_tokens=max_tokens, model=model)

    except UnknownModelError:

        # The id itself contains dots ("qwen/qwen3.8-27b"), so the message is not cut at a "."
        return None, f"skipped: unknown model id {model!r} (not in config.LLM_MODELS: {', '.join(config.LLM_MODELS)})"

    if client is None:

        return None, "skipped: no Groq key (GROQ_API_KEYS/GROQ_API_KEY) and no OLLAMA_MODEL configured"

    if local:

        return client, f"local Ollama model, CPU inference, reply capped at {max_tokens} tokens"

    # get_llm returns a key-less client when only OLLAMA_MODEL is set; a Groq
    # id must not fall back to the local model here (fallback=False), so
    # every call would fail and the report would blame the model
    if not getattr(client, "api_keys", None):

        return None, "skipped: no Groq key (GROQ_API_KEYS/GROQ_API_KEY) for a Groq model"

    return client, f"Groq, {len(client.api_keys)} key(s) in the chain"


def allow_local(model):
    """Only an explicitly chosen "ollama:<name>" id may answer from the slow local model."""

    return llm_module.is_local_model(model)


# ============================================================
# 3. Retrieval (once per question)
# ============================================================

def chunk_from_api(item):
    """
    A result dict in the shape retrieval.Retriever returns, from one item
    of GET /api/search (which names the path "file" and omits the
    namespace). The rerank and answer prompts read source / namespace /
    class / method / type / content / start_line / end_line.
    """

    source = item.get("source") or item.get("file") or ""

    return {
        "id": item.get("id"),
        "repo": item.get("repo"),
        "source": source,
        "filename": PurePosixPath(source).name,
        "namespace": item.get("namespace") or "",
        "class": item.get("class") or "",
        "class_kind": item.get("class_kind") or "",
        "method": item.get("method") or "",
        "type": item.get("type") or "",
        "start_line": item.get("start_line"),
        "end_line": item.get("end_line"),
        "content": item.get("content") or "",
        "score": item.get("score") or 0,
    }


def api_search(question, api=DEFAULT_API, k=RERANK_CANDIDATES, repo=None, timeout=API_TIMEOUT):
    """
    Hybrid results from the running app. URLError / OSError (app down,
    HTTP error) and ValueError (bad JSON) propagate to the caller. The API
    does not return the namespace, so those prompt lines stay empty (the
    same for every model; noted in the report).
    """

    params = {"q": question, "k": k}

    if repo:

        params["repo"] = repo

    url = f"{api.rstrip('/')}/api/search?{urllib.parse.urlencode(params)}"

    with urlopen(url, timeout=timeout) as response:

        body = json.loads(response.read().decode("utf-8"))

    if not isinstance(body, dict):

        raise ValueError(f"{url} did not answer with a JSON object")

    return [chunk_from_api(item) for item in body.get("results") or [] if isinstance(item, dict)]


def container_search(question, k=RERANK_CANDIDATES, repo=None):
    """
    Hybrid results straight from the retriever (needs chromadb + the
    embedding model: the phase6 image). "all" means every repository, as
    in the API (None for the retriever).
    """

    repo = None if str(repo or "").strip().lower() in ("", "all") else repo

    result = retrieval.get_retriever().search(question, use_llm=False, repo=repo)

    return result["hybrid"][:k]


# ============================================================
# 4. One model on one question
# ============================================================

def estimate_tokens(*texts):
    """Rough token count: 4 characters per token (Groq's usage field is not exposed by the chain)."""

    return sum(len(t or "") // 4 for t in texts)


def failure_record(error, started, prompt):

    message = str(error)

    return {
        "ok": False,
        "error": message[:300],
        "rate_limited": llm_module.is_rate_limit(message),
        "latency_ms": round((time.perf_counter() - started) * 1000),
        "tokens_est": estimate_tokens(prompt),
        "served_by": None,
    }


def run_rerank(client, question, candidates, relevant, local=False):
    """
    (record, reordered candidates). The record holds latency, the parsed
    order, the rank of the first relevant file before and after, and the
    failure reason if any. On failure the hybrid order is kept, as the
    app does, so the metric reflects what a user would have seen.
    """

    prompt = llm_module.build_rerank_prompt(question, candidates)

    started = time.perf_counter()

    try:

        reply = invoke_with_retry(client, prompt, attempts=2, max_wait=10, fallback=local)

    except LLMRequestError as error:

        record = failure_record(error, started, prompt)

        # The hybrid order is kept, so both ranks are the hybrid rank
        record["hybrid_rank"] = record["rank"] = evaluate.first_relevant_rank(candidates, relevant)

        return record, candidates

    latency_ms = round((time.perf_counter() - started) * 1000)

    order = llm_module.parse_rerank_order(reply)

    reordered = retrieval.apply_llm_order(candidates, order) if order else candidates

    record = {
        "ok": bool(order),
        "error": None if order else "reply held no usable order (kept hybrid order)",
        "rate_limited": False,
        "latency_ms": latency_ms,
        "tokens_est": estimate_tokens(prompt, reply),
        "served_by": llm_module.last_model(),
        "order": order[:10],
        "hybrid_rank": evaluate.first_relevant_rank(candidates, relevant),
        "rank": evaluate.first_relevant_rank(reordered, relevant),
        "top_result": f"{reordered[0]['source']}:{reordered[0].get('start_line')}" if reordered else None,
    }

    return record, reordered


def run_answer(client, question, shown, relevant, local=False):
    """
    Answer record: latency, JSON validity of the RAW reply, citation
    check against the shown chunks, whether a cited file is one of the
    question's relevant files, answer length, token estimate.
    """

    prompt = generator.build_answer_prompt(question, shown)

    started = time.perf_counter()

    try:

        reply = invoke_with_retry(client, prompt, attempts=2, max_wait=20, fallback=local)

    except LLMRequestError as error:

        return failure_record(error, started, prompt)

    latency_ms = round((time.perf_counter() - started) * 1000)

    answer = generator.parse_answer(reply)

    citations = generator.check_citations(answer, shown)

    relevant = set(relevant)

    return {
        "ok": True,
        "error": None,
        "rate_limited": False,
        "latency_ms": latency_ms,
        "tokens_est": estimate_tokens(prompt, reply),
        "served_by": llm_module.last_model(),
        "json_valid": generator.answer_json_valid(reply),
        "grounded": citations["grounded"],
        "cited": citations["cited"],
        "invalid_citations": citations["invalid"],
        "cited_files": citations["cited_files"],
        "cites_correct_file": any(f in relevant for f in citations["cited_files"]),
        "has_diagram": bool(answer.get("diagram_code")),
        "length": len(answer.get("simple") or "") + len(answer.get("technical") or ""),
        "preview": (answer.get("simple") or "")[:PREVIEW_CHARS],
    }


# ============================================================
# 5. Metrics
# ============================================================

def percentile(values, p):
    """Nearest-rank percentile (p in 0..100) of a non-empty list; None when empty."""

    values = sorted(v for v in values if v is not None)

    if not values:

        return None

    index = max(0, math.ceil(p / 100 * len(values)) - 1)

    return values[index]


def mean(values):

    values = [v for v in values if v is not None]

    return (sum(values) / len(values)) if values else None


def rate(flags):
    """Share (0..1) of true flags, or None when the list is empty."""

    flags = list(flags)

    return (sum(1 for f in flags if f) / len(flags)) if flags else None


def summarize_model(model, note, rows):
    """Aggregate the per-question records of one model into the comparison row."""

    reranks = [r["rerank"] for r in rows if r.get("rerank")]

    answers = [r["answer"] for r in rows if r.get("answer")]

    ok_reranks = [r for r in reranks if r["ok"]]

    ok_answers = [a for a in answers if a["ok"]]

    rerank_ranks = [r.get("rank") for r in reranks]

    hybrid_ranks = [r.get("hybrid_rank", r.get("rank")) for r in reranks]

    served = sorted({x["served_by"] for x in reranks + answers if x.get("served_by")})

    return {
        "model": model,
        "note": note,
        "questions": len(rows),
        "served_by": served,
        "rerank": {
            "runs": len(reranks),
            "ok": len(ok_reranks),
            "latency_mean_ms": mean([r["latency_ms"] for r in ok_reranks]),
            "latency_p95_ms": percentile([r["latency_ms"] for r in ok_reranks], 95),
            **evaluate.summarize(rerank_ranks),
            "hybrid_mrr": evaluate.summarize(hybrid_ranks)["mrr"],
            "hybrid_hit@1": evaluate.summarize(hybrid_ranks)["hit@1"],
            "ranks": rerank_ranks,
        },
        "answer": {
            "runs": len(answers),
            "ok": len(ok_answers),
            "latency_mean_ms": mean([a["latency_ms"] for a in ok_answers]),
            "latency_p95_ms": percentile([a["latency_ms"] for a in ok_answers], 95),
            "json_valid_rate": rate(a["json_valid"] for a in ok_answers),
            "grounded_rate": rate(a["grounded"] for a in ok_answers),
            "correct_file_rate": rate(a["cites_correct_file"] for a in ok_answers),
            "diagram_rate": rate(a["has_diagram"] for a in ok_answers),
            "mean_length": mean([a["length"] for a in ok_answers]),
        },
        "failures": sum(1 for x in reranks + answers if not x["ok"]),
        "rate_limit_events": sum(1 for x in reranks + answers if x.get("rate_limited")),
        "tokens_est": sum(x.get("tokens_est") or 0 for x in reranks + answers),
    }


def pick_default(summaries):
    """
    The model to default to: among those that ran without failure, the
    highest JSON validity, then grounding, then rerank MRR, then the
    lowest answer latency. Returns (summary, reason) or (None, reason).
    """

    ran = [s for s in summaries if s["rerank"]["runs"] + s["answer"]["runs"] > 0]

    if not ran:

        return None, "no model produced a measurement"

    clean = [s for s in ran if s["failures"] == 0] or ran

    def key(s):

        answer = s["answer"]

        return (
            -(answer["json_valid_rate"] or 0),
            -(answer["grounded_rate"] or 0),
            -(s["rerank"]["mrr"] or 0),
            answer["latency_mean_ms"] or s["rerank"]["latency_mean_ms"] or float("inf"),
        )

    best = sorted(clean, key=key)[0]

    answer = best["answer"]

    parts = []

    if answer["runs"]:

        parts.append(f"JSON validity {pct(answer['json_valid_rate'])}, grounded {pct(answer['grounded_rate'])}")

    if best["rerank"]["runs"]:

        parts.append(f"rerank MRR@10 {best['rerank']['mrr']:.3f}")

    if answer["latency_mean_ms"]:

        parts.append(f"mean answer latency {fmt_ms(answer['latency_mean_ms'])}")

    parts.append(f"{best['failures']} failure(s)")

    return best, ", ".join(parts)


# ============================================================
# 6. Report
# ============================================================

def pct(value):

    return "n/a" if value is None else f"{100 * value:.0f}%"


def fmt_ms(value):

    return "n/a" if value is None else (f"{value / 1000:.1f} s" if value >= 1000 else f"{value:.0f} ms")


def fmt_num(value, digits=3):

    return "n/a" if value is None else f"{value:.{digits}f}"


def write_findings(summaries, skipped, questions, pause=DEFAULT_PAUSE, benchmark_size=None):
    """
    5-10 sentences derived from the measured numbers (never from
    assumptions): reranking against the hybrid baseline, the JSON
    contract, grounding, speed, failures, estimated cost (extrapolated
    to the `benchmark_size` questions of the full benchmark) and the
    model to default to.
    """

    ran = [s for s in summaries if s["rerank"]["runs"] + s["answer"]["runs"] > 0]

    lines = []

    if not ran:

        lines.append("No model produced a measurement in this run; see the skipped list for the reasons.")

        return lines

    with_rerank = [s for s in ran if s["rerank"]["runs"]]

    if with_rerank:

        best = max(with_rerank, key=lambda s: s["rerank"]["mrr"])

        worst = min(with_rerank, key=lambda s: s["rerank"]["mrr"])

        base = best["rerank"]["hybrid_mrr"]

        text = (
            f"Reranking: `{best['model']}` reaches the best MRR@10 of {best['rerank']['mrr']:.3f} "
            f"(Hit@1 {best['rerank']['hit@1']:.0f}%) against the hybrid baseline of {base:.3f} on these {len(questions)} questions "
            f"({best['rerank']['mrr'] - base:+.3f})"
        )

        if worst is not best:

            text += f"; the weakest reranker is `{worst['model']}` at {worst['rerank']['mrr']:.3f} ({worst['rerank']['mrr'] - base:+.3f} vs hybrid)"

        lines.append(text + ".")

        hurt = [s["model"] for s in with_rerank if s["rerank"]["mrr"] < s["rerank"]["hybrid_mrr"] - 1e-9]

        if hurt:

            lines.append(
                f"{len(hurt)} model(s) rank the candidates worse than the hybrid score alone ({', '.join('`' + m + '`' for m in hurt)}), "
                "so switching the reranker to them would lower retrieval accuracy."
            )

    with_answer = [s for s in ran if s["answer"]["ok"]]

    if with_answer:

        by_json = sorted(with_answer, key=lambda s: -(s["answer"]["json_valid_rate"] or 0))

        lines.append(
            "JSON contract: "
            + "; ".join(f"`{s['model']}` {pct(s['answer']['json_valid_rate'])}" for s in by_json)
            + ". An invalid reply is still shown (parse_answer falls back to raw text) but loses the technical section and the diagram."
        )

        by_ground = sorted(with_answer, key=lambda s: -(s["answer"]["grounded_rate"] or 0))

        lines.append(
            "Grounding: "
            + "; ".join(
                f"`{s['model']}` cites only shown sources in {pct(s['answer']['grounded_rate'])} of answers and a correct file in "
                f"{pct(s['answer']['correct_file_rate'])}"
                for s in by_ground
            )
            + "."
        )

        fastest = min(with_answer, key=lambda s: s["answer"]["latency_mean_ms"] or float("inf"))

        slowest = max(with_answer, key=lambda s: s["answer"]["latency_mean_ms"] or 0)

        text = (
            f"Speed: `{fastest['model']}` answers in {fmt_ms(fastest['answer']['latency_mean_ms'])} on average "
            f"(p95 {fmt_ms(fastest['answer']['latency_p95_ms'])})"
        )

        if slowest is not fastest:

            ratio = (slowest["answer"]["latency_mean_ms"] or 0) / max(fastest["answer"]["latency_mean_ms"] or 1, 1)

            text += (
                f"; `{slowest['model']}` needs {fmt_ms(slowest['answer']['latency_mean_ms'])} "
                f"(p95 {fmt_ms(slowest['answer']['latency_p95_ms'])}), {ratio:.1f}x slower"
            )

        lines.append(text + ".")

        longest = max(with_answer, key=lambda s: s["answer"]["mean_length"] or 0)

        shortest = min(with_answer, key=lambda s: s["answer"]["mean_length"] or float("inf"))

        if longest is shortest:

            lines.append(f"Answer length: `{longest['model']}` writes {longest['answer']['mean_length']:.0f} chars on average.")

        else:

            lines.append(
                f"Answer length: `{longest['model']}` writes the longest answers ({longest['answer']['mean_length']:.0f} chars on average), "
                f"`{shortest['model']}` the shortest ({shortest['answer']['mean_length']:.0f})."
            )

    failing = [s for s in ran if s["failures"]]

    if failing:

        lines.append(
            "Failures: "
            + "; ".join(f"`{s['model']}` {s['failures']} failed call(s), {s['rate_limit_events']} rate-limit event(s)" for s in failing)
            + ". A failed rerank keeps the hybrid order; a failed answer shows search results only."
        )

    else:

        lines.append(f"No call failed and no rate limit was hit with the {pause:g}-second pause between calls.")

    cost = sorted(ran, key=lambda s: s["tokens_est"])

    text = "Cost (estimated tokens, chars / 4, prompt + reply): " + ", ".join(
        f"`{s['model']}` ~{s['tokens_est']:,} (~{s['tokens_est'] // max(s['questions'], 1):,} per question)" for s in cost
    )

    if benchmark_size:

        per_question = max(s["tokens_est"] // max(s["questions"], 1) for s in cost)

        text += (
            f". At that rate a full {benchmark_size}-question run needs up to ~{per_question * benchmark_size:,} tokens per model "
            "(the phase-6 plan budgets ~200K tokens per Groq key per day)"
        )

    lines.append(text + ".")

    best, reason = pick_default(ran)

    if best:

        lines.append(f"Default recommendation: `{best['model']}` ({reason}).")

    if skipped:

        lines.append(
            "Not run in this pass: " + "; ".join(f"`{m}` ({note})" for m, note in skipped.items()) + "."
        )

    return lines


def how_to_add_section():

    lines = [
        "## How to add Code Llama / StarCoder2 / DeepSeek Coder",
        "",
        "The pipeline selects the model per call (`llm.get_llm(model=...)`), so a code model only has to be reachable from one of three providers:",
        "",
        "1. **Local Ollama** (CPU on this VM, slow but free). Pull once, then add `ollama:<name>` to `LLM_MODELS`:",
        "",
    ]

    for name, size, label in OLLAMA_CODE_MODELS:

        lines.append(f"       ollama pull {name:<32} # {size}, {label}")

    lines += [
        "",
        "       LLM_MODELS=qwen/qwen3.8-27b,ollama:codellama:7b-instruct python tools/compare_models.py --models ollama:codellama:7b-instruct",
        "",
        "   Not done here: the VM has 5.4 GB RAM and a no-downloads rule; a 7B model needs ~5 GB and would write ~1 token/s on this CPU "
        "(llama3.2:3b measured ~85 s per answer), so a 6-question run would take over an hour.",
        "",
        "2. **Hugging Face inference providers** (hosted, pay-as-you-go or free credits). Set `HF_TOKEN` and pass `hf:<repo>:<provider>` ids; "
        "the tool talks to the OpenAI-compatible router with urllib only:",
        "",
    ]

    for spec in HF_CODE_MODELS:

        lines.append(f"       {spec}")

    lines += [
        "",
        "       HF_TOKEN=hf_... python tools/compare_models.py --models qwen/qwen3.8-27b,hf:Qwen/Qwen2.5-Coder-7B-Instruct:nscale",
        "",
        "   Provider names and availability change; check https://huggingface.co/<repo>?inference_api=true for the current list. "
        "Without `HF_TOKEN` these ids are listed as skipped, never silently dropped.",
        "",
        "3. **Groq** adds a model by id alone (`LLM_MODELS=...`); on 2026-10-21 Groq's free tier offered no Code Llama / StarCoder2 / DeepSeek Coder, "
        "which is why the defaults are the general models that answered with the project's keys.",
        "",
        "Base (completion-only) models such as `starcoder2:3b` are not instruction-tuned: expect the JSON contract to fail and the rerank "
        "line to be missing; the tool records that as a low validity rate rather than crashing.",
        "",
    ]

    return lines


def cell(text):
    """Text safe inside a Markdown table cell (error messages may hold "|" or newlines)."""

    return str(text if text is not None else "").replace("|", "\\|").replace("\n", " ")


def steps_label(settings):
    """"rerank + answer" / "rerank" / "answer": the LLM steps a run measured."""

    return " + ".join(step for step, skip in (("rerank", settings["skip_rerank"]), ("answer", settings["skip_answer"])) if not skip)


def comparison_row(s):
    """One line of the comparison table for a model summary (a skipped model shows its note)."""

    r, a = s["rerank"], s["answer"]

    if r["runs"] + a["runs"] == 0:

        return f"| `{s['model']}` | - | {cell(s['note'])} | | | | | | | | | |"

    cells = [
        f"`{s['model']}`",
        ", ".join(s["served_by"]) or "-",
        f"{fmt_num(r['mrr'])} ({fmt_num(r['hybrid_mrr'])})" if r["runs"] else "-",
        f"{r['hit@1']:.0f}%" if r["runs"] else "-",
        f"{fmt_ms(r['latency_mean_ms'])} / {fmt_ms(r['latency_p95_ms'])}",
        f"{fmt_ms(a['latency_mean_ms'])} / {fmt_ms(a['latency_p95_ms'])}",
        pct(a["json_valid_rate"]),
        pct(a["grounded_rate"]),
        pct(a["correct_file_rate"]),
        f"{a['mean_length']:.0f}" if a["mean_length"] is not None else "-",
        f"{s['failures']} / {s['rate_limit_events']}",
        f"~{s['tokens_est']:,}",
    ]

    return "| " + " | ".join(cells) + " |"


def render_markdown(results):
    """The whole Markdown report from the JSON record (same dict that is written next to it)."""

    summaries = results["models"]

    questions = results["questions"]

    settings = results["settings"]

    lines = [
        f"# Code model comparison — {results['when']}",
        "",
        f"{len(questions)} benchmark questions ({', '.join(str(q['number']) for q in questions)}) from `rag/eval/questions.json`, "
        f"retrieval via {settings['retrieval']} (repo `{settings['repo']}`), {settings['candidates']} rerank candidates, "
        f"{settings['answer_k']} answer chunks, {settings['pause_s']:g} s between LLM calls. "
        f"Steps: {steps_label(settings)}. Raw data: `{results['json_file']}`.",
        "",
        "## Comparison",
        "",
        "| model | served by | rerank MRR@10 (hybrid) | rerank Hit@1 | rerank latency mean / p95 | answer latency mean / p95 | JSON valid | grounded | cites correct file | mean answer chars | failures / rate limits | est. tokens |",
        "|---|---|---|---|---|---|---|---|---|---|---|---|",
    ]

    for s in summaries:

        lines.append(comparison_row(s))

    lines += ["", "## Findings", ""]

    findings = write_findings(
        summaries, results["skipped"], questions, pause=settings["pause_s"], benchmark_size=settings.get("benchmark_questions"),
    )

    lines += [f"{i}. {text}" for i, text in enumerate(findings, 1)]

    lines += ["", "## Per question", ""]

    for q in questions:

        lines += [
            f"### Q{q['number']} ({q['category']}): {q['question']}",
            "",
            f"Relevant files: {', '.join('`' + f + '`' for f in q['relevant'])}. "
            f"Hybrid rank of the first relevant file: {q['hybrid_rank'] or 'not in top 10'}; "
            f"{len(q['candidates'])} candidates retrieved in {q['retrieval_ms']} ms; answer chunks: "
            + ", ".join(f"`{c}`" for c in q["answer_chunks"]) + ".",
            "",
            "| model | rerank rank (hybrid) | rerank ms | answer ms | JSON | grounded | cited files | correct file | chars | note |",
            "|---|---|---|---|---|---|---|---|---|---|",
        ]

        for s in summaries:

            row = next((r for r in results["rows"] if r["model"] == s["model"] and r["number"] == q["number"]), None)

            if not row:

                continue

            r, a = row.get("rerank"), row.get("answer")

            notes = [x["error"] for x in (r, a) if x and x.get("error")]

            lines.append(
                f"| `{s['model']}` | "
                f"{(r.get('rank') or '-') if r else '-'} ({(r.get('hybrid_rank') or '-') if r else '-'}) | "
                f"{r['latency_ms'] if r else '-'} | {a['latency_ms'] if a else '-'} | "
                f"{('yes' if a.get('json_valid') else 'no') if a and a['ok'] else '-'} | "
                f"{('yes' if a.get('grounded') else 'no') if a and a['ok'] else '-'} | "
                f"{', '.join(PurePosixPath(f).name for f in a.get('cited_files', [])) or '-' if a and a['ok'] else '-'} | "
                f"{('yes' if a.get('cites_correct_file') else 'no') if a and a['ok'] else '-'} | "
                f"{a.get('length', '-') if a and a['ok'] else '-'} | {cell('; '.join(notes)[:160])} |"
            )

        previews = [(s["model"], r["answer"]["preview"]) for s in summaries for r in results["rows"]
                    if r["model"] == s["model"] and r["number"] == q["number"] and r.get("answer") and r["answer"]["ok"] and r["answer"].get("preview")]

        if previews:

            lines.append("")

            for model, preview in previews:

                lines.append(f"- `{model}`: {preview.replace(chr(10), ' ')}{'...' if len(preview) >= PREVIEW_CHARS else ''}")

        lines.append("")

    lines += how_to_add_section()

    lines += [
        "## What was and was not run",
        "",
        f"- Ran: {', '.join('`' + s['model'] + '`' for s in summaries if s['rerank']['runs'] + s['answer']['runs']) or 'nothing'} "
        f"on questions {', '.join(str(q['number']) for q in questions)}; one retrieval per question, "
        f"{'rerank' if not settings['skip_rerank'] else 'no rerank'}, {'answer' if not settings['skip_answer'] else 'no answer'}; "
        f"{results['llm_calls']} LLM calls in {results['duration_s']:.0f} s.",
    ]

    for model, note in results["skipped"].items():

        lines.append(f"- Skipped: `{model}` - {note}.")

    total = settings.get("benchmark_questions") or len(questions)

    steps = len(steps_label(settings).split(" + "))

    lines += [
        f"- Not run: the other {max(total - len(questions), 0)} of the {total} benchmark questions (`--questions 1,2,...` selects any subset; "
        f"each question costs {steps} LLM call(s) per model), Code Llama / StarCoder2 / DeepSeek Coder (see the section above), "
        "repeated runs for variance (temperature is 0, but Groq's latency varies with load, so a p95 over "
        f"{len(questions)} call(s) per model and step is indicative only).",
        "- Local models get the same JSON answer prompt as the Groq models here so the contract is comparable; in the app a local "
        "fallback gets the plain-text `local_answer` prompt instead (generator.generate_answer).",
    ]

    if settings["retrieval"].startswith("GET "):

        lines.append(
            "- Retrieval came from GET /api/search, which does not return the PHP namespace, so the rerank prompt's `Namespace:` "
            "lines are empty (identical for every model; the app's own rerank sees them filled)."
        )

    lines.append("")

    return "\n".join(lines) + "\n"


# ============================================================
# 7. Main loop
# ============================================================

def default_models():
    """
    config.LLM_MODELS without "ollama:<name>": the local CPU model takes
    minutes per reply here (6 questions x 2 steps would run for about an
    hour), so like everywhere else in the project it runs only when named.
    """

    return [m for m in config.LLM_MODELS if not llm_module.is_local_model(m)]


def parse_list(text):

    return [x.strip() for x in (text or "").split(",") if x.strip()]


def select_questions(numbers=None, questions=None):
    """[(number, item)] for the chosen 1-based question numbers (default DEFAULT_QUESTIONS)."""

    questions = questions if questions is not None else evaluate.load_questions()

    numbers = numbers or DEFAULT_QUESTIONS

    chosen = []

    for n in numbers:

        if not 1 <= n <= len(questions):

            raise ValueError(f"question {n} does not exist (1..{len(questions)})")

        chosen.append((n, questions[n - 1]))

    return chosen


def compare(models, questions, search, pause=DEFAULT_PAUSE, skip_rerank=False, skip_answer=False, candidates=RERANK_CANDIDATES,
            answer_k=ANSWER_K, progress=print, max_tokens=None):
    """
    Run the comparison and return the results record (models, rows,
    questions, skipped, llm_calls, duration_s). `search(question)` must
    return the hybrid candidates (api_search / container_search or a
    fake); `pause` seconds are slept between LLM calls through the
    module-level `sleep`.
    """

    started = time.perf_counter()

    clients, skipped = {}, {}

    for model in models:

        client, note = make_client(model, max_tokens=max_tokens)

        if client is None:

            skipped[model] = note

            progress(f"{model}: {note}")

        else:

            clients[model] = (client, note)

    question_records = []

    for number, item in questions:

        t0 = time.perf_counter()

        hits = list(search(item["question"]))[:candidates]

        question_records.append({
            "number": number,
            "question": item["question"],
            "category": item["category"],
            "relevant": item["relevant"],
            "candidates": [f"{c['source']}:{c.get('start_line')}" for c in hits],
            "answer_chunks": [f"{c['source']}:{c.get('start_line')}" for c in hits[:answer_k]],
            "hybrid_rank": evaluate.first_relevant_rank(hits, item["relevant"]),
            "retrieval_ms": round((time.perf_counter() - t0) * 1000),
            "_hits": hits,
        })

        progress(f"Q{number}: {len(hits)} candidates, hybrid rank {question_records[-1]['hybrid_rank']}")

    rows = []

    calls = 0

    for model, (client, _note) in clients.items():

        local = allow_local(model)

        for q in question_records:

            row = {"model": model, "number": q["number"]}

            hits = q["_hits"]

            if not hits:

                row["rerank"] = row["answer"] = None

                rows.append(row)

                continue

            if not skip_rerank:

                if calls:

                    sleep(pause)

                record, reordered = run_rerank(client, q["question"], hits, q["relevant"], local=local)

                calls += 1

                row["rerank"] = record

                progress(f"  {model} Q{q['number']} rerank: {'ok' if record['ok'] else record['error']} rank {record.get('rank')} "
                         f"(hybrid {record.get('hybrid_rank')}) {record['latency_ms']} ms")

            if not skip_answer:

                if calls:

                    sleep(pause)

                record = run_answer(client, q["question"], hits[:answer_k], q["relevant"], local=local)

                calls += 1

                row["answer"] = record

                progress(f"  {model} Q{q['number']} answer: {'ok' if record['ok'] else record['error']} "
                         f"json={record.get('json_valid')} grounded={record.get('grounded')} {record['latency_ms']} ms")

            rows.append(row)

    summaries = [summarize_model(model, note, [r for r in rows if r["model"] == model]) for model, (_, note) in clients.items()]

    summaries += [summarize_model(model, note, []) for model, note in skipped.items()]

    for q in question_records:

        q.pop("_hits", None)

    return {
        "models": summaries,
        "rows": rows,
        "questions": question_records,
        "skipped": skipped,
        "llm_calls": calls,
        "duration_s": round(time.perf_counter() - started, 1),
    }


def successful_calls(results):
    """Number of rerank / answer calls that returned a usable reply."""

    return sum(1 for row in results["rows"] for step in ("rerank", "answer") if row.get(step) and row[step]["ok"])


def first_errors(results):
    """{model: first error message} over the rows of a run (for the console when nothing succeeded)."""

    errors = {}

    for row in results["rows"]:

        for step in ("rerank", "answer"):

            record = row.get(step)

            if record and record.get("error") and row["model"] not in errors:

                errors[row["model"]] = f"{step}: {record['error']}"

    return errors


def report_paths(output, now):
    """
    (markdown, json) paths: --output with or without a .md/.json suffix,
    else reports/model-comparison-<date>. The suffix is appended, not
    swapped, so a dotted name ("...-qwen3.8") keeps its last part.
    """

    base = Path(output) if output else REPORTS_DIR / f"model-comparison-{now:%Y-%m-%d}"

    if base.suffix in (".md", ".json"):

        base = base.with_suffix("")

    return base.parent / f"{base.name}.md", base.parent / f"{base.name}.json"


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("--models", default=",".join(default_models()),
                        help="comma list of model ids (default: the remote models of config.LLM_MODELS; "
                             "'ollama:<name>' and 'hf:<repo>:<provider>' must be named)")

    parser.add_argument("--questions", default=",".join(str(n) for n in DEFAULT_QUESTIONS),
                        help="comma list of 1-based question numbers (default a 6-question subset spanning the categories)")

    parser.add_argument("--pause", type=float, default=DEFAULT_PAUSE, help="seconds between LLM calls (default 8)")

    parser.add_argument("--skip-rerank", action="store_true", help="do not measure reranking")

    parser.add_argument("--skip-answer", action="store_true", help="do not measure answer generation")

    parser.add_argument("--api", default=DEFAULT_API, help="base URL of the running app for retrieval (env HUB_API)")

    parser.add_argument("--in-container", action="store_true", help="retrieve through retrieval.get_retriever() instead of the API")

    parser.add_argument("--repo", default=config.DEFAULT_REPO, help="repository filter for retrieval (default config.DEFAULT_REPO)")

    parser.add_argument("--candidates", type=int, default=RERANK_CANDIDATES, help="hybrid candidates shown to the reranker")

    parser.add_argument("--output", help="report path without extension (default reports/model-comparison-<date>)")

    args = parser.parse_args(argv)

    if args.skip_rerank and args.skip_answer:

        parser.error("--skip-rerank and --skip-answer together leave nothing to measure")

    if args.pause < 0:

        parser.error("--pause must not be negative")

    if args.candidates < 1 or (args.candidates > API_MAX_K and not args.in_container):

        parser.error(f"--candidates must be between 1 and {API_MAX_K} (GET /api/search caps k), or use --in-container")

    models = parse_list(args.models)

    if not models:

        parser.error("--models is empty")

    benchmark = evaluate.load_questions()

    try:

        questions = select_questions([int(n) for n in parse_list(args.questions)], benchmark)

    except ValueError as error:

        print(f"Bad --questions: {error}")

        return 2

    # Fail early when nothing can answer, before touching the app
    usable = [m for m in models if make_client(m)[0] is not None]

    if not usable:

        print("None of the requested models can run here (no GROQ_API_KEYS/GROQ_API_KEY, OLLAMA_MODEL or HF_TOKEN for them): "
              "nothing to compare, no report written.")

        for model in models:

            print(f"  {model}: {make_client(model)[1]}")

        return 0

    if args.in_container:

        def search(question):

            return container_search(question, k=args.candidates, repo=args.repo)

        retrieval_label = "retrieval.get_retriever() (in container)"

    else:

        def search(question):

            return api_search(question, api=args.api, k=args.candidates, repo=args.repo)

        retrieval_label = f"GET {args.api}/api/search"

        try:

            search(questions[0][1]["question"])

        except (urllib.error.URLError, OSError, ValueError) as error:

            print(f"The app at {args.api} did not answer /api/search ({error}); start it or use --in-container.")

            return 1

    print(f"Comparing {len(usable)} model(s) on {len(questions)} question(s); retrieval via {retrieval_label}")

    results = compare(
        models, questions, search, pause=args.pause, skip_rerank=args.skip_rerank, skip_answer=args.skip_answer,
        candidates=args.candidates,
    )

    # A run in which no call succeeded (every key limited, the provider
    # down) measures the outage, not the models: it is reported on the
    # console only, so it can never overwrite a real report of the day
    if not successful_calls(results):

        print(f"No LLM call succeeded ({results['llm_calls']} attempted); no report written.")

        for model, error in first_errors(results).items():

            print(f"  {model}: {error}")

        return 1

    now = datetime.datetime.now()

    results["when"] = now.strftime("%Y-%m-%d %H:%M")

    results["settings"] = {
        "retrieval": retrieval_label,
        "repo": args.repo,
        "candidates": args.candidates,
        "answer_k": ANSWER_K,
        "pause_s": args.pause,
        "skip_rerank": args.skip_rerank,
        "skip_answer": args.skip_answer,
        "models_requested": models,
        "benchmark_questions": len(benchmark),
        "ushahidi_commit": config.USHAHIDI_COMMIT,
    }

    md_path, json_path = report_paths(args.output, now)

    md_path.parent.mkdir(parents=True, exist_ok=True)

    absolute = json_path.resolve()

    results["json_file"] = str(absolute.relative_to(config.PROJECT_DIR)) if absolute.is_relative_to(config.PROJECT_DIR) else str(json_path)

    json_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

    report = render_markdown(results)

    md_path.write_text(report, encoding="utf-8")

    print(report)

    print(f"Report written to {md_path} and {json_path}")

    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):

        with open(summary, "a", encoding="utf-8") as file:

            file.write(report)

    return 0


if __name__ == "__main__":

    sys.exit(main())
