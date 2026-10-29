"""
Investigate: an incident described in plain words ("SMS reports from Twilio
are arriving empty") turned into an incident report by a small crew of AI
agents (CrewAI), each using the hub's own tools:

    finder  -> where the data enters (search + API catalog)
    tracer  -> the code path from there (impact analysis + search)
    checker -> tests and recent history of the suspicious steps
    writer  -> a short plain-English report with fixed headings

The crew runs on the hub's LLM key chain (HubLLM wraps llm.get_llm: Groq
keys in order, reply cap, token accounting), so it respects the same
limits as Ask. A rule-based trace (trace_rules) runs first and always: it
needs no LLM, gives the page its evidence cards, is the "without AI" mode,
and is the fallback when the agents cannot run (no key, rate limit, CrewAI
not installed). CrewAI is an optional dependency: imported inside
functions only.
"""

import contextvars
import re
import time

import config
import llm
import prompts

# The repository an investigation is about. The crew's tools are plain
# functions CrewAI calls without arguments of ours, so run_investigation sets
# this for the duration of the request (a context variable: one request, one
# repository, even with several running at once) and every tool reads it.
_REPO = contextvars.ContextVar("investigate_repo", default=None)


def current_repo():
    """The repository of the running investigation (None = the default repository)."""

    return _REPO.get()

INVESTIGATE_MAX_TOKENS = 700

# ReAct loop limits per agent: the whole investigation stays around 10 LLM calls
MAX_ITER = {"finder": 4, "tracer": 4, "checker": 3, "writer": 2}

SEARCH_K = 6

REPORT_HEADINGS = ("## Likely cause", "## Where the data enters", "## The path it takes",
                   "## Tests that should catch it", "## Recent changes", "## What to check first")


# ---- the hub's tools, as plain functions (CrewAI wrappers in build_tools) ------------

def tool_search(query):
    """Semantic + identifier search over the indexed code: top results as text lines."""

    import rag_api

    results = rag_api.search_code(str(query)[:300], k=SEARCH_K, repo=current_repo())["results"]
    if not results:
        return "No code matched. Try other words (the channel, the action, the kind of data)."
    lines = []
    for r in results:
        symbol = f"{r['class']}::{r['method']}" if r.get("class") and r.get("method") else (r.get("method") or r.get("class") or r.get("type"))
        lines.append(f"- {r['file']}:{r['start_line']}-{r['end_line']} {symbol}: {r.get('summary') or 'no summary'}")
    return "\n".join(lines)


def tool_endpoints(words):
    """API endpoints whose path, controller or action share words with `words`."""

    import rag_api

    endpoints = rag_api.matching_endpoints(str(words)[:300], repo=current_repo(), limit=6)
    if not endpoints:
        return "No endpoint matched these words."
    lines = []
    for e in endpoints:
        handler = e.get("handler") or {}
        where = f" (handler {handler.get('file')}:{handler.get('start_line')}-{handler.get('end_line')})" if handler.get("file") else ""
        lines.append(f"- {e['method']} {e['path']} -> {e['controller']}::{e['action']}{where}")
    return "\n".join(lines)


def tool_impact(file, start_line=1):
    """Callers, endpoints, tests, history and risk of the code at file:start_line."""

    import rag_api

    try:
        d = rag_api.impact_of(str(file), int(start_line or 1), current_repo())
    except Exception as error:   # unknown file / line: tell the agent instead of crashing the crew
        return f"No indexed code at {file}:{start_line} ({error})."
    t = d["target"]
    name = f"{t.get('class')}::{t.get('method')}" if t.get("class") and t.get("method") else t.get("source")
    lines = [f"{name} ({t.get('source')}:{t.get('start_line')}-{t.get('end_line')}): risk {d['risk']} ({'; '.join(d['reasons'])})"]
    callers = d.get("callers") or []
    lines.append("Callers: " + (", ".join(f"{c['class']}::{c['method']} [{c['certainty']}] {c['file']}:{c['start_line']}" for c in callers[:8]) if callers else "none certain or likely"))
    if d.get("possible_callers"):
        lines.append(f"Possible callers with the same method name: {d['possible_callers']}")
    endpoints = d.get("endpoints") or []
    lines.append("Endpoints reaching it: " + (", ".join(f"{e['method']} {e['path']}" + (f" via {e['via']}" if e.get("via") else "") for e in endpoints[:6]) if endpoints else "none"))
    tests = d.get("tests") or []
    lines.append("Tests: " + (", ".join(f"{x['file']} ({x['mentions']})" for x in tests[:6]) if tests else "no test file mentions the class or requests its endpoints"))
    h = d.get("history")
    if h:
        lines.append(f"History: {h['commits']} commits, last {h['last']} by {h['last_author']}; recent: "
                     + "; ".join(f"{r['sha'][:7]} {r['date']} {r['author']}: {r['subject'][:60]}" for r in h.get("recent", [])[:3]))
    else:
        lines.append("History: none recorded")
    return "\n".join(lines)


