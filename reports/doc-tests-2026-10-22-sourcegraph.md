# Documentation-based tests - `sourcegraph.py` (2026-10-22 00:58)

Command (from `rag/`): `python tools/doc_tests.py sourcegraph.py --docs '../docs/sourcegraph.md#4. Natural-language query formulation'`

The LLM saw only the documentation listed below - the module docstring, the public signatures and their docstrings (extracted with `ast`; function bodies were not shown) and the extra Markdown - and wrote tests for what it promises. The tests ran against the real code in a sandboxed pytest (no network, no LLM, no subprocesses, file writes only in tmp_path, no secrets), once without and once with a placeholder LLM key.

Model: `qwen/qwen3.8-27b` (provider `groq#1`); prompt 17,971 chars (~4,492 tokens), reply capped at 1400 tokens, answered in 16.9 s.

## Documentation used

- module and public docstrings of rag/sourcegraph.py (16 public functions/classes, 12 with a docstring; 25 public constants, names only)
- docs/sourcegraph.md#4. Natural-language query formulation (8,411 of 9,083 chars, truncated to the prompt budget)

## Result

| generated | passed | failed (doc/code mismatch) | errored (broken test) | kept |
|---:|---:|---:|---:|---:|
| 8 | 7 | 1 | 0 | 7 |

Kept: `rag/tests/generated/test_doc_sourcegraph.py` (7 test(s)).

## Documentation vs implementation mismatches to review

Each item is a documented claim the code does not satisfy: fix the documentation or the code. These tests are not in the suite.

### 1. `test_parse_sse_joins_data_lines`

**Documented claim:** parse_sse docstring: data lines of one event are joined with newlines before JSON decoding.

**Observed behaviour:** the assertion on the documented behaviour failed (test line 64: `assert data == {"a": 1, "b": 2}`).

```text
AssertionError: assert '{"a": 1}\n{"b": 2}' == {'a': 1, 'b': 2}
```

<details><summary>Generated test</summary>

```python
def test_parse_sse_joins_data_lines():
    "parse_sse docstring: data lines of one event are joined with newlines before JSON decoding."
    sse_text = "event: match\ndata: {\"a\": 1}\ndata: {\"b\": 2}\n\n"
    result = m.parse_sse(sse_text)
    assert len(result) == 1
    event, data = result[0]
    assert event == "match"
    assert data == {"a": 1, "b": 2}
```

</details>

## Passing tests

| test | documented claim | kept |
|---|---|---|
| `test_scope_filter_returns_expected_string` | scope_filter docstring: returns the exact scope filter string. | yes |
| `test_repo_filter_default_repo_and_rev` | repo_filter docstring: returns repo filter for default repo and rev. | yes |
| `test_extract_identifiers_drops_one_letter_parts` | extract_identifiers docstring: one-letter parts are dropped. | yes |
| `test_extract_identifiers_keeps_code_names` | extract_identifiers docstring: names written as code are kept even if English words. | yes |
| `test_extract_keywords_limit_default` | extract_keywords docstring: at most limit keywords, default 4. | yes |
| `test_formulate_query_returns_dict_with_keys` | formulate_query docstring: returns dict with specific keys. | yes |
| `test_formulate_query_definition_intent` | formulate_query docstring: definition intent for identifier with strong definition word. | yes |
