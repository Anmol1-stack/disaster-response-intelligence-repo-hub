"""
Auto-generate regression tests (CodiumAI-style safety net).

For each Python module given, the LLM writes pytest tests for the
module's pure functions. The tests are run immediately; failing tests
are sent back to the LLM once for repair, and anything still failing is
removed. Only tests that pass against the CURRENT code are kept, so they
act as a regression net for future (rushed) changes. Generated files are
written to tests/generated/ and picked up by the normal `pytest` run.

Usage (from rag/):
    python tools/generate_tests.py retrieval.py chunking.py
    python tools/generate_tests.py --changed          # modules changed vs origin/main
    python tools/generate_tests.py --all              # every pure module
    python tools/generate_tests.py --all --uncovered reports/coverage/without-generated.json

--uncovered reads a coverage.py JSON report (scripts/coverage.sh writes
one) and tells the LLM which functions and methods still have uncovered
lines, so the new tests target the gaps instead of re-testing what the
hand-written suite already covers (coverage-guided generation). When a
module is longer than the prompt budget, the LLM reads the module head
plus the source of those functions instead of only the first part.

Needs GROQ_API_KEY. Without it the script explains and exits 0, so CI
jobs that run it never fail just because the secret is absent.
"""

import argparse
import ast
import datetime
import json
import os
import re
import subprocess
import sys
from pathlib import Path

RAG_DIR = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(RAG_DIR))

import config  # noqa: E402
import llm as llm_module  # noqa: E402
from llm import LLMRequestError, get_llm, invoke_with_retry, strip_reasoning  # noqa: E402


OUT_DIR = RAG_DIR / "tests" / "generated"

REPORTS_DIR = config.PROJECT_DIR / "reports"

# Modules whose functions can be tested without ChromaDB, torch or Groq
PURE_MODULES = [
    "php_extractor.py",
    "chunking.py",
    "retrieval.py",
    "llm.py",
    "generator.py",
    "evaluate.py",
    "rag_api.py",
]

# Generated tests must never touch the network, other files or heavy libs:
# only these imports are allowed (checked on the parsed AST, so aliases
# and `from x import y` cannot slip through)
ALLOWED_IMPORTS = {
    "pytest", "re", "json", "math", "datetime", "pathlib", "typing", "collections",
    "itertools", "functools", "string", "textwrap", "copy", "dataclasses", "enum",
    "unittest", "unittest.mock",
    # project modules that are safe to import
    "config", "php_extractor", "chunking", "retrieval", "llm", "generator", "evaluate", "rag_api",
}

# Calls that would let a test escape the sandbox even without an import
FORBIDDEN_CALLS = {"__import__", "exec", "eval", "compile", "open", "getattr", "globals", "vars"}

# Names that must not appear even as attributes (e.g. os.system via a helper).
# Allowed project modules re-export standard modules (llm.urllib, llm.time),
# so network, process, environment and file-reading names are refused by
# name wherever they appear, as are the project's own network clients.
# Found 2026-10-21 by the security review: `llm.urllib.request.urlopen(...)`
# with `config.groq_api_keys()` passed the old filter.
FORBIDDEN_NAMES = {
    "get_retriever", "Retriever", "ingestion", "importlib", "subprocess", "socket",
    # network
    "urllib", "urlopen", "Request", "http", "httpx", "requests", "ssl", "ftplib", "smtplib",
    "ollama_complete", "make_groq_client", "LLMClient", "get_llm", "invoke_with_retry",
    "SourcegraphClient", "search_question", "get_client",
    # processes, environment and secrets
    "os", "sys", "system", "popen", "spawn", "environ", "getenv", "putenv",
    "load_env_file", "groq_api_keys", "ollama_model",
    # reading or writing files outside what pytest's tmp_path gives a test
    "read_text", "read_bytes", "write_text", "write_bytes", "unlink", "rmtree", "chmod", "touch", "mkdir",
    "rename", "symlink_to", "hardlink_to", "pkgutil", "resolve_name", "get_data", "SocketType", "_socket",
    "__loader__", "__spec__",
    "__builtins__", "__dict__", "__class__", "__subclasses__", "__globals__", "__code__",
}

# String constants that point at secrets
FORBIDDEN_STRINGS = (".env", "gsk_", "GROQ_API", "HF_TOKEN", "SOURCEGRAPH_TOKEN")

# Environment variables whose names look like secrets are removed before
# generated tests run (the same rule tools/ai_fix.py applies)
SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL", re.IGNORECASE)

# Keeps one prompt under Groq's free-tier 7,000 tokens-per-minute budget
MAX_SOURCE_CHARS = 14000

