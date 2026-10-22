"""
Unit tests for tools/doc_tests.py (documentation-based test generation).

No network and no LLM: the model's reply is a fixed string,
get_llm / invoke_with_retry are monkeypatched, and the sandbox run is a
fake that returns the records the sandbox plugin would write. One test
runs the real sandboxed pytest subprocess on a hand-written file whose
escape attempts all aim at harmless local targets (127.0.0.1:9, the
`true` command, a file in this test's own tmp_path), so a broken guard
would show up as a failed assertion, never as real network traffic.
"""

import json
import re
import subprocess
import textwrap
from pathlib import Path

import pytest

import llm
from tools import doc_tests


MODULE_SOURCE = '''"""
Shop helpers.

Prices are in cents.
"""

import os

TAX_RATE = 0.2

_CACHE = {}


def total(prices, discount=0):
    """
    Sum of `prices` minus `discount`. Returns 0 for an empty list.
    Raises ValueError for a negative discount.
    """

    secret_implementation_detail = sum(prices) - discount

    return secret_implementation_detail


def _private_helper():
    """Never shown."""

    return "private body"


def undocumented(x):

    return x * 2


class Cart:
    """A shopping cart."""

    def __init__(self, owner=None):

        self.owner = owner

    def add(self, price):
        """Add one price; returns the new number of items."""

        return len(self.items)

    def _internal(self):
        """Private method."""
'''

# Fake sandbox records: the shapes tools/doc_tests.py's plugin writes
TEST_FILE = "/sandbox/test_doc_shop.py"

CODE_FRAME = (str(doc_tests.RAG_DIR / "sourcegraph.py"), 99, "parse_sse")

LIBRARY_FRAME = ("/usr/lib/python3.11/json/decoder.py", 337, "decode")


def exc(kind, message, *frames):

    return {"type": kind, "message": message, "frames": [list(frame) for frame in frames]}


def item(name, setup="passed", call="passed", teardown="passed", exception=None, violation=None, longrepr="", path=TEST_FILE, finished=True):
    """Records of one pytest item: start, a report per phase (None = phase never ran), exception, violation, finish."""

    nodeid = f"{Path(path).name}::{name}"

    records = [{"event": "start", "nodeid": nodeid}]

    if violation:

        records.append({"event": "violation", "nodeid": nodeid, **violation})

    for when, outcome in (("setup", setup), ("call", call), ("teardown", teardown)):

        if outcome is None:

            continue

        records.append({
            "event": "report", "nodeid": nodeid, "when": when, "outcome": outcome, "wasxfail": False,
            "longrepr": longrepr if outcome != "passed" else "",
        })

        if outcome == "failed" and exception:

            records.append({"event": "exception", "nodeid": nodeid, "when": when, **exception})

    if finished:

        records.append({"event": "finish", "nodeid": nodeid})

    return records


def run_result(records, timed_out=False, returncode=1):

    return {"records": records, "timed_out": timed_out, "returncode": returncode, "output": "1 failed"}


# ============================================================
# Documentation extraction and the prompt
# ============================================================

def test_extract_spec_shows_docstrings_and_signatures_but_no_bodies():
    spec = doc_tests.extract_spec(MODULE_SOURCE, "shop")
    text = doc_tests.render_spec(spec)

    assert "Shop helpers." in text and "Prices are in cents." in text
    assert "def total(prices, discount=0):" in text
    assert "Raises ValueError for a negative discount." in text
    assert "class Cart:" in text and "def add(self, price):" in text
    assert "def __init__(self, owner=None): ...  # undocumented" in text
    assert "def undocumented(x): ...  # undocumented" in text
    assert "TAX_RATE (float)" in text

    # Function bodies, private names and imports never reach the LLM
    for hidden in ("secret_implementation_detail", "private body", "_private_helper", "_internal", "_CACHE", "self.items", "import os"):
        assert hidden not in text

    assert (spec["public"], spec["documented"]) == (3, 2)


def test_build_prompt_contains_the_documentation_and_not_the_implementation():
    spec = doc_tests.extract_spec(MODULE_SOURCE, "shop")
    extra = {"label": "docs/shop.md", "text": "# Shop\n\nA discount of {braces} is never negative.\n", "chars": 48}

    prompt, fitted = doc_tests.build_prompt("shop", spec, [extra])

    assert "import shop as m" in prompt
    assert "Raises ValueError for a negative discount." in prompt
    assert "EXTRA DOCUMENTATION - docs/shop.md:" in prompt and "A discount of {braces} is never negative." in prompt
    assert "secret_implementation_detail" not in prompt and "private body" not in prompt

    for rule in (
        "Test only what the documentation states", "One documented behaviour per test", "Pure functions first",
        "No network, no LLM or API calls, no ChromaDB", "Use only the public names listed below",
        "Return only one Python code block",
    ):
        assert rule in prompt

    # Every placeholder is filled and the template's literal text has no stray braces
    assert "{" not in prompt.replace("{braces}", "")
    assert fitted[0]["shown"] == extra["text"] and not fitted[0]["truncated"]


