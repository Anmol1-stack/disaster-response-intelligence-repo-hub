"""
Versioned prompt registry.

Every prompt the LLM layer sends is a named, versioned template here, so
a measured change (a new rule, a schema tweak) is a new version next to
the old one instead of an in-place edit: the comparison tooling can run
"answer@v1" against "answer@v2" and the API reports which version wrote
an answer (`prompt_version`).

Templates use str.format placeholders: `{question}`, `{context}`, ...
A literal brace inside a template is doubled (`{{` / `}}`), which is how
the JSON schemas in the "answer" and "refactor" templates are written.
Field VALUES are inserted verbatim (str.format does not re-parse them),
so braces inside code or questions are safe. Fields a version does not
use are ignored, so one call can render every version of a prompt.
"""

from pathlib import PurePosixPath

import config
from sourcegraph import QUERY_COOKBOOK


# ============================================================
# 1. Templates
# ============================================================

# ---- answer (RAG Q&A) ----------------------------------------------------
# v1 is the prompt used for every measurement since 2026-10-07 (kept
# verbatim for comparability). The caller renders the SOURCE blocks with
# generator.format_sources() and passes them as {context}.

_ANSWER_HEAD = """
You are a codebase assistant for the Ushahidi PHP repository.

Answer the user's question using ONLY the provided repository context.

USER QUESTION:
{question}
"""

_ANSWER_TAIL = """
INSTRUCTIONS:
1. Answer the question directly using ONLY evidence from the provided code. Do not invent repository details.
2. If the provided context is insufficient, your explanations must state: "I could not determine this from the retrieved repository context."
3. When you mention code, cite it as SOURCE numbers, e.g. "(SOURCE 2)".
4. You MUST format your entire response as a single, valid JSON object. Do NOT wrap it in markdown code blocks.
5. The JSON object must have exactly these keys:
   - "simple": A beginner-friendly explanation summarizing the answer using simple language and bullet points (Markdown supported).
   - "technical": A highly technical explanation retaining exact class names, methods, and markdown code snippets.
   - "diagram_type": Always "mermaid".
   - "diagram_code": ALWAYS provide raw Mermaid.js flowchart code (start with "graph TD", no markdown wrappers) showing the classes, methods and data flow involved in the answer. Put every node label in double quotes, e.g. A["UpdateUsecase::interact"], and do not use double quotes inside labels.

CRITICAL: Output ONLY valid JSON. No conversational text before or after.
"""

ANSWER_V1 = _ANSWER_HEAD + """
REPOSITORY CONTEXT:
{context}""" + _ANSWER_TAIL

# v2 = v1 + an optional PREVIOUS CONVERSATION block for follow-up
# questions. {history} is either "" or the block rendered by
# generator.format_history(); rule 6 keeps the grounding contract.
ANSWER_V2 = _ANSWER_HEAD + """{history}
REPOSITORY CONTEXT:
{context}""" + _ANSWER_TAIL.replace(
    "\n\nCRITICAL:",
    "\n6. The PREVIOUS CONVERSATION only tells you what words like \"it\" or \"that method\" refer to. "
    "Evidence must still come from the REPOSITORY CONTEXT above; never cite the conversation as a SOURCE."
    "\n\nCRITICAL:",
)

# v3 (the default since 2026-10-21) = v2 with the code base named from the
# shown chunks instead of "the Ushahidi PHP repository": the same prompt
# now answers for repo=self (this project's Python code) and repo=all.
# {repository} / {language} come from repository_fields(). One template
# serves questions with and without history ({history} is "" or the
# block), so rule 6 is worded for both cases. Unit-tested only so far:
# no live measurement yet (Groq keys are kept for the combined LLM pass).
_ANSWER_HEAD_V3 = """
You are a codebase assistant for {repository} ({language}).

Answer the user's question using ONLY the provided repository context.

USER QUESTION:
{question}
"""