def tool_history(file):
    """Commit count, first/last change, top contributors and recent commits of a file."""

    import rag_api

    h = rag_api.file_history(str(file), current_repo())
    if not h:
        return f"No history recorded for {file}."
    top = ", ".join(f"{n} ({c})" for n, c in h.get("top_authors", [])[:3])
    recent = "; ".join(f"{r['sha'][:7]} {r['date']} {r['author']}: {r['subject'][:70]}" for r in h.get("recent", [])[:3])
    return f"{file}: {h['commits']} commits from {h['first']} to {h['last']}, last by {h['last_author']}. Top contributors: {top}. Recent: {recent}"


# ---- rule-based trace: no LLM, always runs ---------------------------------------------

def trace_rules(incident):
    """
    The evidence a developer would gather by hand: the best-matching code,
    the endpoints that share words with the incident, and the impact of
    the top two methods. Returns {"evidence", "endpoints", "impacts",
    "intent", "evidence_level", "report"}.
    """

    import rag_api

    repo = current_repo()
    search = rag_api.search_code(incident, k=SEARCH_K, repo=repo)
    hits = search["results"]
    endpoints = rag_api.matching_endpoints(incident, repo=repo, limit=6)
    impacts = []
    for hit in [h for h in hits if h.get("method")][:2]:
        try:
            impacts.append(rag_api.impact_of(hit["file"], hit["start_line"], repo))
        except Exception:
            continue
    return {
        "evidence": hits,
        "endpoints": [{k: e.get(k) for k in ("method", "path", "controller", "action", "via", "handler")} for e in endpoints],
        "impacts": impacts,
        "intent": search.get("intent"),
        "evidence_level": (search.get("evidence") or {}).get("level"),
        "report": rules_report(incident, hits, endpoints, impacts),
    }


def rules_report(incident, hits, endpoints, impacts):
    """A templated report from the rule-based trace (the 'without AI' report)."""

    def symbol(h):
        return f"{h['class']}::{h['method']}" if h.get("class") and h.get("method") else (h.get("method") or h.get("class") or h.get("type", "code"))

    out = ["## Likely cause", "Not determined without the AI agents: the sections below list the code, tests and changes to check, in order."]
    out.append("## Where the data enters")
    out += [f"- `{h['file']}:{h['start_line']}-{h['end_line']}` {symbol(h)}: {h.get('summary') or 'no summary'}" for h in hits[:4]] or ["- No matching code found."]
    if endpoints:
        out.append("")
        out.append("Endpoints that share words with the incident: " + ", ".join(f"`{e['method']} {e['path']}`" for e in endpoints[:6]))
    out.append("## The path it takes")
    if impacts:
        for d in impacts:
            t = d["target"]
            name = f"{t.get('class')}::{t.get('method')}" if t.get("class") else t.get("source")
            callers = ", ".join(f"{c['class']}::{c['method']}" for c in (d.get("callers") or [])[:5]) or "no certain caller found"
            reach = ", ".join(f"{e['method']} {e['path']}" for e in (d.get("endpoints") or [])[:4]) or "no endpoint"
            out.append(f"- `{name}` is called by {callers}; reached from {reach}; risk {d['risk']}.")
    else:
        out.append("- No call path could be traced from the matches.")
    out.append("## Tests that should catch it")
    tests = {x["file"] for d in impacts for x in (d.get("tests") or [])}
    out += [f"- `{t}`" for t in sorted(tests)[:8]] or ["- No test file mentions the matched code or requests its endpoints."]
    out.append("## Recent changes")
    seen = set()
    for d in impacts:
        h = d.get("history")
        src = d["target"].get("source")
        if h and src not in seen:
            seen.add(src)
            last = h.get("recent", [{}])[0]
            out.append(f"- `{src}`: {h['commits']} commits, last on {h['last']} by {h['last_author']}" + (f" ({last.get('subject', '')[:70]})" if last else ""))
    if len(out) and out[-1] == "## Recent changes":
        out.append("- No history recorded for the matched files.")
    out.append("## What to check first")
    steps = []
    if hits:
        steps.append(f"Open `{hits[0]['file']}` at line {hits[0]['start_line']} and read {symbol(hits[0])}.")
    if tests:
        steps.append(f"Run `{sorted(tests)[0]}` and see whether it covers the failing case.")
    for d in impacts:
        h = d.get("history")
        if h and h.get("recent"):
            r = h["recent"][0]
            steps.append(f"Check commit {r['sha'][:7]} ({r['date']}, {r['author']}) in `{d['target'].get('source')}`: {r['subject'][:60]}.")
            break
    steps.append("Use the Impact button on each evidence card to see callers, endpoints and tests.")
    out += [f"{i}. {s}" for i, s in enumerate(steps[:5], 1)]
    return "\n".join(out)