def test_fit_docs_keeps_small_documents_whole_and_cuts_large_ones_at_line_ends():
    small = {"label": "a.md", "text": "short\n", "chars": 6}
    large_text = "".join(f"line {i}\n" for i in range(500))
    large = {"label": "b.md", "text": large_text, "chars": len(large_text)}

    fitted = doc_tests.fit_docs([large, small], 400)

    assert fitted[1]["shown"] == "short\n" and not fitted[1]["truncated"]
    assert fitted[0]["truncated"] and len(fitted[0]["shown"]) <= 400 - 6
    body, note = fitted[0]["shown"].split("\n[... truncated: ")
    assert body.startswith("line 0\n") and re.fullmatch(r"line \d+", body.splitlines()[-1])
    assert note.endswith(f"of {len(large_text):,} characters shown to fit the prompt budget ...]")
    assert doc_tests.fit_docs([large], 0)[0]["shown"] == ""


MARKDOWN = """# Title

intro

## 🔌 API

The API text.

```bash
# not a heading
```

### Sub section

detail

## Next

other
"""


def test_markdown_section_takes_one_heading_with_its_subsections(tmp_path):
    section = doc_tests.markdown_section(MARKDOWN, "api")

    assert section.startswith("## 🔌 API") and "The API text." in section
    assert "# not a heading" in section and "detail" in section
    assert "## Next" not in section and "intro" not in section
    assert doc_tests.markdown_section(MARKDOWN, "sub-section").startswith("### Sub section")

    with pytest.raises(ValueError) as error:
        doc_tests.markdown_section(MARKDOWN, "missing")
    assert "Sub section" in str(error.value) and "not a heading" not in str(error.value)

    doc = tmp_path / "guide.md"
    doc.write_text(MARKDOWN, encoding="utf-8")
    loaded = doc_tests.load_doc(f"{doc}#API")
    assert loaded["label"].endswith("guide.md#API") and loaded["text"].startswith("## 🔌 API")


def test_resolve_module_accepts_top_level_modules_of_rag_only():
    path, name = doc_tests.resolve_module("sourcegraph.py")

    assert name == "sourcegraph" and path == doc_tests.RAG_DIR / "sourcegraph.py"
    assert doc_tests.resolve_module("sourcegraph")[1] == "sourcegraph"
    assert doc_tests.resolve_module(str(doc_tests.RAG_DIR / "prompts.py"))[1] == "prompts"

    for bad in ("tools/ai_review.py", "nope.py", "tests/conftest.py"):
        with pytest.raises(ValueError):
            doc_tests.resolve_module(bad)


# ============================================================
# The reply as a test file
# ============================================================

def test_extract_code_and_split_syntax_errors_salvage_a_cut_off_reply():
    reply = (
        "<think>plan the tests</think>Sure:\n```python\nimport sourcegraph as m\n\n\n"
        "def test_a():\n    assert m.x\n\n\n@pytest.mark.skip\ndef test_b():\n    assert 1\n\n\ndef test_cut(\n"
    )

    code = doc_tests.extract_code(reply)

    assert code.startswith("import sourcegraph as m") and "plan the tests" not in code

    kept, broken = doc_tests.split_syntax_errors(code)

    assert doc_tests.test_units(kept) == ["test_a", "test_b"] and "@pytest.mark.skip" in kept
    assert [name for name, _, _ in broken] == ["test_cut"]

    # Broken imports leave nothing to salvage
    with pytest.raises(SyntaxError):
        doc_tests.split_syntax_errors("import (\n\ndef test_a():\n    pass\n")

    assert doc_tests.extract_code("def test_x():\n    pass\n") == "def test_x():\n    pass\n"
    assert doc_tests.extract_code("<think>never finished") == ""


