# Prompt engineering in the Repo Hub

Course topics: *prompt engineering for code completion and refactoring*,
*LLM-powered code understanding*, *building and refining a code Q&A bot*
(CO1, CO3).

| | |
|---|---|
| Code | `rag/prompts.py` (registry), `rag/generator.py` (answer, explain, refactor, parsing, citation check), `rag/llm.py` (reranker, `<think>` stripping), `rag/sourcegraph.py` (query formulation) |
| Evidence | `reports/eval/2026-10-07-semantic-hybrid-llm.json` (reranker 10 x 600 chars), `reports/eval/2026-10-07-full-rerank25.json` (25 x 320 chars), `reports/eval/rerank25-subset.json`, `reports/llm-layer-live-2026-10-21.md`, `reports/ollama-fallback-2026-10-07.log`, `reports/session-2026-10-07/README.md` |
| Tests | `rag/tests/test_prompts.py`, `rag/tests/test_llm_parsing.py`, `rag/tests/test_generator_tools.py` |

## 1. The prompt registry (`rag/prompts.py`)

Every prompt the LLM layer sends is a named, versioned template. A measured
change (a new rule, a schema tweak) becomes a **new version next to the old one**
instead of an in-place edit, so old and new can be compared and every answer
says which version wrote it.

```python
text, tag = prompts.render("explain", question_block="", language="PHP",
                           file="src/A.php", start_line=3, end_line=9,
                           unit="A::run (method)", code="...")
# tag == "explain@v1"
```

- `render(name, version=None, **fields)` returns `(text, "name@vN")`; without a
  version it uses `DEFAULTS[name]`. `get(name, version)` returns the registry
  entry, `list_prompts()` the defaults and versions (also served by
  `GET /api/stats` as `prompt_versions`).
- Templates are `str.format` strings. Literal braces are doubled (`{{ }}`), which
  is how the JSON schemas of `answer` and `refactor` are embedded. Field values
  are inserted verbatim, so braces inside code or questions are safe
  (`test_field_values_with_braces_are_inserted_verbatim`).
- A missing field raises `KeyError`, so a template/caller mismatch fails in the
  unit tests instead of sending a half-filled prompt to a model.
- Every entry has exactly `template`, `purpose`, `technique` and `since` (a
  `YYYY-MM-DD` date); `test_registry_lists_every_required_prompt_with_documented_technique`
  enforces it.

### Catalogue

Registry on 2026-10-22 (`GET /api/stats` → `prompt_versions`): `answer` v1, v2,
**v3 (default)**; `rerank` **v1 (default)**, v2; `local_answer` v1, **v2 (default)**;
`explain`, `refactor` and `query_formulation` v1.

| prompt@version | used by | input | output contract | techniques |
|---|---|---|---|---|
| `answer@v3` (default) | `generator.generate_answer` (`POST /api/ask`, with or without history), `tools/compare_models.py` | question + top 3 retrieved chunks as numbered SOURCE blocks (at most 4,000 chars each, with file and lines) + optional PREVIOUS CONVERSATION | one JSON object: `simple`, `technical`, `diagram_type`, `diagram_code` | v2 with the role naming the repository and language of the shown chunks (`{repository}`, `{language}`, from `prompts.repository_fields`) |
| `answer@v1`, `answer@v2` | kept for comparisons: `generator.answer_prompt(..., version="v1")` | v1: question + chunks; v2: v1 + conversation | same | v1: role; context-only rule; fixed refusal sentence; SOURCE citations; JSON schema; Mermaid rules. v2: v1 + conversation block restricted to reference resolution (rule 6). Both say "the Ushahidi PHP repository" |
| `rerank@v1` (default) | `llm.rerank` (`/api/ask`, `search.py`, the `llm` row of `evaluate.py`) | question + 25 numbered candidates with 320-char code previews | one line of result numbers, e.g. `4, 1, 7` | role; listwise ranking; six code-specific heuristics; one-shot output example; last-line parsing. Says "a PHP repository"; kept as default because MRR@10 0.853 was measured with it (`reports/eval/2026-10-21-model-qwen-qwen3-8-27b.json`) |
| `rerank@v2` | registered, not default (`llm.build_rerank_prompt(..., version="v2")`) | same | same | v1 with `{repository}` / `{language}`; not yet measured |
| `local_answer@v2` (default) | `generate_answer` when the local Ollama model answers | question + 2 chunks of 700 chars | 3 to 5 sentences of plain text | role naming the repository and language; plain text instead of JSON; hard length limit; minimal context (v1: same, "Ushahidi PHP") |
| `explain@v1` | `generator.explain_chunk` (`POST /api/explain`, Explain button) | one chunk (at most 4,000 chars) with file, lines, unit, optional focus question | Markdown with four fixed headings, under 250 words | role + audience; grounding to the chunk with a "say so" rule; section skeleton; `file:LINE` citations; word budget |
| `refactor@v1` | `generator.suggest_refactor` (`POST /api/refactor`, Suggest refactor button) | one chunk + goal | JSON `{"diff", "rationale"}` | role; exactly one change; behaviour preservation; scope limited to the chunk's lines; unified-diff header examples; JSON schema |
| `query_formulation@v1` | `sourcegraph.formulate_query_llm` (`tools/sourcegraph_eval.py --llm`) | question + repository filter | one Sourcegraph query on one line | task instruction; operator cookbook; mandatory prefix re-enforced in code; `QUERY:` cue |