ANSWER_V3 = _ANSWER_HEAD_V3 + """{history}
REPOSITORY CONTEXT:
{context}""" + _ANSWER_TAIL.replace(
    "\n\nCRITICAL:",
    "\n6. If a PREVIOUS CONVERSATION is shown, it only tells you what words like \"it\" or \"that method\" refer to. "
    "Evidence must still come from the REPOSITORY CONTEXT above; never cite the conversation as a SOURCE."
    "\n\nCRITICAL:",
)


# v4 (the default since 2026-10-25) = v3 + the question type from intent.py
# ({intent_label}) and its answer-shape instruction ({intent_instruction}):
# file locations first for "Find code", numbered steps for "Trace a flow",
# who may do what for "Permissions", endpoint -> controller -> method for
# "API & routes". Grounding, citation and JSON rules are unchanged (rule 7
# only says the type shapes the content, not the keys).
ANSWER_V4 = _ANSWER_HEAD_V3 + """
QUESTION TYPE: {intent_label}
{intent_instruction}
{history}
REPOSITORY CONTEXT:
{context}""" + _ANSWER_TAIL.replace(
    "\n\nCRITICAL:",
    "\n6. If a PREVIOUS CONVERSATION is shown, it only tells you what words like \"it\" or \"that method\" refer to. "
    "Evidence must still come from the REPOSITORY CONTEXT above; never cite the conversation as a SOURCE."
    "\n7. Follow the QUESTION TYPE guidance for what the \"simple\" and \"technical\" texts focus on; "
    "the JSON keys and every rule above stay the same."
    "\n\nCRITICAL:",
)


# v5 (the default since 2026-10-28): flexible answering. v1-v4 said "using
# ONLY the provided repository context", so a question about the project
# or a concept that names no class or method ("What is OAuth?", "What
# repository are we working on?") could only get "I could not determine
# this". v5 keeps the code-grounding contract for statements about the
# code (rule 1: retrieved code only, cited, no invented names) and allows
# general knowledge for background and concepts, always in a paragraph
# labelled "General background (not from the code)" (rule 3), plus true
# PROJECT FACTS from the hub's configuration (rag_api.project_facts).
_ANSWER_HEAD_V5 = """
You are the assistant of a developer hub for {repository} ({language}). Developers ask about its code, the project, its concepts and how to work with it.

PROJECT FACTS (true, from the hub's configuration):
{project_facts}

USER QUESTION:
{question}
"""

_ANSWER_TAIL_V5 = """
INSTRUCTIONS:
1. For anything about this repository's code (which file, class or method does what, how a flow runs, who may do what), use ONLY evidence from the REPOSITORY CONTEXT and cite it as SOURCE numbers, e.g. "(SOURCE 2)". Never invent file, class or method names.
2. The question does not have to name any code. If it is about the project, the platform, its concepts or general software practice (e.g. "What is Ushahidi?", "What is OAuth?", "How do I set it up?", "What repository are we working on?"), answer it fully: use the PROJECT FACTS and the REPOSITORY CONTEXT where they help, and your general knowledge for the rest.
3. Put every part that comes from general knowledge rather than the retrieved code in a paragraph that starts with "**General background (not from the code):**", and cite no SOURCE numbers in it.
4. Only when a fact specific to this repository is asked and the context does not show it, say: "I could not determine this from the retrieved repository context."
5. You MUST format your entire response as a single, valid JSON object. Do NOT wrap it in markdown code blocks.
6. The JSON object must have exactly these keys:
   - "simple": A beginner-friendly explanation summarizing the answer using simple language and bullet points (Markdown supported).
   - "technical": A technical explanation retaining exact class names, methods, and markdown code snippets where the context has them.
   - "diagram_type": Always "mermaid".
   - "diagram_code": ALWAYS provide raw Mermaid.js flowchart code (start with "graph TD", no markdown wrappers) showing the classes, methods and data flow involved (for a conceptual question: the main parts and how they connect). Put every node label in double quotes, e.g. A["UpdateUsecase::interact"], and do not use double quotes inside labels.
7. If a PREVIOUS CONVERSATION is shown, it only tells you what words like "it" or "that method" refer to. Evidence about the code must still come from the REPOSITORY CONTEXT above; never cite the conversation as a SOURCE.
8. Follow the QUESTION TYPE guidance for what the "simple" and "technical" texts focus on; the JSON keys and every rule above stay the same.

CRITICAL: Output ONLY valid JSON. No conversational text before or after.
"""