# pytest on one generated file normally takes ~1 s; a hang (an accidental
# network call or an infinite loop in generated code) is cut here so the
# CI job finishes instead of waiting for its own 6-hour limit (2026-10-21)
PYTEST_TIMEOUT = 180

# At most this many uncovered functions are named in the prompt (the
# longest module has ~60 top-level functions; naming them all would just
# repeat the source listing)
MAX_UNCOVERED_FUNCTIONS = 12


PROMPT = """You are writing pytest regression tests for a Python module in a RAG
code-search project. The tests must pass against the module EXACTLY as it is
now; their purpose is to catch future regressions.

Rules:
- Test only pure functions: no network, no ChromaDB, no torch, no LLM calls,
  no files except pytest's tmp_path. Do not instantiate Retriever or call
  get_retriever / ingestion.
- Import the module as `import {module} as m` (it is on sys.path) and call
  functions through `m.`.
- Each test must assert concrete, correct values derived from the code.
  Do not write tautologies (e.g. `assert f(x) == f(x)`) and do not skip.
- 5 to 8 short, focused tests (the whole file under 70 lines), plain
  functions named test_*, no classes, no fixtures other than tmp_path and
  monkeypatch, no external packages besides pytest.
- Output ONLY the Python file content. No markdown fences, no prose.
{uncovered}
MODULE {module}.py:
```python
{source}
```
"""

REPAIR_PROMPT = """The generated tests below were run and some failed. Fix ONLY the failing
tests so that they pass against the module as it is (the module is correct;
the test expectations were wrong). Keep every passing test unchanged. Output
ONLY the complete Python file content, no markdown fences.

PYTEST OUTPUT:
{failures}

TEST FILE:
```python
{tests}
```
"""


def ask(llm, prompt):
    """LLM reply as a Python file body, or None if the request failed."""

    try:

        reply = invoke_with_retry(llm, prompt)

    except LLMRequestError as error:

        print(f"  {error}")

        return None

    text = strip_reasoning(reply)

    text = re.sub(r"^\s*```(?:python)?\s*", "", text)

    return re.sub(r"\s*```\s*$", "", text).strip() + "\n"


def changed_modules(base):

    diff = subprocess.run(
        ["git", "diff", "--name-only", base, "--", "rag/*.py"],
        capture_output=True, text=True, cwd=config.PROJECT_DIR,
    ).stdout.split()

    names = {Path(p).name for p in diff}

    return [m for m in PURE_MODULES if m in names]


def as_text(value):
    """
    str for captured subprocess output. TimeoutExpired keeps the partial
    output as raw bytes even when the run used text=True (POSIX), and
    str(bytes) would put "b'...'" into the log.
    """

    if isinstance(value, bytes):

        return value.decode("utf-8", errors="replace")

    return value or ""


def sandbox_environment(environ=None):
    """
    Environment for running model-written tests: no secrets. Names that
    look like secrets are dropped and the project's LLM settings are set
    empty (not removed), so config.load_env_file cannot refill them from
    ../.env either.
    """

    environ = os.environ if environ is None else environ

    env = {name: value for name, value in environ.items() if not SECRET_NAME.search(name)}

    env.update({"GROQ_API_KEYS": "", "GROQ_API_KEY": "", "OLLAMA_MODEL": "", "HF_TOKEN": "", "SOURCEGRAPH_TOKEN": ""})

    return env


def run_pytest(path, timeout=PYTEST_TIMEOUT):
    """
    (passed, output) for one test file. A run that exceeds `timeout`
    seconds counts as failed with a message instead of raising
    subprocess.TimeoutExpired out of the generation loop (which used to
    abort the whole run and leave the half-checked file in place).
    """

    command = [
        sys.executable, "-m", "pytest", str(path), "-q", "-p", "no:cacheprovider", "-p", "no:warnings",
        # no network inside the test process (tools/sandbox_plugin.py)
        "-p", "tools.sandbox_plugin",
    ]

    try:

        result = subprocess.run(
            command, capture_output=True, text=True, cwd=RAG_DIR, timeout=timeout, env=sandbox_environment(),
        )

    except subprocess.TimeoutExpired as error:

        partial = as_text(error.stdout) + as_text(error.stderr)

        return False, f"pytest timed out after {timeout} s (generated tests must not hang)\n{partial}"

    return result.returncode == 0, as_text(result.stdout) + as_text(result.stderr)


def model_used():
    """
    The model id that wrote the last reply on this thread (Groq id or
    "ollama:<name>"), or the configured default before any call. The
    report used to print config.GROQ_MODEL even when the key chain had
    fallen back to the local model.
    """

    return llm_module.last_model() or config.GROQ_MODEL