## 2. Techniques, with excerpts from the real templates

### 2.1 Role prompting

Each prompt opens with a role tied to the task and, where it matters, the
audience:

```text
answer:   You are a codebase assistant for the Ushahidi PHP repository.
rerank:   You are a code-retrieval reranker for a PHP repository.
explain:  You are a senior {language} engineer helping a developer who is on call during a
          disaster-response incident and has no time to read the whole codebase.
refactor: You are a careful {language} reviewer proposing ONE small, safe improvement to the code chunk below.
```

`{language}` comes from the chunk's file extension (`generator.chunk_language`:
PHP, Python, JavaScript, Markdown, JSON, otherwise "software"), because the index
holds this project's Python code next to Ushahidi's PHP.

### 2.2 Grounding: context only, and say so when it is not there

```text
Answer the user's question using ONLY the provided repository context.
...
1. Answer the question directly using ONLY evidence from the provided code. Do not invent repository details.
2. If the provided context is insufficient, your explanations must state: "I could not determine this from the retrieved repository context."
```

`explain@v1` has the same rule for one chunk: *"Use ONLY what the chunk shows;
when something is not visible in it, say so instead of guessing."* In the live
check the explanation wrote "Callers: Not visible in this chunk", and the
follow-up answer wrote "Based on the provided code, I could not determine which
specific use cases call this method" (`reports/llm-layer-live-2026-10-21.md`).
The model kept the intent of rule 2 but paraphrased the fixed sentence, so a
check for the exact sentence would not find it.

A structural decision backs the rule: **the evidence shown to the user is the
retrieved chunks, never the model's own list of sources** (section 3.1).

### 2.3 Numbered SOURCE citations and the citation check

The context is a list of numbered blocks with file and line range:

```text
SOURCE 1
File: src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php (lines 32-53)
Namespace: ...
Class: VerifyEntityLoaded
Method: verifyEntityLoaded
Type: method

CODE:
...
```

and rule 3 asks for citations by number:

```text
3. When you mention code, cite it as SOURCE numbers, e.g. "(SOURCE 2)".
```

`generator.check_citations(answer, shown)` extracts "(SOURCE 2)", "SOURCES 1 and
3", "source 2, 3" from the `simple` and `technical` texts and returns
`{cited, invalid, cited_files, uncited_sources, grounded}`: a number outside
1..3 is *invalid* (the model cited something it never saw), and
`grounded = at least one valid citation and no invalid one`. Every `/api/ask`
answer carries this as `answer.citations`; the UI shows it as a grounding badge
and turns each "SOURCE n" into a link to evidence card n. The live follow-up
answer cited sources 1, 2 and 3, none invalid, `grounded: true`.

What it does not check: whether the cited code really supports the sentence.
"Grounded" means citation-level grounding only (`docs/responsible-ai.md`).

### 2.4 Strict JSON output contract

```text
4. You MUST format your entire response as a single, valid JSON object. Do NOT wrap it in markdown code blocks.
5. The JSON object must have exactly these keys:
   - "simple": A beginner-friendly explanation ... (Markdown supported).
   - "technical": A highly technical explanation retaining exact class names, methods, and markdown code snippets.
   - "diagram_type": Always "mermaid".
   - "diagram_code": ALWAYS provide raw Mermaid.js flowchart code (start with "graph TD", no markdown wrappers) ...
     Put every node label in double quotes, e.g. A["UpdateUsecase::interact"], and do not use double quotes inside labels.

CRITICAL: Output ONLY valid JSON. No conversational text before or after.
```