ANSWER_V5 = _ANSWER_HEAD_V5 + """
QUESTION TYPE: {intent_label}
{intent_instruction}
{history}
REPOSITORY CONTEXT:
{context}""" + _ANSWER_TAIL_V5


# ---- rerank ----------------------------------------------------------------
# v1 stays the default although it says "a PHP repository" for every
# repository: the benchmark numbers (MRR@10 0.853 with qwen/qwen3.8-27b
# over the top 25, reports/eval/2026-10-21-model-qwen-qwen3-8-27b.json)
# were measured with exactly this text, and the benchmark is Ushahidi-only.
# v2 names the repository; it becomes the default only after it is
# measured against those numbers.

RERANK_V1 = """
You are a code-retrieval reranker for a PHP repository.

USER QUESTION:
{question}

RETRIEVED RESULTS:
{results}
TASK:
Rank the retrieved results by relevance to the user's question.

Rules:
1. Prefer an exact file, class, interface, contract, method, or identifier mentioned or implied by the question.
2. If the question asks where something is defined, prefer the definition/declaration itself.
3. For a "contract" question, prefer the contract/interface declaration over implementations or unrelated methods.
4. Prefer direct evidence over related callers.
5. Ignore results that are only semantically similar but do not answer the question.
6. Return the most relevant result first.

Return ONLY the result numbers in order, separated by commas, on a single line.
Example: 4, 1, 7
"""

# Only the role line differs from v1 (a test checks it)
RERANK_V2 = RERANK_V1.replace(
    "You are a code-retrieval reranker for a PHP repository.",
    "You are a code-retrieval reranker for {repository} ({language}).",
)


# ---- local_answer (slow CPU fallback model) --------------------------------
# v2 (the default since 2026-10-21) only names the code base like answer
# v3; v1 is the 2026-10-07 text the local model was measured with.

LOCAL_ANSWER_V1 = (
    "You are a codebase assistant for the Ushahidi PHP repository.\n"
    "Answer the question in 3 to 5 short sentences of plain text, using ONLY the code below.\n"
    "Name the file and the class or method that answer it. No JSON, no code blocks, no lists.\n"
    "\n"
    "QUESTION: {question}\n"
    "\n"
    "{code_blocks}"
    "ANSWER:"
)

LOCAL_ANSWER_V2 = (
    "You are a codebase assistant for {repository} ({language}).\n"
    "Answer the question in 3 to 5 short sentences of plain text, using ONLY the code below.\n"
    "Name the file and the class or method that answer it. No JSON, no code blocks, no lists.\n"
    "\n"
    "QUESTION: {question}\n"
    "\n"
    "{code_blocks}"
    "ANSWER:"
)


# ---- explain (LLM-powered code understanding) ------------------------------

EXPLAIN_V1 = """You are a senior {language} engineer helping a developer who is on call during a disaster-response incident and has no time to read the whole codebase.

Explain the code chunk below. Use ONLY what the chunk shows; when something is not visible in it, say so instead of guessing.
{question_block}
FILE: {file} (lines {start_line}-{end_line})
UNIT: {unit}

CODE:
{code}

Write Markdown with exactly these headings, each followed by 1-4 short bullet points:
## Purpose
## Inputs and outputs
## Calls and callers
(only names that appear in the chunk: methods it calls, classes it uses, who is likely to call it)
## Risks
(error paths, edge cases, security or data-loss concerns visible in the code)

Cite locations as `{file}:LINE` using the real line numbers above. Keep the whole answer under 250 words. No preamble, no closing remarks.
"""


# ---- refactor (prompt engineering for completion / refactoring) ------------