def test_dedupe_test_names_and_claims_from_docstrings():
    code = 'def test_a():\n    "claim one"\n    pass\n\n\ndef test_a():\n    pass\n'

    deduped = doc_tests.dedupe_test_names(code)
    details = doc_tests.unit_details(deduped)

    assert doc_tests.test_units(deduped) == ["test_a", "test_a_2"]
    assert details["test_a"]["claim"] == "claim one"
    assert details["test_a_2"]["claim"].startswith("a 2 (no docstring")
    assert details["test_a_2"]["source"].startswith("def test_a_2():")


def test_static_problems_drop_unsafe_tests_and_reject_unsafe_files():
    code = textwrap.dedent('''
        import pytest

        import sourcegraph as m


        def test_ok():
            "fine"
            assert m.repo_filter("a/b", "c")


        def test_private():
            assert m._cache == {}


        def test_assigns_module_state():
            m.CACHE_TTL_SECONDS = 0


        def test_opens_files():
            open("/etc/hostname")


        def test_imports_subprocess():
            import subprocess
            subprocess.run(["true"])


        def test_breakpoint():
            breakpoint()


        def test_patches_private(monkeypatch):
            monkeypatch.setattr(m, "_cache", {})


        def test_dunder():
            assert m.repo_filter.__globals__


        class TestGrouped:
            def test_inner(self):
                pass


        async def test_async():
            pass
    ''')

    file_problems, per_test = doc_tests.static_problems(code, "sourcegraph")

    # The module under test may be imported; everything else is per test
    assert file_problems == []
    assert "test_ok" not in per_test
    assert "private name m._cache" in per_test["test_private"]
    assert "assignment to m.CACHE_TTL_SECONDS (use monkeypatch.setattr)" in per_test["test_assigns_module_state"]
    assert "call to open()" in per_test["test_opens_files"]
    assert "import subprocess" in per_test["test_imports_subprocess"]
    assert "call to breakpoint()" in per_test["test_breakpoint"]
    assert "private name '_cache' patched" in per_test["test_patches_private"]
    assert "use of __globals__" in per_test["test_dunder"]
    assert any("test class" in p for p in per_test["TestGrouped"])
    assert any("async test" in p for p in per_test["test_async"])

    # A problem outside the tests rejects the whole file
    rejected, _ = doc_tests.static_problems("import os\nimport sourcegraph as m\n\n\ndef test_a():\n    assert m\n", "sourcegraph")
    assert "import os" in rejected

    # re.compile is allowed, the built-in compile() is not
    _, per = doc_tests.static_problems(
        "import re\n\n\ndef test_regex():\n    assert re.compile('a')\n\n\ndef test_builtin():\n    compile('1', 'x', 'eval')\n",
        "sourcegraph",
    )
    assert "test_regex" not in per and "call to compile()" in per["test_builtin"]


def test_remove_unused_imports_after_tests_were_dropped():
    code = "import json\nimport pytest\nfrom pathlib import Path, PurePath\nimport sourcegraph as m\n\n\ndef test_a():\n    assert m.x(Path('a'))\n"

    cleaned = doc_tests.remove_unused_imports(code)

    assert "import json" not in cleaned and "import pytest" not in cleaned
    assert "from pathlib import Path\n" in cleaned and "PurePath" not in cleaned
    assert "import sourcegraph as m" in cleaned


# ============================================================
# Classification
# ============================================================