The registry records the Mermaid rules as "learned from render failures". Two
parsers serve two purposes:

- `generator.parse_answer` never fails: it strips a `<think>` block and code
  fences, takes the outermost `{...}`, and if that is not a JSON object it shows
  the raw text as the summary. A backup diagram built from the retrieved code
  (`rag_api.build_fallback_diagram`) replaces a missing or unrenderable diagram.
- `generator.answer_json_valid` is the strict measure used by
  `tools/compare_models.py`: after removing a `<think>` block and one fence, the
  whole reply must be one JSON object with `simple` and `technical`.

### 2.5 Conversation history (`answer@v2`, kept in `answer@v3`)

v2 inserted the history between the question and the context and added rule 6;
v3 keeps both (its rule 6 starts "If a PREVIOUS CONVERSATION is shown", because one
template now serves questions with and without history):

```text
PREVIOUS CONVERSATION (oldest first; for reference resolution only):
User: Where is verifyEntityLoaded defined?
Assistant: It is a method of the VerifyEntityLoaded trait in src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php (lines 32-53).
...
6. The PREVIOUS CONVERSATION only tells you what words like "it" or "that method" refer to. Evidence must still
   come from the REPOSITORY CONTEXT above; never cite the conversation as a SOURCE.
```

History is cut to the last 6 turns of 1,500 characters each
(`generator.HISTORY_TURNS`, `HISTORY_CHARS`); the API accepts up to 6 turns of
2,000. A unit test checks that every v1 instruction line is still in v2, so the
two stay comparable.

Retrieval needs the same help: a follow-up like "what exception does it throw?"
embeds badly alone. Since 2026-10-22 a question counts as a follow-up only when it
**refers back** (it, this, that, they, those ... — not "code that validates",
"is there", "this project") **and names no code identifier of its own**
(`rag_api.needs_conversation_context`, a rule, not an LLM call). The previous user
turn (300 chars) is then passed to `Retriever.search(..., context=...)`, which adds
it **to the embedding only**: file-name filters and identifier bonuses still use the
question as asked, and the LLM reranker sees the question plus a labelled
"(Follow-up to: ...)" line, because it chooses the chunks the answer is written
from. Elliptical follow-ups ("and the tests?", "what about the controller?") count
as follow-ups too. The API returns `retrieval_query` (the question) and
`retrieval_context` (the added turn, or null).

The first version (2026-10-21) appended the previous turn to the question itself
and also treated every question of 4 words or fewer as a follow-up. The correctness
review showed what that does: after "What does UpdateUsecase.php do?", the
unrelated question "Where is an incoming SMS report parsed?" returned only
`UpdateUsecase.php` chunks, because the old file name became a filename filter.
A regression test now pins the fixed behaviour
(`test_standalone_question_after_a_file_question_keeps_its_own_retrieval`).

### 2.6 Reranker: listwise ranking with a one-line output format

Each of the 25 hybrid candidates is shown as a numbered block with a 320-character
code preview (format from `llm.format_rerank_results`; the values here are
illustrative):

```text
RESULT 3
Source: src/Ushahidi/Modules/V5/Policies/PostPolicy.php
Namespace: ...
Class: PostPolicy
Method: ...
Type: method
Code:
<first 320 characters>
...
```

followed by six code-specific heuristics and a one-shot output example:

```text
Rules:
1. Prefer an exact file, class, interface, contract, method, or identifier mentioned or implied by the question.
2. If the question asks where something is defined, prefer the definition/declaration itself.
3. For a "contract" question, prefer the contract/interface declaration over implementations or unrelated methods.
4. Prefer direct evidence over related callers.
5. Ignore results that are only semantically similar but do not answer the question.
6. Return the most relevant result first.

Return ONLY the result numbers in order, separated by commas, on a single line.
Example: 4, 1, 7
```

`llm.parse_rerank_order` reads only the **last** non-empty line (after removing a
`<think>` block), so numbers in any reasoning text are ignored.
`retrieval.apply_llm_order` drops out-of-range and duplicate numbers and appends
every position the model forgot in hybrid order: a sloppy reply can reorder
results but never lose one. The local CPU model never reranks; when all Groq
keys are exhausted the hybrid order is kept.