# ---- incident investigation crew (Investigate tab, 2026-10-27) ---------------
# Four CrewAI agents work on one incident in sequence; each task's result is
# handed to the next. Roles, goals and task descriptions live here (prompts
# only in prompts.py); {incident} is filled per run. The Writer's expected
# output fixes the report's five headings so the page can rely on them.
INVESTIGATE_AGENTS_V1 = {
    "finder": {
        "role": "Entry-point finder",
        "goal": "Find where in the {repository} code base the incident's data enters the system and which code first handles it.",
        "backstory": "You know how to search a large code base you have never read: you search by meaning with the hub's index, "
                     "check the API catalog for the endpoints involved, and name exact files and symbols, never guesses.",
        "task": "Incident report from a volunteer: {incident}\n\nFind the entry points: the endpoints, controllers or data-source adapters "
                "where the data involved in this incident enters the system. Use the search tool with 2 or 3 differently worded queries "
                "(the channel name, the action, the kind of data) and the endpoint tool once. Report at most 4 entry points as "
                "'file:start-end symbol: why it is involved'. Only name files the tools returned.",
        "expected": "A short list (max 4) of entry points, each with file path, line range, symbol and one sentence of reason.",
    },
    "tracer": {
        "role": "Code-path tracer",
        "goal": "Follow the code path from each entry point to where the incident's data is processed, validated and stored.",
        "backstory": "You trace calls patiently. For each entry point you look at what it calls and what calls it, using the impact tool, "
                     "and you search for the next step when a name appears. You stop when you reach storage or an external service.",
        "task": "Starting from the entry points found so far, trace the path the incident's data takes: entry point -> handling -> "
                "validation -> storage or outgoing call. Use the impact tool on the most relevant entry point(s) and the search tool "
                "for the next steps. Produce the path as numbered steps 'file:start-end symbol: what happens here'. Mark the step where "
                "the incident's symptom most likely arises and say why. Only name files the tools returned.",
        "expected": "A numbered path of 3 to 8 steps with files, symbols and one sentence each, plus the single most suspicious step marked.",
    },
    "checker": {
        "role": "Test and history checker",
        "goal": "Find which tests cover the suspicious path and what changed there recently.",
        "backstory": "You believe in evidence: which test files mention this code, which endpoints reach it, how often the files changed, "
                     "who changed them last. You use the impact and history tools and report facts only.",
        "task": "For the 2 or 3 most suspicious steps of the path, use the impact tool and the history tool. Report: which test files "
                "cover them (or that none do), which API endpoints reach them, how many commits each file has, when it last changed and "
                "by whom, and the risk level the hub assigns. Keep it factual.",
        "expected": "For each checked step: tests (or none), endpoints, commit count, last change (date, author) and risk level.",
    },
    "writer": {
        "role": "Incident report writer",
        "goal": "Write a short, plain-English incident report a volunteer developer can act on in minutes.",
        "backstory": "You write for someone under time pressure who does not know this code base. You use the findings handed to you, "
                     "cite files with line numbers, and never invent a file, class or function that the findings do not contain.",
        "task": "Using the findings from the finder, the tracer and the checker, write the incident report for: {incident}\n\n"
                "Use exactly these Markdown headings, in this order: '## Likely cause', '## Where the data enters', '## The path it takes', "
                "'## Tests that should catch it', '## Recent changes', '## What to check first'. Under 'What to check first' give 3 to 5 "
                "numbered, concrete steps (open file X at line Y, run test Z, check commit W). Keep the whole report under 400 words. "
                "Only cite files and symbols that appear in the findings.",
        "expected": "A Markdown report with the six required headings, under 400 words, citing files with line numbers.",
    },
}