# ---- the crew ----------------------------------------------------------------------------

def join_messages(messages):
    """CrewAI hands a chat message list; the hub's chain takes one prompt string."""

    if isinstance(messages, str):
        return messages
    parts = []
    for m in messages or []:
        role = str(m.get("role") or "user").upper()
        content = m.get("content")
        if isinstance(content, list):   # multimodal parts: keep the text ones
            content = "\n".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
        parts.append(f"[{role}]\n{content}")
    return "\n\n".join(parts)


def truncate_at_observation(text):
    """The ReAct loop expects the model to stop before 'Observation:'; cut anything it hallucinated after."""

    cut = re.search(r"\n\s*Observation\s*:", text or "")
    return text[:cut.start()].rstrip() if cut else (text or "")


def hub_llm_class():
    """HubLLM: CrewAI's BaseLLM over the hub's key chain (built here so crewai stays optional)."""

    from crewai.llms.base_llm import BaseLLM
    from pydantic import Field

    class HubLLM(BaseLLM):
        hub_model: str | None = None
        # llm's usage counter is per thread and CrewAI calls from worker threads:
        # each call's usage and model are collected here instead
        hub_calls: list = Field(default_factory=list)

        def call(self, messages, tools=None, callbacks=None, available_functions=None, from_task=None, from_agent=None, response_model=None):
            client = llm.get_llm(max_tokens=INVESTIGATE_MAX_TOKENS, model=self.hub_model)
            if client is None:
                raise RuntimeError("No LLM configured (GROQ_API_KEY / GROQ_API_KEYS).")
            llm.reset_usage()
            reply = llm.invoke_with_retry(client, join_messages(messages), attempts=3, max_wait=20, fallback=False)
            self.hub_calls.extend(llm.usage_summary()["calls"])
            return truncate_at_observation(llm.strip_reasoning(reply))

        def supports_function_calling(self):
            return False

        def supports_stop_words(self):
            return False

        def get_context_window_size(self):
            return 8000

    return HubLLM


def build_tools():
    from crewai.tools import tool

    @tool("search_code")
    def search_code(query: str) -> str:
        """Search the indexed code base by meaning or by name. Input: a short description or a class/method name. Output: up to 6 matches as 'file:start-end symbol: summary'."""
        return tool_search(query)

    @tool("find_endpoints")
    def find_endpoints(words: str) -> str:
        """Find API endpoints (method, path, controller::action, handler file) whose path, controller or action share words with the input."""
        return tool_endpoints(words)

    @tool("impact_of")
    def impact_of(file: str, start_line: int = 1) -> str:
        """Callers, API endpoints, tests, git history and risk level of the code at file:start_line (use a file path and line from a search result)."""
        return tool_impact(file, start_line)

    @tool("file_history")
    def file_history(file: str) -> str:
        """Commit count, first and last change, top contributors and the three most recent commits of a repository file path."""
        return tool_history(file)

    return {"search": search_code, "endpoints": find_endpoints, "impact": impact_of, "history": file_history}