def failing_tests(output):

    return set(re.findall(r"FAILED .*?::(test_\w+)", output))


def collected_tests(source):

    tree = ast.parse(source)

    return [n.name for n in tree.body if isinstance(n, ast.FunctionDef) and n.name.startswith("test_")]


def drop_tests(source, names):
    """Remove the named top-level test functions from a test file."""

    tree = ast.parse(source)

    lines = source.splitlines(keepends=True)

    for node in reversed(tree.body):

        if isinstance(node, ast.FunctionDef) and node.name in names:

            start = (node.decorator_list[0].lineno if node.decorator_list else node.lineno) - 1

            del lines[start:node.end_lineno]

    return "".join(lines)


def safety_problems(source):
    """
    Reasons a generated test file must be rejected: syntax errors,
    imports outside the allow-list, or calls that could escape the
    sandbox. Works on the AST, so `import subprocess as sp` or
    `__import__("os")` are caught just like plain imports.
    """

    try:

        tree = ast.parse(source)

    except SyntaxError as error:

        return [f"syntax error: {error}"]

    found = []

    for node in ast.walk(tree):

        if isinstance(node, ast.Import):

            for alias in node.names:

                if alias.name not in ALLOWED_IMPORTS and alias.name.split(".")[0] not in ALLOWED_IMPORTS:

                    found.append(f"import {alias.name}")

        elif isinstance(node, ast.ImportFrom):

            module = node.module or ""

            if module not in ALLOWED_IMPORTS and module.split(".")[0] not in ALLOWED_IMPORTS:

                found.append(f"from {module} import ...")

        elif isinstance(node, ast.Call):

            callee = node.func

            name = callee.id if isinstance(callee, ast.Name) else getattr(callee, "attr", "")

            if name in FORBIDDEN_CALLS or name in FORBIDDEN_NAMES:

                found.append(f"call to {name}()")

        elif isinstance(node, (ast.Name, ast.Attribute)):

            name = node.id if isinstance(node, ast.Name) else node.attr

            if name in FORBIDDEN_NAMES:

                found.append(f"use of {name}")

        elif isinstance(node, ast.Constant) and isinstance(node.value, str):

            for marker in FORBIDDEN_STRINGS:

                if marker in node.value:

                    found.append(f"string mentioning {marker!r}")

    return sorted(set(found))


# ============================================================
# Coverage-guided generation (--uncovered)
# ============================================================

def coverage_key(path):
    """
    A coverage.py file key as a path relative to rag/: "rag/retrieval.py",
    "./retrieval.py", "retrieval.py" and an absolute path inside rag/ all
    give "retrieval.py"; "tools/x.py" stays "tools/x.py". Reducing keys to
    the bare file name instead would let rag/tools/llm.py overwrite
    rag/llm.py.
    """

    text = str(path).replace("\\", "/")

    if Path(text).is_absolute():

        try:

            return Path(text).resolve().relative_to(RAG_DIR.resolve()).as_posix()

        except ValueError:

            return text

    text = re.sub(r"^(?:\./)+", "", text)

    return text[4:] if text.startswith("rag/") else text


def load_missing_lines(coverage_json):
    """
    {module path relative to rag/: sorted missing line numbers} from a
    coverage.py JSON report (`coverage json` / pytest --cov-report=json),
    keys normalised by coverage_key. Files without missing lines are
    omitted. Raises OSError / ValueError for an unreadable report.
    """

    data = json.loads(Path(coverage_json).read_text(encoding="utf-8"))

    missing = {}

    for path, entry in (data.get("files") or {}).items():

        lines = sorted(set(entry.get("missing_lines") or []))

        if lines:

            missing[coverage_key(path)] = lines

    return missing


def uncovered_functions(source, missing_lines):
    """
    Functions of `source` (top level, and methods as "Class.method") that
    contain uncovered lines, as [{"name", "lineno", "start", "end",
    "missing", "lines", "first_missing"}] sorted by the number of missing
    lines (most first). `lines` is the function's line span (blank lines
    and docstring included), `start` its first decorator line; nested
    functions count towards the function around them.
    """

    tree = ast.parse(source)

    missing = set(missing_lines)

    found = []

    def visit(node, prefix=""):

        for child in node.body:

            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):

                span = range(child.lineno, child.end_lineno + 1)

                hits = sorted(line for line in span if line in missing)

                if hits:

                    found.append({
                        "name": prefix + child.name,
                        "lineno": child.lineno,
                        "start": min([child.lineno] + [d.lineno for d in child.decorator_list]),
                        "end": child.end_lineno,
                        "missing": len(hits),
                        "lines": len(span),
                        "first_missing": hits[0],
                    })

            elif isinstance(child, ast.ClassDef):

                visit(child, prefix=child.name + ".")

    visit(tree)

    return sorted(found, key=lambda f: (-f["missing"], f["lineno"]))