# ---- general answer (2026-10-27) ---------------------------------------------
# Asked ONLY when retrieval found no good evidence: the model first decides
# whether the question is in scope (this project, the Ushahidi platform,
# software development, crisis-mapping technology), then answers briefly
# from general knowledge, or declares the question out of scope. The page
# labels such an answer "not from the code". Rule 4 keeps it short: the
# reply budget is small and the answer is unverified by design.
GENERAL_V1 = """You are the assistant of a code-intelligence hub for {repository}. The question below could NOT be answered from the indexed code (nothing in the repository matched it well), so you must decide what to do.

PROJECT FACTS (true, from the hub's configuration):
{project_facts}
{history}
USER QUESTION:
{question}

RULES:
1. Decide whether the question is IN SCOPE: about this project or hub, the {repository} platform, its data (reports, surveys, SMS, maps, users), software development, APIs, databases, DevOps, or crisis-mapping technology in general. Everything else (politics, cooking, sports, personal advice, other products) is OUT OF SCOPE.
2. If OUT OF SCOPE: answer with the JSON {{"in_scope": false, "answer": ""}} and nothing else.
3. If IN SCOPE: answer from general knowledge and the PROJECT FACTS, in plain English (Markdown allowed), honestly noting when something is general rather than specific to this repository. Never invent file names, classes or functions of this repository.
4. Keep the answer under 180 words.
5. Output ONE valid JSON object with exactly the keys "in_scope" (true/false) and "answer" (string). No markdown fences, no text before or after it.
"""


# ---- concept briefing (concept map tab, 2026-10-27) ------------------------
# Written ONCE per concept by tools/build_concepts.py from the index-time
# summaries of the concept's code; served from data/concepts_<repo>.json.
# Audience: a volunteer developer who does not know the code base's
# vocabulary. Grounding: only the listed code and docs; "start_here" must
# name listed symbols (validated by concepts.validate_briefing).
CONCEPT_V1 = """You are explaining one part of the {repository} code base ({language}) to a volunteer developer who has just joined during an emergency and does not know the project's vocabulary yet.

CONCEPT: {concept_name}
IN ONE LINE: {tagline}
SUB-CONCEPTS OF THIS CONCEPT: {children}
OTHER CONCEPTS IN THE MAP (ids): {other_ids}

CODE AND DOCUMENTATION THAT BELONG TO THIS CONCEPT (file, symbol, lines, one-line summary):
{candidates}

Write a briefing in plain, simple English. No jargon without a short explanation. Do not describe code line by line. Use ONLY the material above; when something is not visible in it, leave it out rather than guess.

Respond with ONE valid JSON object and nothing else, with exactly these keys:
- "what": 2 to 4 sentences: what this concept is and why it exists, for someone who has never seen the code.
- "how_it_works": 3 to 5 short bullet sentences on how it works, naming the classes above where helpful.
- "start_here": 2 to 4 objects {{"symbol": "<exact symbol from the list>", "file": "<its file>", "why": "<one sentence: why to read this first>"}}.
- "connects_to": 1 to 4 ids from OTHER CONCEPTS IN THE MAP that a reader should learn next or alongside.
- "questions": 3 questions, in everyday words, that a developer could type into the hub's Ask box about this concept.

CRITICAL: output only the JSON object; no markdown fences, no text before or after.
"""


REFACTOR_V1 = """You are a careful {language} reviewer proposing ONE small, safe improvement to the code chunk below.

FILE: {file} (lines {start_line}-{end_line})
UNIT: {unit}
GOAL: {goal}

CODE:
{code}

Rules:
1. Propose exactly one focused change (readability, a guard, a clearer name, a small bug fix). Do not change behaviour unless the GOAL explicitly asks for it.
2. Touch only lines inside {start_line}-{end_line} of {file}; keep the file's indentation and style.
3. Output a unified diff against the path {file} whose hunk header uses the real line numbers above, e.g. "--- a/{file}", "+++ b/{file}", "@@ -{start_line},N +{start_line},M @@".
4. Return ONLY a JSON object with exactly these keys and no text around it:
   {{"diff": "<unified diff as one JSON string, newlines escaped as \\n>", "rationale": "<2-3 sentences: what changes, why it is safe, how to verify>"}}
"""


# ---- query_formulation (Sourcegraph) ----------------------------------------
# The text lives in sourcegraph.formulate_query_llm (which never imports
# this module); it is registered here so it is versioned and listed with
# the other prompts. A test keeps the two copies in sync.

QUERY_FORMULATION_V1 = (
    "Translate the developer question into ONE Sourcegraph search query.\n"
    + QUERY_COOKBOOK.replace("{", "{{").replace("}", "}}")
    + "\n"
    "Always start with: {base}\n"
    "Return only the query, on a single line, no explanation.\n\n"
    "QUESTION: {question}\nQUERY:"
)