def run_crew(incident, model=None, repository="the Ushahidi platform"):
    """Run the four-agent crew; returns (report markdown, steps, per-call usage). Raises on any failure (the caller falls back)."""

    from crewai import Agent, Crew, Process, Task

    spec = prompts.INVESTIGATE_AGENTS_V1
    tools = build_tools()
    agent_tools = {"finder": [tools["search"], tools["endpoints"]], "tracer": [tools["impact"], tools["search"]],
                   "checker": [tools["impact"], tools["history"]], "writer": []}
    hub = hub_llm_class()(model=f"hub/{model or config.DEFAULT_LLM_MODEL}", hub_model=model)
    agents, tasks = {}, []
    for key in ("finder", "tracer", "checker", "writer"):
        s = spec[key]
        agents[key] = Agent(role=s["role"], goal=s["goal"].format(repository=repository), backstory=s["backstory"], tools=agent_tools[key],
                            llm=hub, verbose=False, max_iter=MAX_ITER[key], allow_delegation=False)
        tasks.append(Task(description=s["task"].format(incident=incident), expected_output=s["expected"], agent=agents[key],
                          context=list(tasks)))
    crew = Crew(agents=list(agents.values()), tasks=tasks, process=Process.sequential, verbose=False)
    out = crew.kickoff()
    steps = [{"agent": key, "role": spec[key]["role"], "output": str(t.output.raw if t.output else "")} for key, t in zip(spec, tasks, strict=True)]
    return str(out.raw), steps, list(hub.hub_calls)


def run_investigation(incident, model=None, use_ai=True, repo=None):
    """
    The Investigate tab's whole job. Always: the rule-based trace (evidence
    cards, endpoints, impacts, templated report). With use_ai: the crew's
    report and per-agent steps replace the templated report; if the crew
    cannot run, the rules report stays and "warning" says why. `repo`: the
    repository to investigate (None = the default one).
    """

    token = _REPO.set(repo or None)
    try:
        return _run_investigation(incident, model, use_ai, repo)
    finally:
        _REPO.reset(token)


def _run_investigation(incident, model, use_ai, repo):
    import rag_api

    started = time.perf_counter()
    rules = trace_rules(incident)
    calls = []
    effective = rag_api.effective_repo(repo) or config.DEFAULT_REPO
    result = {
        "incident": incident,
        "repo": effective,
        "mode": "rules",
        "report": rules["report"],
        "steps": [],
        "evidence": rules["evidence"],
        "endpoints": rules["endpoints"],
        "intent": rules["intent"],
        "evidence_level": rules["evidence_level"],
        "warning": None,
        "prompt_version": None,
        "llm_model": None,
    }
    rules_ms = round((time.perf_counter() - started) * 1000)
    if use_ai:
        crew_started = time.perf_counter()
        try:
            report, steps, calls = run_crew(incident, model=model,
                                            repository=prompts.REPOSITORY_NAMES.get(effective, f"the {effective} repository"))
            if not any(h in report for h in REPORT_HEADINGS):
                raise RuntimeError("the writer did not produce the report headings")
            models = [c.get("model") for c in calls if c.get("model")]
            result.update(mode="agents", report=report, steps=steps, prompt_version="investigate@" + prompts.DEFAULTS["investigate"],
                          llm_model=models[-1] if models else None)
        except ImportError:
            result["warning"] = "The AI agents are not installed on this server (pip install crewai); showing the rule-based trace."
        except Exception as error:   # rate limit, no key, a tool crash inside the crew: keep the rules report
            result["warning"] = f"The AI agents could not finish ({str(error)[:160]}); showing the rule-based trace."
        result["timings"] = {"rules_ms": rules_ms, "agents_ms": round((time.perf_counter() - crew_started) * 1000)}
    else:
        result["timings"] = {"rules_ms": rules_ms, "agents_ms": 0}
    result["timings"]["total_ms"] = round((time.perf_counter() - started) * 1000)
    result["usage"] = {"calls": calls, "prompt_tokens": sum(int(c.get("prompt") or 0) for c in calls),
                       "completion_tokens": sum(int(c.get("completion") or 0) for c in calls)}
    return result