def module_excerpt(source, functions, limit=MAX_SOURCE_CHARS):
    """
    (text, shown) for a module longer than `limit` whose gaps are known:
    the module head (imports and constants before the first def/class,
    at most a quarter of the budget) plus the full source of as many of
    `functions` as fit, taken in priority order and printed in file
    order with "# ... lines a-b not shown ..." markers. Without it the
    LLM read only the first `limit` characters and was asked to test
    functions it had never seen. `shown` keeps the priority order.
    """

    lines = source.splitlines()

    tree = ast.parse(source)

    defs = [n for n in tree.body if isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))]

    head_end = (min([defs[0].lineno] + [d.lineno for d in defs[0].decorator_list]) - 1) if defs else len(lines)

    # Whole lines only: a head cut mid-statement would read as broken code
    head, used = [], 0

    for line in lines[:head_end]:

        if used + len(line) + 1 > limit // 4:

            break

        head.append(line)

        used += len(line) + 1

    budget = limit - used

    chosen = []

    for f in functions:

        size = sum(len(line) + 1 for line in lines[f["start"] - 1:f["end"]]) + 40

        if size <= budget:

            chosen.append(f)

            budget -= size

    parts, previous = ["\n".join(head)], len(head)

    for f in sorted(chosen, key=lambda f: f["start"]):

        if f["start"] > previous + 1:

            parts.append(f"# ... lines {previous + 1}-{f['start'] - 1} not shown ...")

        parts.append("\n".join(lines[f["start"] - 1:f["end"]]))

        previous = f["end"]

    if previous < len(lines):

        parts.append(f"# ... lines {previous + 1}-{len(lines)} not shown ...")

    return "\n".join(parts) + "\n", chosen


def prompt_source(source, functions, limit=MAX_SOURCE_CHARS):
    """
    (text the LLM reads, the uncovered functions it can see). Short
    modules are shown whole. A long module with known gaps is shown as
    module_excerpt; otherwise as its first `limit` characters, and only
    functions that end inside that part are named.
    """

    if len(source) <= limit:

        return source, functions

    if functions:

        excerpt, shown = module_excerpt(source, functions, limit)

        if shown:

            return excerpt, shown

    cut = source[:limit]

    visible = cut.count("\n")

    return cut, [f for f in functions if f["end"] <= visible]


def uncovered_section(functions, limit=MAX_UNCOVERED_FUNCTIONS):
    """The "UNCOVERED FUNCTIONS (prioritise these)" block of the prompt, or "" when nothing is uncovered."""

    if not functions:

        return ""

    lines = [
        "",
        "UNCOVERED FUNCTIONS (prioritise these - the existing test suite never runs these lines;",
        "write at least one test per function below before anything else):",
    ]

    for f in functions[:limit]:

        lines.append(
            f"- {f['name']} (line {f['lineno']}): {f['missing']} uncovered line(s) in its {f['lines']}-line span, "
            f"first at line {f['first_missing']}"
        )

    if len(functions) > limit:

        lines.append(f"- ... and {len(functions) - limit} more")

    return "\n".join(lines) + "\n"