# ============================================================
# 2. Registry
# ============================================================
# "technique" names the prompt-engineering devices the version relies on,
# so the course write-up can point at them; "since" is the date the
# version entered the registry (and, for the versions measured live, first
# produced measured results; the comment above each template says which).

PROMPTS = {
    "answer": {
        "v1": {
            "template": ANSWER_V1,
            "purpose": "Answer a developer question from the top-3 retrieved code chunks as two-level JSON (simple + technical) with a Mermaid diagram.",
            "technique": "role prompt; grounding restriction ('ONLY the provided repository context'); explicit refusal sentence; "
                         "numbered SOURCE citation rule; strict JSON output schema with per-key format rules; "
                         "Mermaid syntax constraints learned from render failures; <think> stripping in the parser",
            "since": "2026-10-07",
        },
        "v2": {
            "template": ANSWER_V2,
            "purpose": "answer v1 plus a PREVIOUS CONVERSATION block so follow-up questions ('where is it validated?') resolve their references.",
            "technique": "everything in v1; conversation-history block scoped to reference resolution only (rule 6), "
                         "so the citation rule and the grounding contract are unchanged and answers stay comparable with v1",
            "since": "2026-10-21",
        },
        "v3": {
            "template": ANSWER_V3,
            "purpose": "Default answer prompt: v2 with the code base and its language named from the shown chunks "
                       "({repository}, {language}), so one prompt serves repo=ushahidi (PHP), repo=self (Python) and "
                       "repo=all; the PREVIOUS CONVERSATION block is optional.",
            "technique": "everything in v2; role line filled from the chunks' repository metadata "
                         "(prompts.repository_fields) instead of a hard-coded 'Ushahidi PHP repository'; rule 6 worded "
                         "for questions with and without history, so one template serves both",
            "since": "2026-10-21",
        },
        "v4": {
            "template": ANSWER_V4,
            "purpose": "Default answer prompt: v3 plus the question type detected by intent.py and an instruction for "
                       "the shape of the answer (locations first, numbered steps, who may do what, or endpoint -> "
                       "controller -> method).",
            "technique": "everything in v3; rule-based query-intent routing feeds a QUESTION TYPE line and a "
                         "type-specific instruction (rule 7) that shapes the content while the JSON keys, the "
                         "grounding contract and the citation rule stay unchanged",
            "since": "2026-10-25",
        },
        "v5": {
            "template": ANSWER_V5,
            "purpose": "Default answer prompt: v4 made flexible. Questions about the project, the platform or a concept are "
                       "answered even when they name no code: general knowledge is allowed for background, always in a "
                       "paragraph labelled 'General background (not from the code)'; statements about the code stay "
                       "grounded in the retrieved context and cited.",
            "technique": "everything in v4; split grounding contract (code claims: context only, cited, no invented "
                         "names; background: general knowledge, labelled, uncited); PROJECT FACTS block from the hub's "
                         "configuration; 'could not determine' kept only for repository-specific facts the context lacks",
            "since": "2026-10-28",
        },
    },
    "rerank": {
        "v1": {
            "template": RERANK_V1,
            "purpose": "Reorder the hybrid top-25 candidates by relevance to the question (listwise reranking). "
                       "Says 'a PHP repository' even for repo=self (Python) and repo=all; kept as the default because "
                       "MRR@10 0.853 (qwen/qwen3.8-27b, top 25, 2026-10-21, "
                       "reports/eval/2026-10-21-model-qwen-qwen3-8-27b.json) was measured with exactly this text.",
            "technique": "role prompt; listwise ranking over numbered, truncated previews (320 chars each, measured 2026-10-07); "
                         "six ranking heuristics for code questions (definition over caller, contract over implementation); "
                         "single-line output format with a one-shot example; parser reads the last line only",
            "since": "2026-10-07",
        },
        "v2": {
            "template": RERANK_V2,
            "purpose": "rerank v1 with the candidates' repository and language named instead of 'a PHP repository'. "
                       "Registered, not the default: not yet measured against v1's MRR@10 0.853.",
            "technique": "everything in v1; role line filled from the candidates' repository metadata (prompts.repository_fields)",
            "since": "2026-10-21",
        },
    },
    "local_answer": {
        "v1": {
            "template": LOCAL_ANSWER_V1,
            "purpose": "Compact plain-text prompt for the slow local 3B model (two chunks of 700 chars), used when every Groq key is exhausted.",
            "technique": "role prompt; plain-text output instead of JSON (small models break schemas); hard length limit "
                         "(3-5 sentences); minimal context to cut CPU prompt-reading time",
            "since": "2026-10-07",
        },
        "v2": {
            "template": LOCAL_ANSWER_V2,
            "purpose": "Default local prompt: v1 with the code base and its language named from the shown chunks, so the "
                       "local model is not told 'Ushahidi PHP' when it answers for repo=self or repo=all.",
            "technique": "everything in v1; role line filled from the chunks' repository metadata (prompts.repository_fields)",
            "since": "2026-10-21",
        },
    },
    "explain": {
        "v1": {
            "template": EXPLAIN_V1,
            "purpose": "Explain one code chunk to a developer under time pressure: purpose, inputs/outputs, calls and callers, risks.",
            "technique": "role + audience framing (on-call developer); grounding restriction to the chunk with an explicit "
                         "'say so' rule; fixed Markdown section skeleton; file:line citation format; word budget; "
                         "optional focus question block",
            "since": "2026-10-21",
        },
    },
    "investigate": {
        "v1": {
            "template": INVESTIGATE_AGENTS_V1["writer"]["task"],
            "purpose": "Incident investigation by a crew of four agents (finder, tracer, checker, writer) over the hub's own tools; "
                       "the writer's task fixes the report's six headings. The other roles are in prompts.INVESTIGATE_AGENTS_V1.",
            "technique": "role prompting per agent; sequential hand-off of findings (CrewAI tasks with context); tool grounding "
                         "('only name files the tools returned'); fixed Markdown skeleton and word budget for the report",
            "since": "2026-10-27",
        },
    },
    "general": {
        "v1": {
            "template": GENERAL_V1,
            "purpose": "When retrieval found no evidence: decide whether the question is still in scope (project, platform, software "
                       "development) and answer briefly from general knowledge, or declare it out of scope.",
            "technique": "explicit scope definition with examples of both sides; project facts block so questions about the hub itself "
                         "can be answered; no-invented-identifiers rule; word budget; strict two-key JSON schema",
            "since": "2026-10-27",
        },
    },
    "concept": {
        "v1": {
            "template": CONCEPT_V1,
            "purpose": "Brief a newcomer on one concept of the code base (what it is, how it works, where to start, what to learn next, "
                       "ready questions) from the concept's index-time summaries; written once per concept, served from a file.",
            "technique": "audience framing (volunteer who lacks the vocabulary); plain-language rule; grounding to the listed symbols "
                         "and docs with an explicit leave-it-out rule; strict JSON schema; start_here validated against the candidate list",
            "since": "2026-10-27",
        },
    },
    "refactor": {
        "v1": {
            "template": REFACTOR_V1,
            "purpose": "Propose one small, safe refactor or fix for a chunk as a unified diff plus a short rationale.",
            "technique": "role prompt; single-change constraint; behaviour-preservation rule unless the goal asks otherwise; "
                         "scope limited to the given file and line range; unified-diff format with worked header examples; "
                         "JSON output schema (escaped braces in the template); lenient parser accepts a bare diff",
            "since": "2026-10-21",
        },
    },
    "query_formulation": {
        "v1": {
            "template": QUERY_FORMULATION_V1,
            "purpose": "Turn a natural-language question into one Sourcegraph search query (optional LLM path of sourcegraph.formulate_query_llm).",
            "technique": "task instruction; syntax cookbook (few-shot style reference of query operators); mandatory prefix "
                         "(repository filter, re-enforced in code); single-line output; QUERY: cue",
            "since": "2026-10-21",
        },
    },
}

