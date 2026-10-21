# Evaluating AI-based testing tools

Course topic: *"Evaluate AI-based testing tools (e.g., CodiumAI, Codeium) for coverage and
usefulness."* This page describes the AI testing tools built into this project, how they were
measured, and what the numbers say. Every figure comes from a saved report in `reports/`.

## 1. The tools

| Tool | Role (commercial equivalent) | What it does | Kept in the suite? |
|---|---|---|---|
| `rag/tools/generate_tests.py` | Code-based test generation (CodiumAI / Qodo, Codeium) | The LLM reads a module's source and writes pytest regression tests; the tests run against the real code and only passing ones are kept in `rag/tests/generated/` | Yes, 48 tests |
| `rag/tools/generate_tests.py --uncovered` | Coverage-guided generation | Reads a coverage JSON and tells the model which functions still have uncovered lines (and shows their source for long modules) | Same mechanism |
| `rag/tools/doc_tests.py` | Documentation-based test generation (CO3) | The model sees only docstrings, signatures and Markdown docs, never the implementation, and writes tests of the *documented* behaviour; failures point at doc/code mismatches | Passing tests only |
| `rag/tools/ai_review.py` | AI code review (Sweep / Copilot review) | Reviews a diff and returns findings with severity and a suggested fix; advisory, posted on pull requests in CI | n/a |
| `rag/tools/ai_fix.py` | Issue-to-patch (Sweep.dev) | Retrieves the relevant code, asks for a unified diff, applies it in a scratch git worktree and runs the test suite there | n/a |

We did not run the commercial products themselves: CodiumAI (now Qodo) and Codeium are IDE
products tied to accounts, and Sweep's GitHub bot has been discontinued. The tools above
rebuild the core loop of each (generate → execute → keep what passes, or review → triage)
so it can be measured on this codebase with the same Groq models the assistant uses.

## 2. How usefulness was measured

1. **Pass rate of generated tests**: how many generated tests survive execution against the real code.
2. **Line coverage with and without the generated tests** (`scripts/coverage.sh`, pytest-cov):
   the full unit suite, the suite without `tests/generated/`, and the generated tests alone.
3. **Overlap**: how many of the statements the generated tests execute are already executed by
   the hand-written tests (a test that only re-covers covered lines adds no coverage, though it
   can still catch a changed result).
4. **Review precision**: how many AI review findings a person judged real and acted on.

## 3. Results

### Generated regression tests (2026-10-07, `qwen/qwen3.8-27b`)

48 of 50 generated tests passed and were kept (96%) across 7 modules
(`reports/generated-tests-2026-10-07.md`).

### Coverage (2026-10-21, `reports/coverage-2026-10-21.md`)

| Run | Tests | Line coverage of `rag/` (4,330 statements) |
|---|---|---|
| Full unit suite | 488 | **91.7%** (3,972 covered) |
| Without the generated tests | 440 | **91.7%** (3,971 covered) |
| Generated tests alone | 48 | 12.6% (547 covered) |

- The 48 generated tests add **one** covered statement (`generator.py` line 191).
- Of the 547 statements they execute, **546 (99.8%)** are also executed by the hand-written tests.
- For 6 of the 7 modules they targeted, they cover no line the hand-written tests miss.

### AI review (`reports/ai-review-2026-10-07.md`, `reports/ai-review-2026-10-07-keychain.md`)

| Review | Findings | Acted on |
|---|---|---|
| Phase-2 diff (27 files) | 16 | 7 |
| Key-chain / deployment diff (20 files) | 17 | 5 |

Real findings included a crash on relative output paths in `evaluate.py`, a missing
`copyAnswer` function in the UI and the bypassable substring safety filter in
`generate_tests.py`. Rejected findings were mostly style preferences, hardcoded paths in
one-off session scripts, or concerns already handled elsewhere.

## 4. What the numbers mean

- **High pass rate, low added coverage.** The generator is good at producing *correct* tests
  (96% passed) but, on this codebase, they mostly re-test what the hand-written suite already
  covers. By design they can only reach pure helpers: the import allow-list excludes ChromaDB,
  torch, the network and subprocesses, and the prompt forbids the retriever and LLM calls. The
  code that most needs tests (database-backed retrieval, the key chain, ingestion, API handlers)
  is out of their reach, and in 2026-10 the hand-written suite was extended to cover it.
- **Their real value is as a second oracle.** A generated test pins concrete expected values
  (for example a rounded score or a sanitised Mermaid label). A behaviour change fails it even
  where line coverage cannot tell the difference, so they are a cheap regression net, not a
  coverage tool.
- **Coverage-guided generation is the right next step.** `--uncovered` targets exactly the
  functions with missing lines. It was implemented and unit-tested; a live round is a single
  command (below).
- **AI review needs a human filter.** About a third of the findings were acted on. The useful
  ones were concrete (crash paths, missing functions, unsafe filters); the CI job is therefore
  advisory and never blocks a merge.

## 5. Limitations

- One model (`qwen/qwen3.8-27b`) generated all tests; other models may differ.
- Coverage counts executed lines, not checked behaviour; mutation testing would measure the
  oracle value of the generated tests more directly.
- In 2026-10-07 the generator saw at most the first 14,000 characters of a module; it now adds
  the source of the targeted functions for long modules.
- Generated tests are kept only if they pass on the current code, so they encode current
  behaviour, including any existing bug.

## 6. Reproduce

```bash
scripts/coverage.sh                                     # coverage with / without / only generated tests
cd rag
python tools/generate_tests.py --changed                # tests for modules changed vs origin/main
python tools/generate_tests.py --all --uncovered ../reports/coverage/without-generated.json
python tools/ai_review.py --base HEAD~1                 # review the last commit's diff
python tools/ai_fix.py --issue "..." --repo self        # issue -> patch in .ai-fix/<slug>
```