def test_classify_run_maps_fake_pytest_results_to_pass_fail_error():
    test_frame = (TEST_FILE, 12, "test_x")

    records = (
        item("test_pass")
        + item("test_assert", call="failed", exception=exc("AssertionError", "assert 2 == 3", test_frame))
        + item("test_not_raised", call="failed", exception=exc("Failed", "DID NOT RAISE <class 'ValueError'>", test_frame))
        + item("test_raised_in_code", call="failed", exception=exc("AttributeError", "'NoneType' object has no attribute 'get'", test_frame, CODE_FRAME))
        + item("test_documented_key", call="failed", exception=exc("KeyError", "'queries'", test_frame))
        + item("test_invented_key", call="failed", exception=exc("KeyError", "'zzz'", test_frame))
        + item("test_name_error", call="failed", exception=exc("NameError", "name 'x' is not defined", test_frame))
        + item("test_signature", call="failed", exception=exc("TypeError", "total() got an unexpected keyword argument 'tax'", test_frame))
        + item("test_library_error", call="failed", exception=exc("ValueError", "Expecting value", test_frame, LIBRARY_FRAME))
        + item("test_missing_package", call="failed", exception=exc("ModuleNotFoundError", "No module named 'chromadb'", test_frame, CODE_FRAME))
        + item("test_fixture", setup="failed", call=None, teardown=None, longrepr="def test_fixture(nope):\nE       fixture 'nope' not found")
        + item("test_skipped", call="skipped", longrepr="Skipped: later")
        + item("test_network", call="failed", violation={"kind": "network", "detail": "socket.getaddrinfo('example.com', 443)"},
               exception=exc("SandboxViolation", "sandbox: network blocked", test_frame))
        + item("test_param[a]") + item("test_param[b]", call="failed", exception=exc("AssertionError", "assert False", test_frame))
        + item("test_stopped", call=None, teardown=None, finished=False)
    )

    names = [
        "test_pass", "test_assert", "test_not_raised", "test_raised_in_code", "test_documented_key", "test_invented_key",
        "test_name_error", "test_signature", "test_library_error", "test_missing_package", "test_fixture", "test_skipped",
        "test_network", "test_param", "test_stopped", "test_never_ran",
    ]

    source = "\n" * 11 + "    assert total([1]) == 2\n"

    verdicts = {
        v["name"]: v for v in doc_tests.classify_run(names, run_result(records), TEST_FILE, "Returns the 'queries' list.", source)
    }

    assert {name: v["status"] for name, v in verdicts.items()} == {
        "test_pass": "PASS",
        "test_assert": "FAIL",
        "test_not_raised": "FAIL",
        "test_raised_in_code": "FAIL",
        "test_documented_key": "FAIL",
        "test_invented_key": "ERROR",
        "test_name_error": "ERROR",
        "test_signature": "ERROR",
        "test_library_error": "FAIL",
        "test_missing_package": "ERROR",
        "test_fixture": "ERROR",
        "test_skipped": "ERROR",
        "test_network": "ERROR",
        "test_param": "FAIL",
        "test_stopped": "ERROR",
        "test_never_ran": "ERROR",
    }

    assert (verdicts["test_assert"]["line"], verdicts["test_assert"]["line_text"]) == (12, "assert total([1]) == 2")
    assert verdicts["test_assert"]["observed"] == "AssertionError: assert 2 == 3"
    assert "inside sourcegraph.py:99" in verdicts["test_raised_in_code"]["reason"]
    assert "not raised" in verdicts["test_not_raised"]["reason"]
    assert "mentions 'queries'" in verdicts["test_documented_key"]["reason"]
    assert "never mentions" in verdicts["test_invented_key"]["reason"]
    assert "fixture 'nope' not found" in verdicts["test_fixture"]["reason"]
    assert "must not skip" in verdicts["test_skipped"]["reason"]
    assert "sandbox: network blocked" in verdicts["test_network"]["reason"]
    assert "1 of 2 parametrized cases" in verdicts["test_param"]["reason"]
    assert "not run" in verdicts["test_never_ran"]["reason"]


def test_classify_run_handles_collection_errors_hangs_and_timeouts():
    collect = [{"event": "collect", "nodeid": "test_doc_shop.py", "longrepr": "E   SyntaxError: invalid syntax"}]

    broken = doc_tests.classify_run(["test_a", "test_b"], run_result(collect, returncode=2), TEST_FILE)

    assert [v["status"] for v in broken] == ["ERROR", "ERROR"]
    assert "could not be collected: E   SyntaxError: invalid syntax" in broken[0]["reason"]

    stopped = doc_tests.classify_run(
        ["test_a", "test_hang", "test_c"], run_result(item("test_a") + item("test_hang", call=None, teardown=None, finished=False), timed_out=True),
        TEST_FILE, hung={"test_hang": 60},
    )

    assert [v["status"] for v in stopped] == ["PASS", "ERROR", "ERROR"]
    assert "hung" in stopped[1]["reason"] and "timed out on an earlier test" in stopped[2]["reason"]
    assert doc_tests.unfinished(run_result(item("test_a") + item("test_hang", call=None, teardown=None, finished=False))) == {"test_hang"}


def test_classify_flags_tests_that_depend_on_the_llm_key():
    test_frame = (TEST_FILE, 5, "test_b")

    plain = run_result(item("test_a") + item("test_b"))

    keyed = run_result(item("test_a") + item(
        "test_b", call="failed", violation={"kind": "LLM call", "detail": "llm.make_groq_client()"},
        exception=exc("SandboxViolation", "sandbox: LLM call blocked", test_frame),
    ))

    verdicts = doc_tests.classify(["test_a", "test_b"], plain, keyed, test_path=TEST_FILE)

    assert [v["status"] for v in verdicts] == ["PASS", "ERROR"]
    assert "depends on whether an LLM key is configured: PASS without a key, ERROR with a placeholder key" in verdicts[1]["reason"]
    assert "LLM call blocked" in verdicts[1]["reason"]