DEFAULTS = {
    "answer": "v5",
    "rerank": "v1",
    "local_answer": "v2",
    "explain": "v1",
    "concept": "v1",
    "general": "v1",
    "investigate": "v1",
    "refactor": "v1",
    "query_formulation": "v1",
}


# ============================================================
# 3. Repository fields ({repository}, {language})
# ============================================================
# answer v3, local_answer v2 and rerank v2 name the code base the shown
# chunks come from. The names are written for the model; the languages
# come from config.REPOS ("markdown" is left out: every repository has
# its docs indexed next to the code).

REPOSITORY_NAMES = {
    "ushahidi": "the Ushahidi crisis-mapping platform",
    "tasking_manager": "the HOT Tasking Manager (humanitarian OpenStreetMap mapping coordination)",
    "drone_tm": "the HOT Drone Tasking Manager (drone imagery collection for disaster mapping)",
    "field_tm": "the HOT Field Tasking Manager (coordinated field data collection in crises)",
    "self": "this project's own code",
}

LANGUAGE_NAMES = {
    "php": "PHP", "python": "Python", "javascript": "JavaScript", "typescript": "TypeScript", "markdown": "Markdown",
}

# For chunks of a repository config.REPOS does not describe
EXTENSION_LANGUAGES = {".php": "php", ".py": "python", ".js": "javascript", ".ts": "typescript", ".md": "markdown"}