### 2.7 Explain: a fixed skeleton for an on-call reader

```text
Write Markdown with exactly these headings, each followed by 1-4 short bullet points:
## Purpose
## Inputs and outputs
## Calls and callers
(only names that appear in the chunk: methods it calls, classes it uses, who is likely to call it)
## Risks
(error paths, edge cases, security or data-loss concerns visible in the code)

Cite locations as `{file}:LINE` using the real line numbers above. Keep the whole answer under 250 words. No preamble, no closing remarks.
```

An optional `FOCUS QUESTION:` block narrows it ("When does this throw and what
should a caller do?" in the live check). The code is cut to 4,000 characters and
the reply to 700 tokens (`TOOL_CODE_CHARS`, `TOOL_MAX_TOKENS`), which keeps one
request inside the free tier's per-minute budget right after an `/api/ask`.

### 2.8 Refactor: a unified-diff contract

```text
Rules:
1. Propose exactly one focused change (readability, a guard, a clearer name, a small bug fix).
   Do not change behaviour unless the GOAL explicitly asks for it.
2. Touch only lines inside {start_line}-{end_line} of {file}; keep the file's indentation and style.
3. Output a unified diff against the path {file} whose hunk header uses the real line numbers above,
   e.g. "--- a/{file}", "+++ b/{file}", "@@ -{start_line},N +{start_line},M @@".
4. Return ONLY a JSON object with exactly these keys and no text around it:
   {"diff": "<unified diff as one JSON string, newlines escaped as \n>", "rationale": "<2-3 sentences: what changes, why it is safe, how to verify>"}
```

The header example is filled with the chunk's real path and start line, which
anchors the model to the right place. Without a goal the request says "Improve
readability or robustness without changing behaviour."
`generator.parse_refactor_reply` is lenient about the wrapper and strict about
the content: it accepts the JSON object (also inside a fence or after a
`<think>` block), salvages a JSON wrapper with unescaped newlines, or takes a
bare diff; it rejects any reply that does not start with a `---`, `+++`, `@@` or
`diff --git` header, or that never mentions the chunk's file name. A rejected
reply is an error, never shown as a fix. The UI labels the result "A proposal,
not an applied change", and the local CPU model is refused for refactoring
because it cannot finish a diff within the time limit.

In the live check the diff for `VerifyEntityLoaded.php` started with
`@@ -32,22 +32,22 @@`, the chunk's real start line, and passed the parser in
1,033 ms. It was not applied or tested.

### 2.9 The local-model prompt: smaller, plainer, shorter

```text
You are a codebase assistant for the Ushahidi PHP repository.
Answer the question in 3 to 5 short sentences of plain text, using ONLY the code below.
Name the file and the class or method that answer it. No JSON, no code blocks, no lists.

QUESTION: {question}

{code_blocks}ANSWER:
```

Two chunks of 700 characters and a 160-token reply (`OLLAMA_MAX_TOKENS`). The
small model is asked for plain text because a 3B model on a CPU handled the JSON
schema badly (section 3.3), and the short prompt cuts its prompt-reading time.
`generator.looks_degenerate` rejects junk (fewer than 4 words, more than 10%
non-Latin letters, a word repeated 4 or more times in a row, or very low word
variety); the page then shows the search results with a warning.

### 2.10 Reasoning-block stripping and defensive parsing

Reasoning models (the default `qwen/qwen3.8-27b`) may prefix a reply with
`<think>...</think>`. `llm.strip_reasoning` removes it, and an unterminated
`<think>` removes everything after it (the answer was cut off). Every parser
runs it first.

| reply | parser | tolerates | rejects |
|---|---|---|---|
| answer | `generator.parse_answer` | think block, code fences, text around the JSON | nothing: invalid JSON becomes plain text |
| answer (measurement) | `generator.answer_json_valid` | think block, one fence | anything that is not exactly one JSON object with `simple` and `technical` |
| rerank | `llm.parse_rerank_order` + `retrieval.apply_llm_order` | reasoning before the last line, missing, duplicate or out-of-range numbers | a reply without numbers on its last line (the hybrid order is kept) |
| refactor | `generator.parse_refactor_reply` | JSON, fenced JSON, broken JSON, bare diff | non-diffs and diffs for another file |
| local answer | `generator.looks_degenerate` | short plain text | junk, repetition, non-Latin output |
| Sourcegraph query | `sourcegraph.formulate_query_llm` | backticks, `QUERY:` prefix, explanation lines before the query | nothing: the repository filter is prepended when missing |

### 2.11 Decoding settings and token budgets

All clients use `temperature=0` (Groq, Ollama, and the Hugging Face router in
`compare_models.py`). That does not make the reranker deterministic: a later
live call for question 23 ranked a different file first than the measured run
(`reports/session-2026-10-07/README.md`).

| request | prompt size | reply cap |
|---|---|---|
| answer | 3 chunks of at most 4,000 chars, plus up to 6 history turns of 1,500 chars ("full prompt ~6.5K tokens", `generator.py` comment, 2026-10-21) | model default |
| rerank | 25 previews of 320 chars, about 3K tokens (`config.py` comment) | model default |
| explain, refactor | 1 chunk of at most 4,000 chars | 700 tokens |
| local answer | 2 chunks of 700 chars | 160 tokens |

The budgets follow the Groq free tier, about 8K input tokens and 1K output
tokens per minute and 200K tokens per day per key (`README.md`).

## 3. Before and after (from the git history)

### 3.1 Answer prompt: inherited version → `answer@v1` (commit `b71b0e0`, 2026-10-07)

Before (the inherited `generator.py`):

```text
SOURCE {i}
File: {r['source']}
...
CODE:
{r['content']}
...
3. You MUST format your entire response as a single, valid JSON object. Do NOT wrap it in markdown code blocks.
4. The JSON object must have exactly these keys:
   ...
   - "diagram_type": Specify "mermaid" if a visual diagram (flowchart, class, state) would help explain the architecture/flow. Otherwise, use null.
   - "diagram_code": If diagram_type is "mermaid", provide the raw Mermaid.js graph code here (no markdown wrappers). Otherwise, null.
   - "sources": An array of objects, each containing "file" (string path) and "context" (string, e.g., method or class name).
```

After (`answer@v1`, unchanged since):

```text
SOURCE {i}
File: {source} (lines {start_line}-{end_line})
...
CODE:
{content, cut to 4,000 chars + "...[CONTENT TRUNCATED FOR SIZE]..."}
...
3. When you mention code, cite it as SOURCE numbers, e.g. "(SOURCE 2)".
4. You MUST format your entire response as a single, valid JSON object. Do NOT wrap it in markdown code blocks.
5. The JSON object must have exactly these keys:
   ...
   - "diagram_type": Always "mermaid".
   - "diagram_code": ALWAYS provide raw Mermaid.js flowchart code (start with "graph TD", no markdown wrappers) ...
```

| change | reason |
|---|---|
| the model no longer returns `"sources"` | the evidence is the retrieved chunks, so the model cannot invent a file path that the UI would show as evidence |
| line ranges in every SOURCE header | citations and the UI evidence refer to the same lines |
| numbered citation rule | makes grounding checkable (`check_citations`, grounding badge) |
| diagram always requested, flowchart only, quoted labels | Mermaid render failures; a backup diagram covers the rest |
| code cut to 4,000 chars per chunk | three chunks stay inside the free-tier token budget |

No separate A/B numbers exist for this change: it shipped together with the
retrieval rebuild of that commit.

### 3.2 Reranker input: full code → 10 x 600 → 25 x 320 characters

The inherited reranker sent the full code of every result and asked for numbers
"separated by commas". The 2026-10-07 versions cut previews to 600 characters for
10 candidates, then to 320 characters for 25 candidates, and added "on a single
line" plus last-line parsing. The template text is the same in both measured
runs; only what is put into `{results}` changed (`RERANK_TOP_K`,
`RERANK_PREVIEW_CHARS`).

Full 33-question runs, same day, same model (`qwen/qwen3.8-27b`):

| configuration | MRR@10 | Hit@1 | Hit@3 | Hit@5 | source |
|---|---|---|---|---|---|
| hybrid ranking, no LLM | 0.610 | 51.5% | 66.7% | 75.8% | `reports/eval/2026-10-07-full-rerank25.json` |
| LLM rerank, 10 candidates x 600 chars | 0.803 | 75.8% | 81.8% | 84.8% | `reports/eval/2026-10-07-semantic-hybrid-llm.json` |
| LLM rerank, 25 candidates x 320 chars | **0.842** | **78.8%** | **84.8%** | **90.9%** | `reports/eval/2026-10-07-full-rerank25.json` |

On the 7-question subset (`reports/eval/rerank25-subset-run.log`, compared with
the morning run in `reports/session-2026-10-07/README.md`) the deeper window
moved the permission questions q23 from missing to rank 1, q28 from missing to
6, q30 from missing to 1 and q25 from 4 to 3, while the control questions q1,
q31 and q33 stayed at rank 1. Comparing the two full runs question by question
(counted from the two JSON files): 6 questions improved (q19 8 → 1, q23 missing
→ 1, q26 9 → 4, q27 2 → 1, q28 missing → 6, q30 missing → 1) and 4 got worse
(q8 1 → 5, q21 1 → 2, q25 4 → missing, q29 1 → 6). Caveats: one run per
configuration, and the reranker is not deterministic across calls
(section 2.11), so part of these moves may be run-to-run noise. The full run averaged 19.5 s per
question (a reasoning model over 25 candidates, on a CPU shared with an image
build); live answers that day took 2.5 to 5 s (`README.md`).

### 3.3 Local fallback: full JSON prompt → `local_answer@v1`

| | prompt | result |
|---|---|---|
| before | the full JSON answer prompt, reply cap 1,200 tokens | junk text: "TSA withinphonhaus底 cold ColdColdWithinwithin Within within within ..." (`reports/session-2026-10-07/job-logs/beh670gmc.log`) |
| after | `local_answer@v1`: plain text, 2 x 700 chars, 160 tokens, junk filter | a coherent 2-sentence answer naming `SislogController::incoming` in 85 s through the real API path (`reports/ollama-fallback-2026-10-07.log`) |

One call each, on the dev VM's CPU.

### 3.4 `answer@v1` → `answer@v2` → `answer@v3` (2026-10-21/22)

v2 adds only the `{history}` slot and rule 6 (section 2.5). One live call:
`answer@v2`, JSON valid on the raw reply, grounded on all 3 sources, 1,622 ms.
The benchmark has no multi-turn questions, so v1 and v2 have not been compared
on it.

v3 (2026-10-22) changes only the role line: the assistant is told which
repository and language the shown chunks come from ("the Ushahidi crisis-mapping
platform (PHP)", "this project's own code (Python)", or both), because the same
prompt now answers questions about two repositories. Measured with
`tools/compare_models.py` in the final live pass (see `reports/model-comparison-*.md`).

## 4. What is measured and what is not

| claim | evidence | sample |
|---|---|---|
| 25 x 320 reranking beats 10 x 600 (MRR@10 0.842 vs 0.803) | section 3.2 | 33 questions, one run each |
| `answer@v2` returns valid JSON and cites only shown sources | `reports/llm-layer-live-2026-10-21.md` | 1 call |
| `explain@v1` follows the four-heading skeleton (1,794 ms) | same | 1 call |
| `refactor@v1` returns a diff the parser accepts (1,033 ms) | same | 1 call |
| `local_answer@v1` gives coherent text where the JSON prompt gave junk | section 3.3 | 1 call each |

Not measured yet, with the command that produces it:

- **JSON validity, grounding and correct-file rate across models and
  questions.** Needs the app on port 8080 and Groq tokens; writes
  `reports/model-comparison-<date>.md` and `.json`:

  ```bash
  cd rag && python tools/compare_models.py                 # config.LLM_MODELS x 6 default questions
  cd rag && python tools/compare_models.py --models qwen/qwen3.8-27b,openai/gpt-oss-20b --questions 3,8,31 --pause 10
  ```

- **Reranking quality per model on all 33 questions** (same retrieval, only the
  reranking model changes; about 100K tokens per model according to the
  script's header): `scripts/model_evals.sh` from the repository root, which
  writes `reports/model-rerank-comparison-<date>.md`.
- **LLM query formulation for Sourcegraph:** `cd rag && python tools/sourcegraph_eval.py --llm`.
- **`answer@v1` vs `answer@v2` on follow-up questions:** no multi-turn benchmark
  exists yet.
- **Explain and refactor quality beyond one call:** no dataset exists yet.

## 5. Adding a new version and A/B testing it

1. **Add the template and its registry entry** in `rag/prompts.py`, next to the
   old version:

   ```python
   RERANK_V2 = RERANK_V1.replace(
       "6. Return the most relevant result first.",
       "6. For permission questions, prefer policy and authorizer classes.\n"
       "7. Return the most relevant result first.",
   )

   PROMPTS["rerank"]["v2"] = {          # or add it inside the PROMPTS literal
       "template": RERANK_V2,
       "purpose": "rerank v1 plus a rule for permission questions",
       "technique": "everything in v1; one domain heuristic",
       "since": "2026-10-28",            # date of the first measured run
   }
   ```

   (The extra rule is an illustration, not a tested proposal.)

2. **Know how the version is selected:**

   | prompt | selection |
   |---|---|
   | `rerank`, `explain`, `refactor`, `local_answer` | rendered without a version, so `prompts.DEFAULTS[name]` decides; changing the default switches every caller |
   | `answer` | `prompts.DEFAULTS["answer"]` (v3); `generator.answer_prompt(..., version="v1")` renders an older version for comparisons |
   | `query_formulation` | the text lives in `sourcegraph.formulate_query_llm` (which never imports `prompts`); change both and keep the sync test passing |

3. **Unit-test it without an LLM:** `cd rag && python -m pytest -q tests/test_prompts.py`
   (registry shape, rendering with the real fields), plus a contract assertion
   for the new rule.

4. **Measure both versions the same way and label the runs.** `evaluate.py` does
   not record the prompt version, so put it in `--label`:

   ```bash
   # reranker: needs the vector database and the embedding model, i.e. the Docker image
   # (see "Reproducing the numbers" in docs/rag-architecture-analysis.md); costs Groq tokens
   python evaluate.py --questions 23,25,28,30,1,31,33 --pause 25 --repo ushahidi --label "rerank@v1"
   #   set prompts.DEFAULTS["rerank"] = "v2", then:
   python evaluate.py --questions 23,25,28,30,1,31,33 --pause 25 --repo ushahidi --label "rerank@v2"

   # answer prompt: app running on port 8080 (retrieval only); --output takes a path without extension
   python tools/compare_models.py --models qwen/qwen3.8-27b --skip-rerank --questions 3,8,13,21,27,31 --output ../reports/answer-v1
   #   switch the version in generator.answer_prompt (the tool imports the code itself), then:
   python tools/compare_models.py --models qwen/qwen3.8-27b --skip-rerank --questions 3,8,13,21,27,31 --output ../reports/answer-v3
   ```

   Compare the `llm` rows of the two `evaluate.py` JSON files, or the JSON-valid,
   grounded and correct-file columns of the two comparison reports. Other useful
   flags: `evaluate.py --model`, `--rerank-top-k`; `compare_models.py --skip-answer`,
   `--candidates`, `--pause`.

5. **Check provenance in the running app.** `POST /api/ask` returns
   `prompt_version` (`answer@v3` or `local_answer@v2`; older versions only when requested), `llm_model`
   and `llm_provider`; `POST /api/explain` and `/api/refactor` return
   `prompt_version` and `llm_model`; `generator.last_prompt_version()` is the
   thread-local value the API reads; the UI shows the version chip on every
   answer and tool result.

6. **Save the reports under `reports/` before changing a default.** A version
   that was measured is never edited in place.

## 6. Tests that pin the prompt contracts

| test file | what it pins |
|---|---|
| `tests/test_prompts.py` | registry shape; render and version tags; unknown names and versions; missing fields; escaped JSON braces; verbatim field values; v1 citation and JSON rules; v2 keeps every v1 line; query-formulation text identical to `sourcegraph.QUERY_COOKBOOK`; wrappers render from the registry |
| `tests/test_llm_parsing.py` | `<think>` stripping; rerank parsing uses the last line only; previews truncated; answer parsing with fences and reasoning; plain-text fallback; junk detection; compact local prompt |
| `tests/test_generator_tools.py` | `answer_json_valid` true and false cases; citation extraction and grounding; history limits; v2 used with history; explain and refactor prompts, truncation and errors; refactor parser accepts JSON, fenced and bare diffs and rejects non-diffs; local model capped for explain and refused for refactor |

```bash
cd rag && python -m pytest -q tests/test_prompts.py tests/test_llm_parsing.py tests/test_generator_tools.py
```