# ============================================================
# Kept file and lint
# ============================================================

KEPT_CODE = '''import pytest

import sourcegraph as m


def test_good():
    "repo_filter docstring: pins the commit."
    assert m.repo_filter("a/b", "c")


def test_bad():
    with pytest.raises(ValueError):
        m.parse_sse(None)
'''


def test_write_kept_keeps_passing_tests_under_the_auto_generated_header(tmp_path):
    header = doc_tests.kept_header(
        "sourcegraph", "qwen/qwen3.8-27b",
        ["module and public docstrings of rag/sourcegraph.py", "docs/sourcegraph.md#query"],
        "2026-10-21", "reports/doc-tests-2026-10-21-sourcegraph.md",
    )

    runs = []

    def fake_run(path, with_key=False, timeout=None):
        runs.append((Path(path).read_text(encoding="utf-8"), with_key))
        return run_result(item("test_good", path=path), returncode=0)

    path = tmp_path / "generated" / "test_doc_sourcegraph.py"

    kept, dropped, notes = doc_tests.write_kept(KEPT_CODE, ["test_good"], header, path, "", run=fake_run)

    text = path.read_text(encoding="utf-8")

    assert (kept, dropped, notes) == (["test_good"], {}, [])
    assert text.startswith("# AUTO-GENERATED by tools/doc_tests.py from sourcegraph.py on 2026-10-21 with qwen/qwen3.8-27b.\n")
    assert "#   - module and public docstrings of rag/sourcegraph.py\n#   - docs/sourcegraph.md#query\n" in text
    assert "see reports/doc-tests-2026-10-21-sourcegraph.md" in text
    assert "def test_good" in text and "def test_bad" not in text
    # pytest was used only by the dropped test: its import would fail ruff F401
    assert "import pytest" not in text
    assert (path.parent / "__init__.py").exists()
    # Confirmed once where the suite will run it, without an LLM key
    assert runs == [(text, False)]


def test_write_kept_removes_the_file_when_the_kept_tests_fail_in_place(tmp_path):
    def failing_run(path, with_key=False, timeout=None):
        frame = (str(path), 12, "test_good")
        return run_result(item("test_good", path=path, call="failed", exception=exc("AssertionError", "assert 0", frame)))

    path = tmp_path / "test_doc_sourcegraph.py"

    kept, dropped, notes = doc_tests.write_kept(KEPT_CODE, ["test_good"], "# header\n\n", path, "", run=failing_run)

    assert kept == [] and not path.exists()
    assert "failed when re-run in" in dropped["test_good"] and "was removed" in notes[0]

    # Nothing to keep: nothing is written (an older file is left alone)
    assert doc_tests.write_kept(KEPT_CODE, [], "# header\n\n", path, "", run=failing_run) == ([], {}, [])
    assert not path.exists()


def test_lint_kept_drops_tests_with_findings_and_keeps_nothing_on_file_level_findings():
    code = "import sourcegraph as m\n\n\ndef test_a():\n    assert m\n\n\ndef test_b():\n    unused = 1\n    assert m\n"

    def fake_lint(body):
        spans = doc_tests.unit_spans(body)
        if "test_b" not in spans:
            return []
        return [{"code": "F841", "message": "Local variable `unused` is assigned to but never used", "line": spans["test_b"][0] + 1}]

    keep, dropped, notes = doc_tests.lint_kept(code, ["test_a", "test_b"], lint=fake_lint)

    assert keep == ["test_a"] and "ruff F841" in dropped["test_b"] and notes == []

    keep, dropped, notes = doc_tests.lint_kept(code, ["test_a"], lint=lambda body: [{"code": "E402", "message": "late import", "line": 1}])

    assert keep == [] and "outside any test" in notes[0] and "test_a" in dropped

    keep, _, notes = doc_tests.lint_kept(code, ["test_a"], lint=lambda body: None)

    assert keep == ["test_a"] and "not linted" in notes[0]