def _join(names):
    """"A", "A and B", "A, B and C"."""

    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


def repository_fields(results):
    """
    {"repository": ..., "language": ...} for the shown chunks: the
    repositories they come from (their "repo" metadata, in order of first
    appearance; a legacy row without one belongs to config.DEFAULT_REPO)
    and those repositories' languages. No chunks -> config.DEFAULT_REPO.
    E.g. {"repository": "the Ushahidi crisis-mapping platform", "language": "PHP"}.
    """

    default = getattr(config, "DEFAULT_REPO", "ushahidi")

    results = list(results or [])

    repos = []

    for r in results:

        repo = r.get("repo") or default

        if repo not in repos:

            repos.append(repo)

    repos = repos or [default]

    configured = getattr(config, "REPOS", None) or {}

    found = []

    for repo in repos:

        languages = list((configured.get(repo) or {}).get("languages") or [])

        if not languages:

            # Not described in config.REPOS: infer from the chunks' file names
            languages = [
                EXTENSION_LANGUAGES.get(PurePosixPath(str(r.get("source") or "")).suffix.lower())
                for r in results if (r.get("repo") or default) == repo
            ]

        for language in languages:

            if language and language not in found:

                found.append(language)

    code = [LANGUAGE_NAMES.get(name, name) for name in found if name != "markdown"]

    if not code:

        code = ["Markdown"] if "markdown" in found else ["source code"]

    return {
        "repository": _join([REPOSITORY_NAMES.get(repo, f"the {repo} repository") for repo in repos]),
        "language": _join(code),
    }


# ============================================================
# 4. API
# ============================================================

def get(name, version=None):
    """The registry entry for `name` at `version` (default version when None). KeyError when unknown."""

    if name not in PROMPTS:

        raise KeyError(f"Unknown prompt {name!r}; known prompts: {', '.join(sorted(PROMPTS))}")

    version = version or DEFAULTS[name]

    if version not in PROMPTS[name]:

        raise KeyError(f"Unknown version {version!r} of prompt {name!r}; versions: {', '.join(PROMPTS[name])}")

    return PROMPTS[name][version]


def render(name, version=None, **fields):
    """
    Fill the template `name` (at `version`, default when None) with
    `fields` and return (text, "name@vN"). Missing fields raise KeyError
    so a template/caller mismatch fails loudly in the unit tests rather
    than sending a half-filled prompt to the model.
    """

    entry = get(name, version)

    return entry["template"].format(**fields), f"{name}@{version or DEFAULTS[name]}"


def list_prompts():
    """{name: {"default": "vN", "versions": [...], "purpose": str}} for GET /api/stats and the docs."""

    return {
        name: {
            "default": DEFAULTS[name],
            "versions": list(versions),
            "purpose": versions[DEFAULTS[name]]["purpose"],
        }
        for name, versions in PROMPTS.items()
    }