def generate_for(llm, module, log, missing_lines=None):

    name = module[:-3]

    full = (RAG_DIR / module).read_text(encoding="utf-8")

    uncovered = uncovered_functions(full, missing_lines) if missing_lines else []

    # The prompt forbids the database-backed code (Retriever, get_retriever),
    # so naming it as a target would only produce rejected tests
    uncovered = [f for f in uncovered if f["name"].split(".")[0] not in FORBIDDEN_NAMES]

    source, uncovered = prompt_source(full, uncovered)

    if len(full) > MAX_SOURCE_CHARS:

        # Tests on functions the LLM did not see simply fail at run time
        # and are dropped like any other
        shown = "only the first part" if source == full[:MAX_SOURCE_CHARS] else "the module head and the uncovered functions that fit"

        log(f"- `{module}`: {len(full)} chars, {shown} shown to the LLM ({len(source)} chars)")

    if missing_lines is not None:

        log(f"- `{module}`: {len(uncovered)} function(s) with uncovered lines named in the prompt")

    tests = ask(llm, PROMPT.format(module=name, source=source, uncovered=uncovered_section(uncovered)))

    if tests is None:

        log(f"- `{module}`: LLM request failed, skipped")

        return 0, 0

    problems = safety_problems(tests)

    if problems:

        log(f"- `{module}`: rejected generated file ({', '.join(problems)})")

        return 0, 0

    path = OUT_DIR / f"test_gen_{name}.py"

    header = (
        f"# AUTO-GENERATED by tools/generate_tests.py from {module}\n"
        f"# on {datetime.date.today()} with {model_used()}. Regression safety net:\n"
        f"# every test here passed against the code at generation time.\n"
        f"# Review before trusting; regenerate after intentional behaviour changes.\n\n"
    )

    path.write_text(header + tests, encoding="utf-8")

    total = len(collected_tests(tests))

    ok, output = run_pytest(path)

    if not ok:

        # One repair round, then drop whatever still fails
        repaired = ask(llm, REPAIR_PROMPT.format(failures=output[-4000:], tests=tests))

        if repaired is not None and not safety_problems(repaired):

            tests = repaired

            path.write_text(header + tests, encoding="utf-8")

            ok, output = run_pytest(path)

    if not ok:

        bad = failing_tests(output)

        if not bad:

            # Collection error (import/syntax): nothing can be salvaged
            path.unlink(missing_ok=True)

            log(f"- `{module}`: generated file could not be collected, discarded")

            return total, 0

        tests = drop_tests(tests, bad)

        path.write_text(header + tests, encoding="utf-8")

        ok, output = run_pytest(path)

    kept = len(collected_tests(path.read_text(encoding="utf-8"))) if path.exists() else 0

    if not ok or kept == 0:

        path.unlink(missing_ok=True)

        log(f"- `{module}`: no passing tests could be generated, discarded")

        return total, 0

    log(f"- `{module}`: kept **{kept}** of {total} generated tests -> `tests/generated/{path.name}`")

    return total, kept


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("modules", nargs="*", help="module files in rag/ (e.g. retrieval.py)")

    parser.add_argument("--all", action="store_true", help="generate for every pure module")

    parser.add_argument("--changed", action="store_true", help="only modules changed vs --base")

    parser.add_argument("--base", default="origin/main", help="git ref for --changed (default origin/main)")

    parser.add_argument(
        "--uncovered", metavar="COVERAGE_JSON",
        help="coverage.py JSON report; its uncovered functions are named in the prompt (coverage-guided generation)",
    )

    args = parser.parse_args(argv)

    try:

        missing = load_missing_lines(args.uncovered) if args.uncovered else None

    except (OSError, ValueError) as error:

        print(f"Cannot read the coverage report {args.uncovered}: {error}")

        return 2

    if args.all:

        modules = PURE_MODULES

    elif args.changed:

        modules = changed_modules(args.base)

    else:

        modules = [m for m in args.modules if m in PURE_MODULES]

    if not modules:

        print("No pure modules selected (nothing changed, or unknown module names).")

        return

    # ~900 output tokens keeps each reply inside Groq's free-tier budget
    llm = get_llm(max_tokens=900)

    if llm is None:

        print("No LLM configured (GROQ_API_KEY/GROQ_API_KEYS or OLLAMA_MODEL): skipping test generation.")

        return

    OUT_DIR.mkdir(parents=True, exist_ok=True)

    (OUT_DIR / "__init__.py").touch()

    lines = [
        f"# Generated regression tests — {datetime.datetime.now():%Y-%m-%d %H:%M}",
        "",
    ]

    if args.uncovered:

        lines += [f"Coverage-guided: the functions with uncovered lines in `{args.uncovered}` were named in each module's prompt (counts below).", ""]

    def log(line):

        print(line)

        lines.append(line)

    total = kept = 0

    for module in modules:

        t, k = generate_for(llm, module, log, missing_lines=missing.get(module, []) if missing is not None else None)

        total += t

        kept += k

    # The model is known only after the first reply (the key chain may
    # have fallen back to the local model), so it is reported at the end
    lines[2:2] = [f"Model `{model_used()}`. Only tests that pass against the current code are kept.", ""]

    lines += ["", f"**Total: kept {kept} of {total} generated tests.**", ""]

    REPORTS_DIR.mkdir(parents=True, exist_ok=True)

    report = REPORTS_DIR / f"generated-tests-{datetime.date.today()}.md"

    report.write_text("\n".join(lines), encoding="utf-8")

    print(f"\nReport written to {report}")

    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):

        with open(summary, "a", encoding="utf-8") as file:

            file.write("\n".join(lines))


if __name__ == "__main__":

    sys.exit(main())