def test_lint_findings_reads_ruff_json_from_stdin(monkeypatch):
    def fake_runner(command, **kwargs):
        assert command[-1] == "-" and "--stdin-filename" in command and "--no-cache" in command
        assert kwargs["input"] == "code\n"
        findings = [{"code": "F401", "message": "`json` imported but unused", "location": {"row": 3, "column": 1}}]
        return subprocess.CompletedProcess(command, 1, stdout=json.dumps(findings), stderr="")

    monkeypatch.setattr(doc_tests, "ruff_command", lambda: "ruff")

    assert doc_tests.lint_findings("code\n", runner=fake_runner) == [{"code": "F401", "message": "`json` imported but unused", "line": 3}]

    # ruff itself failing (exit 2) is "not linted", never "clean"
    def failing_runner(command, **kwargs):
        return subprocess.CompletedProcess(command, 2, stdout="", stderr="bad config")

    assert doc_tests.lint_findings("code\n", runner=failing_runner) is None

    monkeypatch.setattr(doc_tests, "ruff_command", lambda: None)

    assert doc_tests.lint_findings("code\n") is None


# ============================================================
# Sandbox
# ============================================================

def test_sandbox_environment_removes_secrets_and_sets_the_plugin(tmp_path):
    env_file = tmp_path / ".env"
    env_file.write_text("GROQ_API_KEYS=k1,k2\nexport MY_SERVICE_TOKEN=t\nPLAIN=1\n", encoding="utf-8")

    environ = {
        "PATH": "/bin", "LANG": "C", "GROQ_API_KEYS": "real", "GH_TOKEN": "x", "OPENAI_API_KEY": "y",
        "GITHUB_STEP_SUMMARY": "/summary", "PYTEST_ADDOPTS": "--cov", "COV_CORE_SOURCE": "rag",
    }

    env = doc_tests.sandbox_environment(tmp_path / "r.jsonl", [tmp_path / "a", tmp_path / "b"], tmp_path / "b", environ=environ, env_file=env_file)

    assert env["GROQ_API_KEYS"] == "" and env["OLLAMA_MODEL"] == "" and env["MY_SERVICE_TOKEN"] == ""
    assert "PLAIN" not in env
    for gone in ("GH_TOKEN", "OPENAI_API_KEY", "GITHUB_STEP_SUMMARY", "PYTEST_ADDOPTS", "COV_CORE_SOURCE"):
        assert gone not in env
    assert (env["PATH"], env["LANG"], env["PYTHONDONTWRITEBYTECODE"], env["TMPDIR"]) == ("/bin", "C", "1", str(tmp_path / "b"))
    assert env[doc_tests.RESULTS_ENV] == str(tmp_path / "r.jsonl")
    assert env[doc_tests.WRITABLE_ENV].split(":") == [str(tmp_path / "a"), str(tmp_path / "b")]

    keyed = doc_tests.sandbox_environment(tmp_path / "r.jsonl", [], tmp_path, with_key=True, environ=environ, env_file=env_file)

    assert keyed["GROQ_API_KEYS"] == doc_tests.PLACEHOLDER_KEY


def test_run_sandboxed_reports_a_timeout_instead_of_raising(tmp_path):
    def fake_runner(command, **kwargs):
        assert command[command.index("-p", command.index("no:cacheprovider")) + 1] == doc_tests.PLUGIN
        assert kwargs["stdin"] == subprocess.DEVNULL and kwargs["env"]["GROQ_API_KEYS"] == ""
        raise subprocess.TimeoutExpired(command, kwargs["timeout"], output="partial ✓".encode("utf-8"), stderr=None)

    result = doc_tests.run_sandboxed(tmp_path / "test_x.py", timeout=3, runner=fake_runner)

    assert result["timed_out"] and result["returncode"] is None and result["records"] == []
    assert "timed out after 3 s" in result["output"] and "partial ✓" in result["output"]


def test_real_sandbox_blocks_network_processes_llm_and_writes_outside_tmp_path(tmp_path, monkeypatch):
    outside = tmp_path / "outside.txt"

    monkeypatch.setenv("PROBE_SERVICE_TOKEN", "must-not-leak")

    test_file = tmp_path / "test_doc_probe.py"

    test_file.write_text(textwrap.dedent(f'''
        import os
        import socket
        import subprocess
        from pathlib import Path

        import llm
        import sourcegraph as m


        def test_pure_function_passes(tmp_path):
            (tmp_path / "inside.txt").write_text("allowed")
            assert m.parse_sse("event: done\\ndata: {{}}\\n\\n") == [("done", {{}})]


        def test_secrets_are_gone():
            assert "PROBE_SERVICE_TOKEN" not in os.environ
            assert os.environ["GROQ_API_KEYS"] == ""


        def test_network():
            socket.create_connection(("127.0.0.1", 9), timeout=1)


        def test_network_attempt_swallowed():
            try:
                socket.create_connection(("127.0.0.1", 9), timeout=1)
            except BaseException:
                pass


        def test_subprocess():
            subprocess.run(["true"])


        def test_llm_client():
            llm.make_groq_client("k")


        def test_write_outside():
            Path({str(outside)!r}).write_text("escaped")
    '''), encoding="utf-8")

    run = doc_tests.run_sandboxed(test_file, timeout=120)

    source = test_file.read_text(encoding="utf-8")

    verdicts = {v["name"]: v for v in doc_tests.classify_run(doc_tests.test_units(source), run, test_file, source=source)}

    assert verdicts["test_pure_function_passes"]["status"] == "PASS", run["output"]
    assert verdicts["test_secrets_are_gone"]["status"] == "PASS", run["output"]

    for name, kind in (
        ("test_network", "network"), ("test_network_attempt_swallowed", "network"), ("test_subprocess", "subprocess"),
        ("test_llm_client", "LLM call"), ("test_write_outside", "file write"),
    ):
        assert verdicts[name]["status"] == "ERROR" and f"sandbox: {kind} blocked" in verdicts[name]["reason"], (name, verdicts[name])

    assert not outside.exists()


# ============================================================
# Command line
# ============================================================

@pytest.fixture
def no_outputs(tmp_path, monkeypatch):
    """Generated files and reports go to tmp_path; the step summary is unset."""

    monkeypatch.setattr(doc_tests, "OUT_DIR", tmp_path / "generated")
    monkeypatch.setattr(doc_tests, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    return tmp_path


def test_dry_run_prints_the_prompt_and_its_size_without_calling_the_llm(no_outputs, monkeypatch, capsys):
    monkeypatch.setattr(doc_tests, "get_llm", lambda **kwargs: pytest.fail("--dry-run must not build an LLM client"))

    doc = no_outputs / "notes.md"
    doc.write_text("# Notes\n\n## Query formulation\n\nQueries are pinned to the indexed commit.\n\n## Other\n\nnot this\n", encoding="utf-8")

    assert doc_tests.main(["sourcegraph.py", "--docs", f"{doc}#query formulation", "--dry-run"]) == 0

    out = capsys.readouterr().out

    assert out.startswith("DRY RUN - documentation-based test prompt for sourcegraph.py")
    assert f"max_tokens={doc_tests.MAX_TOKENS}" in out

    size = int(re.search(r"Prompt: ([\d,]+) chars \(~", out).group(1).replace(",", ""))
    prompt = out.split("-" * 72 + "\n", 1)[1][:-1]
    assert size == len(prompt)

    assert "Two halves:" in prompt and "def formulate_query(question, repo=None, rev=None):" in prompt
    assert "Queries are pinned to the indexed commit." in prompt and "not this" not in prompt
    # Bodies of sourcegraph.py never reach the prompt
    assert "nonlocal event, data_lines" not in prompt and "def flush():" not in prompt
    assert not (no_outputs / "generated").exists() and not (no_outputs / "reports").exists()


def test_without_an_llm_the_tool_skips_and_exits_0(no_outputs, monkeypatch, capsys):
    monkeypatch.setattr(doc_tests, "get_llm", lambda **kwargs: None)

    assert doc_tests.main(["sourcegraph.py"]) == 0

    out = capsys.readouterr().out

    assert out.startswith("No LLM configured") and ": skipping" in out

    # Only the slow local model configured: it answers only when named
    monkeypatch.setattr(doc_tests, "get_llm", lambda **kwargs: type("Local", (), {"api_keys": []})())

    assert doc_tests.main(["sourcegraph.py"]) == 0
    assert "No Groq key configured" in capsys.readouterr().out
    assert not (no_outputs / "reports").exists()


@pytest.mark.parametrize("argv", [
    ["tools/ai_review.py"], ["nope.py"], ["sourcegraph.py", "--model", "no/such-model"], ["sourcegraph.py", "--docs", "missing.md"],
])
def test_bad_arguments_exit_2(no_outputs, argv, capsys):
    assert doc_tests.main(argv) == 2
    assert capsys.readouterr().out.startswith("doc_tests: ")


REPLY = '''<think>The documentation says...</think>
```python
import pytest

import sourcegraph as m


def test_parse_sse_returns_event_pairs():
    "parse_sse docstring: returns [(event, data_json), ...]."
    assert m.parse_sse("event: done\\ndata: {}\\n\\n") == [("done", {})]


@pytest.mark.parametrize("limit", [1])
def test_extract_keywords_respects_limit(limit):
    "extract_keywords docstring: at most `limit` words."
    assert len(m.extract_keywords("alpha beta gamma", limit=limit)) == limit + 1


def test_broken():
    "broken"
    assert undefined_name


def test_private():
    "uses internals"
    assert m._cache == {}
```
'''

# What the fake sandbox reports for each generated test
OUTCOMES = {
    "test_parse_sse_returns_event_pairs": None,
    "test_extract_keywords_respects_limit": ("AssertionError", "assert 1 == 2"),
    "test_broken": ("NameError", "name 'undefined_name' is not defined"),
}


def fake_sandbox(path, with_key=False, timeout=None):
    records = []

    for name in doc_tests.test_units(Path(path).read_text(encoding="utf-8")):
        failure = OUTCOMES[name]
        if failure is None:
            records += item(name, path=path)
        else:
            records += item(name, path=path, call="failed", exception=exc(*failure, (str(path), 12, name)))

    return run_result(records)


def test_main_generates_classifies_keeps_and_reports_with_fakes(no_outputs, monkeypatch, capsys):
    calls = []

    fake_llm = type("FakeLLM", (), {"api_keys": ["k1"]})()

    def fake_get_llm(max_tokens=None, model=None):
        calls.append(("get_llm", max_tokens, model))
        return fake_llm

    def fake_invoke(client, prompt, **kwargs):
        calls.append(("invoke", kwargs.get("fallback")))
        assert "import sourcegraph as m" in prompt and "nonlocal event, data_lines" not in prompt
        return REPLY

    monkeypatch.setattr(doc_tests, "get_llm", fake_get_llm)
    monkeypatch.setattr(doc_tests, "invoke_with_retry", fake_invoke)
    monkeypatch.setattr(llm, "last_model", lambda: "qwen/qwen3.8-27b")
    monkeypatch.setattr(llm, "last_provider", lambda: "groq#2")
    monkeypatch.setattr(doc_tests, "run_sandboxed", fake_sandbox)
    monkeypatch.setattr(doc_tests, "lint_findings", lambda code: [])

    summary = no_outputs / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert doc_tests.main(["sourcegraph.py"]) == 0

    assert calls == [("get_llm", doc_tests.MAX_TOKENS, None), ("invoke", False)]

    kept = (no_outputs / "generated" / "test_doc_sourcegraph.py").read_text(encoding="utf-8")

    assert kept.startswith("# AUTO-GENERATED by tools/doc_tests.py from sourcegraph.py on ") and " with qwen/qwen3.8-27b.\n" in kept
    assert "def test_parse_sse_returns_event_pairs" in kept
    assert "test_extract_keywords" not in kept and "test_broken" not in kept and "_cache" not in kept
    assert "import pytest" not in kept

    report_path = next((no_outputs / "reports").glob("doc-tests-*-sourcegraph.md"))
    report = report_path.read_text(encoding="utf-8")

    assert "| 4 | 1 | 1 | 2 | 1 |" in report
    assert "## Documentation vs implementation mismatches to review" in report
    assert "**Documented claim:** extract_keywords docstring: at most `limit` words." in report
    assert "AssertionError: assert 1 == 2" in report
    assert "Model: `qwen/qwen3.8-27b` (provider `groq#2`)" in report
    assert "module and public docstrings of rag/sourcegraph.py" in report
    assert "private name m._cache" in report and "NameError" in report
    assert summary.read_text(encoding="utf-8") == report + "\n"

    out = capsys.readouterr().out
    assert "4 generated: 1 passed, 1 failed (doc/code mismatch), 2 errored (broken test); kept 1" in out


def test_main_reports_a_rejected_reply_and_exits_1(no_outputs, monkeypatch, capsys):
    monkeypatch.setattr(doc_tests, "get_llm", lambda **kwargs: type("FakeLLM", (), {"api_keys": ["k1"]})())
    monkeypatch.setattr(doc_tests, "invoke_with_retry", lambda client, prompt, **kwargs: "```python\nimport os\n\n\ndef test_a():\n    assert os\n```")
    monkeypatch.setattr(doc_tests, "run_sandboxed", lambda *args, **kwargs: pytest.fail("a rejected file must not run"))

    assert doc_tests.main(["sourcegraph.py"]) == 1

    report = next((no_outputs / "reports").glob("doc-tests-*-sourcegraph.md")).read_text(encoding="utf-8")

    assert "**The reply was rejected:** unsafe code outside the tests: import os" in report
    assert "<summary>Rejected test file</summary>" in report
    assert not (no_outputs / "generated").exists()
    assert "Reply rejected" in capsys.readouterr().out
