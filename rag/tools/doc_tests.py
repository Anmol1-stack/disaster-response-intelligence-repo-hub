"""
Documentation-based test generation (course outcome CO3).

tools/generate_tests.py shows the LLM a module's source and keeps the tests
that pass: the code is the oracle, so those tests freeze today's behaviour.
This tool asks the other question - does the code do what its
documentation says? The LLM sees only the documentation: the module
docstring, the public signatures and their docstrings (extracted with ast;
function bodies are never shown) and any Markdown passed with --docs. It
writes pytest tests for the documented behaviour: return shapes, documented
edge cases and errors, defaults and environment overrides.

The tests run against the real code in a sandboxed pytest subprocess (no
network, no LLM, no subprocesses, no file writes outside tmp_path, no
secrets in the environment, allow-listed imports, a timeout), once without
and once with a placeholder LLM key, and every test is classified:

  PASS   the code keeps the documented promise. Kept in
         tests/generated/test_doc_<module>.py
  FAIL   a documented claim the code does not satisfy: a doc/code mismatch
         or a bug. Never kept; listed in the report for review
  ERROR  the generated test itself is broken: it does not collect, uses a
         name or signature that does not exist, skips, hangs, reaches the
         network or the LLM, or depends on whether a key is configured

The report goes to reports/doc-tests-<date>-<module>.md (and is appended to
$GITHUB_STEP_SUMMARY when set): the documentation used, the counts, every
mismatch with the documented claim and the observed behaviour, and the
model that wrote the tests.

Usage (from rag/):
    python tools/doc_tests.py sourcegraph.py --dry-run
    python tools/doc_tests.py sourcegraph.py --docs ../docs/sourcegraph.md#query
    python tools/doc_tests.py prompts.py --docs README.md --model openai/gpt-oss-120b

--docs takes PATH or PATH#HEADING (one Markdown section, matched on the
heading's words) and can be repeated; a path is tried as given, then from
the repository root and from rag/. --dry-run builds and prints the prompt
and its size without calling the LLM or writing anything.

Exit codes: 0 done (mismatches are review items, not failures), --dry-run,
or no LLM configured (CI jobs never fail on a missing secret); 1 the LLM
request failed or its reply held no usable test; 2 bad arguments.
"""

import argparse
import ast
import builtins
import collections
import datetime
import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

RAG_DIR = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(RAG_DIR))

import config  # noqa: E402
import llm as llm_module  # noqa: E402
from llm import LLMRequestError, get_llm, invoke_with_retry, strip_reasoning  # noqa: E402
from tools import generate_tests  # noqa: E402


# ============================================================
# 1. Settings and the prompt
# ============================================================

# Kept tests live next to the code-based ones and run in the normal suite
OUT_DIR = generate_tests.OUT_DIR

REPORTS_DIR = config.PROJECT_DIR / "reports"

# The sandboxed pytest loads this file as a plugin under this import name;
# its pytest_* hooks do nothing anywhere else
PLUGIN = "tools.doc_tests"

# 5-8 tests with one-line docstrings are ~700-1,100 tokens. A prompt of
# MAX_PROMPT_CHARS (~4.5K tokens) plus this reply stays inside Groq's
# free-tier 8K tokens per minute.
MAX_TOKENS = 1400

MAX_PROMPT_CHARS = 18000

MIN_TESTS = 5

MAX_TESTS = 8

MAX_LINES = 110

# One sandboxed pytest run over a generated file takes ~1-2 s; a hang (a
# loop, a sleep in a retry path) is cut here
PYTEST_TIMEOUT = 60

# Groq key of the second sandbox run: code takes its "LLM configured"
# branch and runs into the LLM guard. It never leaves the sandbox.
PLACEHOLDER_KEY = "doc-tests-placeholder-not-a-key"

# Environment variables never handed to the sandbox (the rule of tools/ai_fix.py)
SECRET_NAME = re.compile(
    r"(?:KEY|KEYS|TOKEN|SECRET|PASSWORD|CREDENTIALS?)$|^(?:GROQ|HF|OPENAI|ANTHROPIC|AWS|GH|GITHUB)_", re.IGNORECASE
)

# Settings the plugin reads inside the sandbox
RESULTS_ENV = "DOC_TESTS_RESULTS"

WRITABLE_ENV = "DOC_TESTS_WRITABLE"

PASS = "PASS"

FAIL = "FAIL"

ERROR = "ERROR"


PROMPT = """You are a test engineer. Write pytest tests for the Python module `{module}` from its DOCUMENTATION ONLY.
The implementation is deliberately not shown: the documentation below is the specification. Your tests check
that the code keeps the promises its documentation makes. A failing test is reported to the maintainers as a
possible documentation/code mismatch, so every assertion must follow from a sentence of the documentation.

Rules:
1. Test only what the documentation states: documented return values and shapes (keys, types, order),
   documented edge cases, documented errors (pytest.raises with the documented exception type), documented
   defaults and environment overrides. Do not guess undocumented behaviour, do not assert exact values the
   documentation does not give, and do not test functions marked "# undocumented" unless the extra
   documentation describes them.
2. One documented behaviour per test. The first statement of every test is a one-line docstring naming the
   claim and where it is documented, e.g. "formulate_query docstring: the result has a 'queries' list".
3. Pure functions first. No network, no LLM or API calls, no ChromaDB or vector database, no subprocesses,
   no files except pytest's tmp_path. Never call a function whose documentation says it contacts a server,
   an LLM or the database; where the documentation says a callable or client is injected, pass a small fake.
4. Environment: set what a test relies on with monkeypatch.setenv / monkeypatch.delenv, and test an
   environment override only through a function documented to read it when called (modules are never
   reloaded). A test must pass whether or not an API key is configured.
5. Use only the public names listed below, through `import {module} as m` (it is on sys.path), plus
   `import config` to read a documented setting. Other allowed imports:
   {imports}.
   No private names (leading underscore), no assignments to module attributes (use monkeypatch.setattr).
   The safety filter drops any test that uses one of these names, so avoid them:
   {refused}.
6. Concrete assertions; no tautologies, no skip or xfail, no try/except around the call under test, no print.
7. {min_tests} to {max_tests} plain functions named test_<function>_<behaviour>; no classes; fixtures only
   tmp_path and monkeypatch; the whole file under {max_lines} lines.
8. Return only one Python code block (```python ... ```) holding the complete test file, nothing else.

Example of the expected style (for another module):

```python
import pytest

import textutil as m


def test_slugify_joins_lowercase_words_with_dashes():
    "slugify docstring: returns the lower-case words joined by '-'."
    assert m.slugify("Hello World") == "hello-world"


def test_parse_pair_rejects_a_missing_equals_sign():
    "parse_pair docstring: raises ValueError when there is no '='."
    with pytest.raises(ValueError):
        m.parse_pair("key")
```

DOCUMENTATION OF {module}.py - the module docstring, the public signatures and their docstrings
(function bodies are deliberately not shown):

{spec}{extra_docs}"""

EXTRA_DOC_HEADER = "\nEXTRA DOCUMENTATION - {label}:\n"


def project_modules():
    """Top-level modules of rag/: the valid targets, and the project part of the import allow-list."""

    return sorted(path.stem for path in RAG_DIR.glob("*.py"))


def prompt_imports():
    """The standard-library part of generate_tests.ALLOWED_IMPORTS, named in rule 5 of the prompt."""

    project = set(project_modules())

    return sorted(name for name in generate_tests.ALLOWED_IMPORTS if name.split(".")[0] not in project)


def refused_names():
    """
    What the safety filter refuses anywhere in a test file, for rule 5 of
    the prompt: generate_tests' forbidden names, calls and secret-looking
    strings (read live, so the prompt follows that filter when it is
    tightened) plus this tool's bare built-ins. re.compile() stays allowed
    (see shared_problems), so "compile" is not listed.
    """

    names = (set(generate_tests.FORBIDDEN_NAMES) | set(generate_tests.FORBIDDEN_CALLS)) - BARE_FORBIDDEN_CALLS - {"compile"}

    text = ", ".join(sorted(names, key=str.lower))

    text += "; the built-in calls " + ", ".join(f"{name}()" for name in sorted(BARE_FORBIDDEN_CALLS))

    text += " (monkeypatch.setattr / monkeypatch.delattr are fine)"

    strings = getattr(generate_tests, "FORBIDDEN_STRINGS", ())

    if strings:

        text += "; strings containing " + ", ".join(repr(s) for s in strings)

    return wrap(text)


def wrap(text):
    """Text wrapped to the prompt's width and indented under a numbered rule."""

    return textwrap.fill(text, width=105, initial_indent="   ", subsequent_indent="   ").strip()


def display(path):
    """A path relative to the repository root when it lies inside it (reports must not carry /home/...)."""

    path = Path(path)

    try:

        return path.resolve().relative_to(config.PROJECT_DIR.resolve()).as_posix()

    except ValueError:

        return str(path)


def as_text(value):
    """
    str for captured subprocess output. TimeoutExpired keeps the partial
    output as bytes even when the run used text=True (POSIX).
    """

    if isinstance(value, bytes):

        return value.decode("utf-8", errors="replace")

    return value or ""


def first_line(text, limit=200):

    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]

    return lines[0][:limit] if lines else ""


def last_line(text, limit=200):

    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]

    return lines[-1][:limit] if lines else ""


# ============================================================
# 2. The module's documentation as the specification
# ============================================================

def resolve_module(argument):
    """
    (path, import name) of a top-level module of rag/, given as
    "sourcegraph.py", "sourcegraph", "rag/sourcegraph.py" or a path. Only
    those qualify: the sandbox imports them by name (pytest.ini puts rag/
    on sys.path), and tools/ and tests/ have no documented API to check.
    """

    text = str(argument).strip()

    path = Path(text if text.endswith(".py") else f"{text}.py")

    candidates = [RAG_DIR / path] if path.parent == Path(".") else [path, config.PROJECT_DIR / path]

    resolved = next((c.resolve() for c in candidates if c.is_file()), None)

    if resolved is None:

        raise ValueError(f"No module {argument!r} in rag/. Available: {', '.join(m + '.py' for m in project_modules())}")

    if resolved.parent != RAG_DIR.resolve() or not resolved.stem.isidentifier():

        raise ValueError(f"{argument} is not a top-level module of rag/ (e.g. sourcegraph.py).")

    return resolved, resolved.stem


def is_public(name):

    return not name.startswith("_")


def constant_kind(value):
    """
    A short type label for a public constant ("str", "dict", "compiled
    regex"), or "" when the value is computed. The VALUE itself is never
    shown: it is implementation unless the documentation states it.
    """

    if isinstance(value, ast.Constant):

        return "None" if value.value is None else type(value.value).__name__

    labels = {
        ast.JoinedStr: "str", ast.Dict: "dict", ast.DictComp: "dict", ast.Set: "set", ast.SetComp: "set",
        ast.List: "list", ast.ListComp: "list", ast.Tuple: "tuple",
    }

    for node_type, label in labels.items():

        if isinstance(value, node_type):

            return label

    if isinstance(value, ast.Call) and getattr(value.func, "attr", getattr(value.func, "id", "")) == "compile":

        return "compiled regex"

    return ""


def quote_docstring(doc, indent):
    """A docstring as it would appear in a stub, indented under its def/class."""

    lines = doc.replace('"""', "'''").splitlines()

    if len(lines) == 1:

        return f'{indent}"""{lines[0]}"""'

    body = "\n".join(f"{indent}{line}" if line.strip() else "" for line in lines)

    return f'{indent}"""\n{body}\n{indent}"""'


def format_function(node, indent=""):
    """
    A function as a stub: decorators, the signature with its defaults and
    annotations, and the docstring. The body is left out on purpose - the
    LLM must test the documented behaviour, not re-derive the code.
    Undocumented functions are marked, because rule 1 forbids testing
    them from their name alone.
    """

    lines = [f"{indent}@{ast.unparse(decorator)}" for decorator in node.decorator_list]

    keyword = "async def" if isinstance(node, ast.AsyncFunctionDef) else "def"

    returns = f" -> {ast.unparse(node.returns)}" if node.returns else ""

    signature = f"{indent}{keyword} {node.name}({ast.unparse(node.args)}){returns}:"

    doc = ast.get_docstring(node)

    if not doc:

        return "\n".join(lines + [f"{signature} ...  # undocumented"])

    return "\n".join(lines + [signature, quote_docstring(doc, indent + "    ")])


def format_class(node):
    """A class as a stub: bases, docstring, public methods (and __init__, which documents construction), typed fields."""

    bases = ", ".join(ast.unparse(base) for base in node.bases + node.keywords)

    lines = [f"@{ast.unparse(decorator)}" for decorator in node.decorator_list]

    lines.append(f"class {node.name}({bases}):" if bases else f"class {node.name}:")

    doc = ast.get_docstring(node)

    if doc:

        lines.append(quote_docstring(doc, "    "))

    members = []

    for child in node.body:

        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)) and (is_public(child.name) or child.name == "__init__"):

            members.append(format_function(child, "    "))

        elif isinstance(child, ast.AnnAssign) and isinstance(child.target, ast.Name) and is_public(child.target.id):

            members.append(f"    {child.target.id}: {ast.unparse(child.annotation)}")

    if not doc and not members:

        lines.append("    ...  # undocumented")

    return "\n".join(lines + members)


def extract_spec(source, module):
    """
    The documentation of a module, from its parsed source (never imported,
    so extraction has no side effects): {"module", "docstring", "items"
    (one stub per public function / class), "names", "constants",
    "public", "documented"}. Private names (leading underscore) and every
    function body stay out.
    """

    tree = ast.parse(source)

    items, names, constants, documented = [], [], [], 0

    for node in tree.body:

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and is_public(node.name):

            items.append(format_function(node))

        elif isinstance(node, ast.ClassDef) and is_public(node.name):

            items.append(format_class(node))

        else:

            if isinstance(node, (ast.Assign, ast.AnnAssign)) and node.value is not None:

                targets = node.targets if isinstance(node, ast.Assign) else [node.target]

                for target in targets:

                    if isinstance(target, ast.Name) and is_public(target.id) and target.id.isupper():

                        kind = constant_kind(node.value)

                        label = f"{target.id} ({kind})" if kind else target.id

                        if label not in constants:

                            constants.append(label)

            continue

        names.append(node.name)

        documented += bool(ast.get_docstring(node))

    return {
        "module": module,
        "docstring": ast.get_docstring(tree) or "",
        "items": items,
        "names": names,
        "constants": constants,
        "public": len(names),
        "documented": documented,
    }


def render_spec(spec):
    """
    The specification as the LLM reads it: a stub of the module (module
    docstring, then each public function and class with signature and
    docstring) and the names of the public constants.
    """

    parts = [f'"""\n{spec["docstring"]}\n"""' if spec["docstring"] else "# (no module docstring)"]

    parts += spec["items"]

    if spec["constants"]:

        parts.append(textwrap.fill(
            "# Public constants (values not shown): " + ", ".join(spec["constants"]), width=110, subsequent_indent="#   ",
        ))

    return "\n\n".join(parts) + "\n"


# ============================================================
# 3. Extra documentation (--docs PATH[#HEADING])
# ============================================================

HEADING = re.compile(r"^(#{1,6})\s+(.+?)\s*#*\s*$")

FENCE = re.compile(r"^\s*(?:```|~~~)")

TRUNCATION_NOTE = "\n[... truncated: {shown:,} of {total:,} characters shown to fit the prompt budget ...]"


def resolve_doc_path(text):
    """A --docs path as given (relative to the working directory), else from the repository root, else from rag/."""

    path = Path(text)

    for candidate in (path, config.PROJECT_DIR / path, RAG_DIR / path):

        if candidate.is_file():

            return candidate.resolve()

    raise ValueError(f"--docs: no such file {text!r} (tried as given, from the repository root and from rag/)")


def heading_key(text):
    """The lower-case words of a heading or a --docs anchor: emoji, punctuation and GitHub slug dashes do not matter."""

    return " ".join(re.findall(r"[a-z0-9]+", str(text).lower()))


def markdown_headings(text):
    """[(line index, level, title)] of the Markdown headings outside fenced code blocks ("# 1. Build" in a bash block is not one)."""

    headings, fenced = [], False

    for index, line in enumerate(text.splitlines()):

        if FENCE.match(line):

            fenced = not fenced

            continue

        match = None if fenced else HEADING.match(line)

        if match:

            headings.append((index, len(match.group(1)), match.group(2)))

    return headings


def markdown_section(text, wanted):
    """
    The first section whose heading contains the words of `wanted`, up to
    the next heading of the same or a higher level (subsections included).
    ValueError names the available headings when none matches.
    """

    key = heading_key(wanted)

    lines = text.splitlines()

    headings = markdown_headings(text)

    for position, (index, level, title) in enumerate(headings):

        if key and key in heading_key(title):

            end = next((i for i, lvl, _ in headings[position + 1:] if lvl <= level), len(lines))

            return "\n".join(lines[index:end]).strip() + "\n"

    titles = "; ".join(title for _, _, title in headings[:40])

    raise ValueError(f"--docs: no heading matching {wanted!r}. Headings: {titles}")


def load_doc(argument):
    """{"label", "text", "chars"} for one --docs PATH or PATH#HEADING."""

    path_text, _, wanted = str(argument).partition("#")

    path = resolve_doc_path(path_text)

    text = path.read_text(encoding="utf-8")

    label = display(path)

    if wanted.strip():

        text = markdown_section(text, wanted)

        label += f"#{wanted.strip()}"

    return {"label": label, "text": text, "chars": len(text)}


def fit_docs(docs, budget):
    """
    Copies of `docs` with "shown" (cut at a line boundary) and "truncated",
    so that all of them together take at most `budget` characters. Small
    documents stay whole; what is left is shared equally by the larger
    ones, so one long file cannot crowd out a short README section.
    """

    fitted = [dict(doc) for doc in docs]

    remaining = max(0, budget)

    order = sorted(range(len(fitted)), key=lambda i: len(fitted[i]["text"]))

    for position, index in enumerate(order):

        doc = fitted[index]

        share = remaining // (len(order) - position)

        text = doc["text"]

        if len(text) <= share:

            shown = text

        else:

            room = max(0, share - len(TRUNCATION_NOTE.format(shown=len(text), total=len(text))))

            cut = text[:room]

            cut = cut[:cut.rfind("\n")] if "\n" in cut else cut

            shown = cut.rstrip() + TRUNCATION_NOTE.format(shown=len(cut.rstrip()), total=len(text)) if cut.strip() else ""

        doc["shown"] = shown

        doc["truncated"] = shown != text

        remaining -= len(shown)

    return fitted


# ============================================================
# 4. Prompt
# ============================================================

def build_prompt(module, spec, docs, limit=MAX_PROMPT_CHARS):
    """
    (prompt, docs): PROMPT filled with the specification, and the extra
    documents fitted into what is left of `limit` (each doc gains "shown"
    and "truncated"). The specification itself is never cut: without it
    there is nothing to test.
    """

    fields = {
        "module": module,
        "imports": wrap(", ".join(prompt_imports())),
        "min_tests": MIN_TESTS,
        "max_tests": MAX_TESTS,
        "max_lines": MAX_LINES,
        "refused": refused_names(),
        "spec": render_spec(spec),
    }

    base = len(PROMPT.format(**fields, extra_docs=""))

    headers = sum(len(EXTRA_DOC_HEADER.format(label=doc["label"])) + 1 for doc in docs)

    fitted = fit_docs(docs, limit - base - headers)

    extra = "".join(EXTRA_DOC_HEADER.format(label=doc["label"]) + doc["shown"].rstrip("\n") + "\n" for doc in fitted if doc["shown"])

    return PROMPT.format(**fields, extra_docs=extra), fitted


def docs_used(module_path, spec, docs):
    """One line per documentation source, for the report, the dry run and the kept file's header."""

    entries = [
        f"module and public docstrings of {display(module_path)} ({spec['public']} public functions/classes, "
        f"{spec['documented']} with a docstring; {len(spec['constants'])} public constants, names only)"
    ]

    for doc in docs:

        if not doc.get("shown"):

            entries.append(f"{doc['label']} (left out: no room in the prompt budget)")

        elif doc.get("truncated"):

            entries.append(f"{doc['label']} ({len(doc['shown']):,} of {doc['chars']:,} chars, truncated to the prompt budget)")

        else:

            entries.append(f"{doc['label']} ({doc['chars']:,} chars)")

    return entries


# ============================================================
# 5. The reply as a test file
# ============================================================

FENCED_BLOCK = re.compile(r"```[ \t]*(?:python3?|py)?[ \t]*\n(.*?)(?:```|\Z)", re.DOTALL | re.IGNORECASE)

# Start of a top-level block (what a reply cut off by max_tokens is split on)
TOP_LEVEL = re.compile(r"(?:@|def\s|async\s+def\s|class\s)")

# Attributes that reach interpreter internals; a documentation test never needs them
FORBIDDEN_DUNDERS = {
    "__globals__", "__builtins__", "__subclasses__", "__code__", "__closure__", "__dict__", "__file__",
    "__loader__", "__spec__", "__bases__", "__base__", "__mro__", "__getattribute__", "__reduce__",
    "__reduce_ex__", "__self__", "__func__", "__import__",
}

# Built-ins called by bare name that would block (stdin), mutate modules
# outside monkeypatch, or end the run
BARE_FORBIDDEN_CALLS = {"breakpoint", "input", "setattr", "delattr", "exit", "quit", "help"}


def extract_code(reply):
    """
    The test file from an LLM reply: reasoning (<think>) removed, then the
    longest ```python block. An unterminated block (a reply cut off by
    max_tokens) is taken to its end; a reply without fences is taken whole.
    """

    text = strip_reasoning(reply)

    blocks = [block for block in FENCED_BLOCK.findall(text) if block.strip()]

    code = max(blocks, key=len) if blocks else text

    return code.strip("\n") + "\n" if code.strip() else ""


def is_test_unit(node):
    """A top-level test function, or a test class (only so that it can be refused)."""

    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):

        return node.name.startswith("test")

    return isinstance(node, ast.ClassDef) and node.name.startswith("Test")


def node_start(node):
    """First line of a top-level node, decorators included."""

    return min([node.lineno] + [decorator.lineno for decorator in getattr(node, "decorator_list", [])])


def test_units(code):
    """Names of the test functions (and test classes) of a file, in file order."""

    return [node.name for node in ast.parse(code).body if is_test_unit(node)]


def drop_units(code, names):
    """
    The file without the named top-level functions / classes, decorators
    included. Unlike generate_tests.drop_tests it also removes async
    functions and classes, which the static check refuses.
    """

    if not names:

        return code

    tree = ast.parse(code)

    lines = code.splitlines(keepends=True)

    for node in reversed(tree.body):

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.name in names:

            del lines[node_start(node) - 1:node.end_lineno]

    return "".join(lines)


def unit_spans(code):
    """{test name: (first line, last line)} - lint findings and failing lines are mapped to tests with this."""

    return {node.name: (node_start(node), node.end_lineno) for node in ast.parse(code).body if is_test_unit(node)}


def unit_details(code):
    """
    {test name: {"claim", "source"}}: the claim is the test's docstring
    (rule 2 of the prompt asks for one), else its name in words; the
    source goes into the report so a mismatch can be reproduced.
    """

    tree = ast.parse(code)

    lines = code.splitlines(keepends=True)

    details = {}

    for node in tree.body:

        if not is_test_unit(node):

            continue

        doc = ast.get_docstring(node) if not isinstance(node, ast.ClassDef) else None

        if doc:

            claim = " ".join(doc.split())[:400]

        else:

            claim = node.name.removeprefix("test_").replace("_", " ") + " (no docstring: claim taken from the test name)"

        details[node.name] = {"claim": claim, "source": "".join(lines[node_start(node) - 1:node.end_lineno])}

    return details


def split_syntax_errors(code):
    """
    (code, broken) - the file without the top-level blocks that do not
    parse, and [(name, error, source)] for each of them. A reply cut off by
    max_tokens ends in the middle of a test: dropping that one block keeps
    the others instead of wasting the whole (scarce) reply. Raises
    SyntaxError when the part before the first block (imports, constants)
    is broken, or nothing parses at all.
    """

    try:

        ast.parse(code)

        return code, []

    except SyntaxError:

        pass

    lines = code.splitlines(keepends=True)

    starts = [index for index, line in enumerate(lines) if TOP_LEVEL.match(line)]

    if not starts:

        ast.parse(code)

    blocks, position = [], 0

    while position < len(starts):

        begin = starts[position]

        # Decorator lines belong to the def / class that follows them
        while position < len(starts) and lines[starts[position]].startswith("@"):

            position += 1

        end = starts[position + 1] if position + 1 < len(starts) else len(lines)

        blocks.append((begin, end))

        position += 1

    head = "".join(lines[:starts[0]])

    ast.parse(head)

    kept, broken = [head], []

    for begin, end in blocks:

        block = "".join(lines[begin:end])

        try:

            ast.parse(block)

            kept.append(block)

        except SyntaxError as error:

            name = re.search(r"(?:def|class)\s+(\w+)", block)

            label = name.group(1) if name else f"block at line {begin + 1}"

            broken.append((label, f"{error.msg} (line {begin + (error.lineno or 1)})", block))

    result = "".join(kept)

    ast.parse(result)

    return result, broken


def dedupe_test_names(code):
    """
    The file with repeated test names made unique (test_x, test_x_2): a
    second `def test_x` silently replaces the first, so pytest would run
    one test where the reply wrote two.
    """

    tree = ast.parse(code)

    lines = code.splitlines(keepends=True)

    taken = {node.name for node in tree.body if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}

    seen = set()

    for node in tree.body:

        if not (isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name.startswith("test")):

            continue

        if node.name in seen:

            number = 2

            while f"{node.name}_{number}" in taken:

                number += 1

            new = f"{node.name}_{number}"

            taken.add(new)

            lines[node.lineno - 1] = re.sub(rf"\b{re.escape(node.name)}\b", new, lines[node.lineno - 1], count=1)

        seen.add(node.name)

    return "".join(lines)


def module_aliases(tree, modules):
    """Names bound to the given modules by `import x` / `import x as y` anywhere in the file."""

    aliases = set()

    for node in ast.walk(tree):

        if isinstance(node, ast.Import):

            for alias in node.names:

                if alias.name in modules:

                    aliases.add(alias.asname or alias.name)

    return aliases


def shared_problems(segment, module):
    """
    generate_tests.safety_problems for one top-level statement, with the
    module under test added to the import allow-list and re.compile()
    allowed (the shared check refuses every compile() call because the
    built-in compiles code; a regex is harmless).
    """

    allowed = {f"import {module}", f"from {module} import ..."}

    problems = [p for p in generate_tests.safety_problems(segment) if p not in allowed]

    if "call to compile()" in problems:

        calls = [n for n in ast.walk(ast.parse(segment)) if isinstance(n, ast.Call)]

        compiles = [c.func for c in calls if getattr(c.func, "attr", getattr(c.func, "id", None)) == "compile"]

        if all(isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "re" for f in compiles):

            problems.remove("call to compile()")

    return problems


def assigned_module_attribute(target, aliases):
    """`m.X` when an assignment / del target changes an attribute (or an item of one) of the module under test or config."""

    node = target

    while isinstance(node, (ast.Attribute, ast.Subscript)):

        if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and node.value.id in aliases:

            return f"{node.value.id}.{node.attr}"

        node = node.value

    return None


def doc_problems(node, module, aliases):
    """
    The checks documentation tests need beyond the shared ones: no private
    names of the module (only documented, public behaviour is tested), no
    assignments to module attributes (they would leak into the rest of the
    suite; monkeypatch undoes its changes), no interpreter internals, no
    blocking or process-ending built-ins.
    """

    found = []

    for sub in ast.walk(node):

        if isinstance(sub, ast.Attribute):

            if sub.attr in FORBIDDEN_DUNDERS:

                found.append(f"use of {sub.attr}")

            elif isinstance(sub.value, ast.Name) and sub.value.id in aliases and sub.attr.startswith("_") and not sub.attr.startswith("__"):

                found.append(f"private name {sub.value.id}.{sub.attr}")

        elif isinstance(sub, ast.Name) and sub.id in FORBIDDEN_DUNDERS:

            found.append(f"use of {sub.id}")

        elif isinstance(sub, ast.ImportFrom) and sub.module == module:

            found += [f"private name {module}.{a.name}" for a in sub.names if a.name.startswith("_")]

        elif isinstance(sub, ast.Call):

            if isinstance(sub.func, ast.Name) and sub.func.id in BARE_FORBIDDEN_CALLS:

                found.append(f"call to {sub.func.id}()")

            elif isinstance(sub.func, ast.Attribute) and sub.func.attr in ("setattr", "delattr"):

                for arg in sub.args[:2]:

                    if isinstance(arg, ast.Constant) and isinstance(arg.value, str) and re.match(r"(?:.*\.)?_[^_]", arg.value):

                        found.append(f"private name {arg.value!r} patched")

        elif isinstance(sub, (ast.Assign, ast.AugAssign, ast.AnnAssign, ast.Delete)):

            targets = sub.targets if isinstance(sub, (ast.Assign, ast.Delete)) else [sub.target]

            for target in targets:

                for element in target.elts if isinstance(target, (ast.Tuple, ast.List)) else [target]:

                    changed = assigned_module_attribute(element, aliases)

                    if changed:

                        found.append(f"assignment to {changed} (use monkeypatch.setattr)")

    return found


def static_problems(code, module):
    """
    (file problems, {test name: problems}) for a parsed test file. Every
    top-level statement goes through generate_tests' AST allow-list (via
    shared_problems) and doc_problems; test classes and async tests are
    refused too (pytest-asyncio is not installed, rule 7 asks for plain
    functions). A problem inside one test drops only that test; one in the
    imports or helpers rejects the file, because every test depends on it.
    """

    tree = ast.parse(code)

    lines = code.splitlines(keepends=True)

    aliases = module_aliases(tree, {module, "config"})

    file_problems, per_test = [], {}

    for node in tree.body:

        segment = "".join(lines[node_start(node) - 1:node.end_lineno])

        problems = shared_problems(segment, module) + doc_problems(node, module, aliases)

        if is_test_unit(node):

            if isinstance(node, ast.ClassDef):

                problems.append("test class (the rules ask for plain test functions)")

            elif isinstance(node, ast.AsyncFunctionDef):

                problems.append("async test (pytest-asyncio is not installed)")

            if problems:

                per_test[node.name] = sorted(set(problems))

        else:

            file_problems += problems

    return sorted(set(file_problems)), per_test


def remove_unused_imports(code):
    """
    The file without imports that nothing uses any more. Dropping tests
    can orphan an import (`pytest` used only by a dropped pytest.raises),
    and ruff's F401 would then fail the project's lint job.
    """

    tree = ast.parse(code)

    used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name)}

    lines = code.splitlines(keepends=True)

    for node in reversed(tree.body):

        if not isinstance(node, (ast.Import, ast.ImportFrom)) or (isinstance(node, ast.ImportFrom) and node.module == "__future__"):

            continue

        if any(alias.name == "*" for alias in node.names):

            continue

        keep = [alias for alias in node.names if (alias.asname or alias.name.split(".")[0]) in used]

        if len(keep) == len(node.names):

            continue

        if keep and isinstance(node, ast.Import):

            replacement = [ast.unparse(ast.Import(names=keep)) + "\n"]

        elif keep:

            replacement = [ast.unparse(ast.ImportFrom(module=node.module, names=keep, level=node.level)) + "\n"]

        else:

            replacement = []

        lines[node.lineno - 1:node.end_lineno] = replacement

    return "".join(lines)


def tidy(code):
    """At most two blank lines in a row (dropped tests leave gaps) and one final newline."""

    return re.sub(r"\n{4,}", "\n\n\n", code).strip("\n") + "\n"


# ============================================================
# 6. Sandbox: a pytest plugin with guards, run in a subprocess
# ============================================================
# The generated tests run in `python -m pytest -p tools.doc_tests` with
# RESULTS_ENV set. The plugin replaces every operation a documentation test
# must never reach with a guard, and writes one JSON line per event (test
# start/finish, report, exception with its frames, violation) so results
# survive a timeout kill. The guards only exist inside that subprocess.

class SandboxViolation(BaseException):
    """
    Raised by a sandbox guard. A BaseException on purpose: code under test
    that catches Exception or OSError (a client turning connection errors
    into its own error type) cannot swallow it. Every violation is also
    recorded out of band, so even a swallowed one marks the test ERROR.
    """


# State of the plugin inside the sandbox process (None/[] everywhere else)
_SANDBOX = {"results": None, "writable": [], "current": None}

# The genuine open(): the plugin's own result file must bypass the write guard
_REAL_OPEN = io.open

# (owner, attribute, original) of every installed guard, for remove_guards
_ORIGINALS = []

# os functions that create, change or delete paths:
# [(argument position, keyword name, dir_fd keyword the path is relative to)]
PATH_FUNCTIONS = {
    "remove": [(0, "path", "dir_fd")],
    "unlink": [(0, "path", "dir_fd")],
    "rmdir": [(0, "path", "dir_fd")],
    "mkdir": [(0, "path", "dir_fd")],
    "mkfifo": [(0, "path", "dir_fd")],
    "chmod": [(0, "path", "dir_fd")],
    "utime": [(0, "path", "dir_fd")],
    "truncate": [(0, "path", None)],
    "rename": [(0, "src", "src_dir_fd"), (1, "dst", "dst_dir_fd")],
    "replace": [(0, "src", "src_dir_fd"), (1, "dst", "dst_dir_fd")],
    "link": [(0, "src", "src_dir_fd"), (1, "dst", "dst_dir_fd")],
    "symlink": [(1, "dst", "dir_fd")],
}

# Characters of pytest's report kept per record
LONGREPR_CHARS = 4000

MESSAGE_CHARS = 2000


def sandbox_record(entry):
    """Append one JSON line to the result file (a no-op outside the sandbox)."""

    path = _SANDBOX["results"]

    if not path:

        return

    with _REAL_OPEN(path, "a", encoding="utf-8") as file:

        file.write(json.dumps(entry, default=str) + "\n")


def violation(kind, detail):
    """Record a blocked operation against the running test and stop it."""

    detail = str(detail)[:200]

    sandbox_record({"event": "violation", "nodeid": _SANDBOX["current"], "kind": kind, "detail": detail})

    raise SandboxViolation(f"sandbox: {kind} blocked ({detail})")


def is_writable(path, dir_fd=None):
    """
    True when `path` (resolved, symlinks followed) lies inside one of the
    writable roots: the test's tmp_path base and the sandbox TMPDIR. File
    descriptors and /dev/null pass. A path relative to `dir_fd` (shutil.rmtree
    internals) is resolved through /proc/self/fd where that exists.
    """

    if isinstance(path, int):

        return True

    try:

        text = os.fsdecode(os.fspath(path))

    except TypeError:

        return False

    if text == os.devnull:

        return True

    base = os.getcwd()

    if dir_fd is not None:

        try:

            base = os.readlink(f"/proc/self/fd/{dir_fd}")

        except OSError:

            return True

    full = os.path.realpath(os.path.join(base, text))

    return any(full == root or full.startswith(root + os.sep) for root in _SANDBOX["writable"])


def guard_open(original):

    def guarded_open(file, mode="r", *args, **kwargs):

        if isinstance(mode, str) and any(flag in mode for flag in "wax+") and not is_writable(file):

            violation("file write", f"open({file!r}, {mode!r})")

        return original(file, mode, *args, **kwargs)

    return guarded_open


def guard_os_open(original):

    write_flags = os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND

    def guarded_os_open(path, flags, mode=0o777, *, dir_fd=None):

        if flags & write_flags and not is_writable(path, dir_fd):

            violation("file write", f"os.open({path!r})")

        return original(path, flags, mode, dir_fd=dir_fd)

    return guarded_os_open


def guard_paths(label, original, paths):

    def guarded(*args, **kwargs):

        for position, keyword, fd_keyword in paths:

            value = args[position] if position < len(args) else kwargs.get(keyword)

            if value is not None and not is_writable(value, kwargs.get(fd_keyword) if fd_keyword else None):

                violation("file write", f"{label}({value!r})")

        return original(*args, **kwargs)

    return guarded


def blocker(kind, label, method=False, show_args=True):
    """A replacement that always records a violation. LLM guards never show their arguments (an API key or a prompt)."""

    def blocked(*args, **kwargs):

        shown = args[1:] if method else args

        detail = ", ".join(repr(a) for a in shown[:2])[:160] if show_args else ""

        violation(kind, f"{label}({detail})")

    return blocked


def _patch(owner, name, replacement):

    if hasattr(owner, name):

        _ORIGINALS.append((owner, name, getattr(owner, name)))

        setattr(owner, name, replacement)


AUDIT_NETWORK_EVENTS = {
    "socket.connect", "socket.bind", "socket.getaddrinfo", "socket.gethostbyname", "socket.gethostbyname_ex",
    "socket.gethostbyaddr", "socket.getnameinfo", "socket.sendto", "socket.sendmsg",
}


def install_guards(results, writable):
    """
    Replace what a generated test must never reach with guards that record
    a violation and raise SandboxViolation: name lookups and socket
    connections, process creation, the LLM clients (llm.make_groq_client,
    llm.ollama_complete), and every file write, rename or delete outside
    `writable`. Called from pytest_configure inside the subprocess only, so
    pytest's own start-up is untouched.
    """

    _SANDBOX["results"] = results

    _SANDBOX["writable"] = [os.path.realpath(path) for path in writable if path]

    guarded_open = guard_open(builtins.open)

    _patch(builtins, "open", guarded_open)

    _patch(io, "open", guarded_open)

    _patch(os, "open", guard_os_open(os.open))

    for name, paths in PATH_FUNCTIONS.items():

        if hasattr(os, name):

            _patch(os, name, guard_paths(f"os.{name}", getattr(os, name), paths))

    _patch(shutil, "rmtree", guard_paths("shutil.rmtree", shutil.rmtree, [(0, "path", None)]))

    for name in ("connect", "connect_ex", "sendto", "sendmsg"):

        _patch(socket.socket, name, blocker("network", f"socket.{name}", method=True))

    for name in ("create_connection", "getaddrinfo", "gethostbyname", "gethostbyname_ex"):

        _patch(socket, name, blocker("network", f"socket.{name}"))

    _patch(subprocess.Popen, "_execute_child", blocker("subprocess", "subprocess.Popen", method=True))

    for name in ("system", "fork", "forkpty", "posix_spawn", "posix_spawnp", "execv", "execve"):

        _patch(os, name, blocker("subprocess", f"os.{name}"))

    # The patches above miss the C level (_socket.SocketType, pkgutil.get_data
    # reading ../.env: security review of 2026-10-23). An audit hook sees
    # every socket and open event wherever it comes from and cannot be
    # removed; it records the same violations.
    def audit(event, args):

        if event in AUDIT_NETWORK_EVENTS:

            sock = args[0] if args else None

            if getattr(sock, "family", None) == getattr(socket, "AF_UNIX", object()):

                return

            violation("network", event)

        if event == "open" and args and isinstance(args[0], (str, bytes, os.PathLike)):

            name = os.path.basename(os.fsdecode(args[0]))

            if name.startswith(".env"):

                violation("secrets", f"open {name}")

    sys.addaudithook(audit)

    try:

        import _posixsubprocess

        _patch(_posixsubprocess, "fork_exec", blocker("subprocess", "fork_exec"))

    except ImportError:

        pass

    _patch(llm_module, "make_groq_client", blocker("LLM call", "llm.make_groq_client", show_args=False))

    _patch(llm_module, "ollama_complete", blocker("LLM call", "llm.ollama_complete", show_args=False))


def remove_guards():

    while _ORIGINALS:

        owner, name, original = _ORIGINALS.pop()

        setattr(owner, name, original)


def longrepr_text(report):
    """pytest's failure text; for a skip, just its reason (pytest stores a skip as (path, line, reason))."""

    if isinstance(report.longrepr, tuple) and len(report.longrepr) == 3:

        return str(report.longrepr[2])

    try:

        return report.longreprtext or ""

    except Exception:

        return str(report.longrepr or "")


# ---- pytest hooks (registered only by `pytest -p tools.doc_tests`) ----

def pytest_configure():

    results = os.environ.get(RESULTS_ENV)

    if results:

        install_guards(results, os.environ.get(WRITABLE_ENV, "").split(os.pathsep))


def pytest_unconfigure():

    remove_guards()


def pytest_runtest_logstart(nodeid):

    _SANDBOX["current"] = nodeid

    sandbox_record({"event": "start", "nodeid": nodeid})


def pytest_runtest_logfinish(nodeid):

    sandbox_record({"event": "finish", "nodeid": nodeid})

    _SANDBOX["current"] = None


def pytest_runtest_logreport(report):

    sandbox_record({
        "event": "report",
        "nodeid": report.nodeid,
        "when": report.when,
        "outcome": report.outcome,
        "wasxfail": hasattr(report, "wasxfail"),
        "longrepr": longrepr_text(report)[-LONGREPR_CHARS:],
    })


def pytest_exception_interact(call, report):

    excinfo = call.excinfo

    sandbox_record({
        "event": "exception",
        "nodeid": report.nodeid,
        "when": getattr(report, "when", "collect"),
        "type": excinfo.typename,
        "message": str(excinfo.value)[:MESSAGE_CHARS],
        "frames": [[str(entry.path), entry.lineno + 1, entry.name] for entry in excinfo.traceback],
    })


def pytest_collectreport(report):

    if report.failed:

        sandbox_record({"event": "collect", "nodeid": report.nodeid, "longrepr": longrepr_text(report)[-LONGREPR_CHARS:]})


# ---- running the sandbox ----

def env_file_names(path=None):
    """Variable names (never values) set in the project's .env file."""

    path = Path(path or config.PROJECT_DIR / ".env")

    try:

        text = path.read_text(encoding="utf-8")

    except (OSError, UnicodeDecodeError):

        return []

    names = []

    for line in text.splitlines():

        line = line.strip()

        if line and not line.startswith("#") and "=" in line:

            names.append(line.split("=", 1)[0].strip().removeprefix("export ").strip())

    return names


def sandbox_environment(results, writable, scratch, with_key=False, environ=None, env_file=None):
    """
    The environment of the sandboxed pytest: no secrets (every secret-like
    name, including those in ../.env, is set empty so config.load_env_file
    cannot fill it back in), no inherited pytest options or coverage hooks,
    no bytecode writing, TMPDIR inside the sandbox, and the plugin's
    settings. with_key sets a placeholder Groq key: code that would call
    the LLM in a configured environment then reaches the LLM guard.
    """

    environ = os.environ if environ is None else environ

    env = {
        name: value for name, value in environ.items()
        if not SECRET_NAME.search(name) and not name.startswith(("PYTEST_", "COV_CORE_", "DOC_TESTS_"))
    }

    for name in env_file_names(env_file):

        if SECRET_NAME.search(name):

            env[name] = ""

    env.update({"GROQ_API_KEYS": "", "GROQ_API_KEY": "", "OLLAMA_MODEL": "", "HF_TOKEN": "", "SOURCEGRAPH_TOKEN": ""})

    if with_key:

        env["GROQ_API_KEYS"] = PLACEHOLDER_KEY

    env.update({
        RESULTS_ENV: str(results),
        WRITABLE_ENV: os.pathsep.join(str(path) for path in writable),
        "TMPDIR": str(scratch),
        "PYTHONDONTWRITEBYTECODE": "1",
    })

    return env


def read_records(path):
    """The plugin's JSON lines; a line cut by a timeout kill is skipped."""

    try:

        text = Path(path).read_text(encoding="utf-8")

    except OSError:

        return []

    records = []

    for line in text.splitlines():

        try:

            records.append(json.loads(line))

        except ValueError:

            continue

    return records


def run_sandboxed(test_path, with_key=False, timeout=PYTEST_TIMEOUT, runner=None):
    """
    Run one test file under the sandbox plugin: {"returncode", "output",
    "timed_out", "records"}. rag/pytest.ini and rag/ as rootdir apply even
    to a file outside rag/, tmp_path lives in a scratch directory that is
    removed afterwards, stdin is closed (breakpoint() cannot wait for a
    terminal), and a run that exceeds `timeout` is killed and reported
    with whatever it recorded so far instead of raising TimeoutExpired.
    """

    runner = runner or subprocess.run

    with tempfile.TemporaryDirectory(prefix="doc-tests-sandbox-") as folder:

        root = Path(folder)

        results = root / "results.jsonl"

        basetemp = root / "basetemp"

        scratch = root / "tmp"

        scratch.mkdir()

        env = sandbox_environment(results, [basetemp, scratch], scratch, with_key=with_key)

        command = [
            sys.executable, "-m", "pytest", str(test_path), "-q", "-p", "no:cacheprovider", "-p", PLUGIN,
            "-c", str(RAG_DIR / "pytest.ini"), "--rootdir", str(RAG_DIR), f"--basetemp={basetemp}", "--tb=short",
        ]

        timed_out = False

        try:

            result = runner(
                command, cwd=RAG_DIR, env=env, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL,
            )

            returncode, output = result.returncode, as_text(result.stdout) + as_text(result.stderr)

        except subprocess.TimeoutExpired as error:

            timed_out, returncode = True, None

            output = f"pytest timed out after {timeout} s\n" + as_text(error.stdout) + as_text(error.stderr)

        except OSError as error:

            returncode, output = None, f"pytest could not start: {error}"

        records = read_records(results)

    return {"returncode": returncode, "output": output, "timed_out": timed_out, "records": records}


def test_name(nodeid):
    """Function name of a pytest node id ("f.py::test_x[1-2]" -> "test_x")."""

    return str(nodeid).split("::")[-1].split("[", 1)[0]


def unfinished(run):
    """Test names that started but never finished (the one running when a timeout hit)."""

    started = [r["nodeid"] for r in run["records"] if r.get("event") == "start"]

    finished = {r["nodeid"] for r in run["records"] if r.get("event") == "finish"}

    return {test_name(nodeid) for nodeid in started if nodeid not in finished}


def run_candidate(code, module, docs_text, timeout=PYTEST_TIMEOUT, run=None):
    """
    Classify every test of `code` (verdicts in file order). The file runs
    from a scratch copy twice - without an LLM configured and with a
    placeholder key - so a test that only passes in one of the two (it
    would call the LLM, or fail in CI without a key) is caught. After a
    timeout the hung test is dropped and the rest run once more.
    """

    run = run or run_sandboxed

    names = test_units(code)

    hung = {}

    with tempfile.TemporaryDirectory(prefix="doc-tests-candidate-") as folder:

        path = Path(folder) / f"test_doc_{module}.py"

        for attempt in range(2):

            current = drop_units(code, set(hung))

            path.write_text(current, encoding="utf-8")

            plain = run(path, with_key=False, timeout=timeout)

            # After a hang the file runs again anyway; the keyed run waits for that
            keyed = None if plain["timed_out"] and attempt == 0 else run(path, with_key=True, timeout=timeout)

            stuck = set()

            for result in (plain, keyed):

                if result and result["timed_out"]:

                    stuck |= unfinished(result)

            stuck -= set(hung)

            hung.update({name: timeout for name in stuck})

            if not stuck or attempt == 1:

                break

        return classify(names, plain, keyed, test_path=path, docs_text=docs_text, source=current, hung=hung)


# ============================================================
# 7. Classification: PASS / FAIL / ERROR
# ============================================================
# FAIL means the test ran and the code did not do what the documentation
# says: an assertion or pytest.raises failed, or the code itself raised.
# ERROR means the test is broken: it does not collect or set up, uses a
# name / signature that does not exist or that the documentation never
# mentions, skips, hangs, reaches the sandbox guards, needs a package the
# unit-test environment does not have, or behaves differently with and
# without an LLM key.

# Raised by the test itself, these mean the test is broken
BROKEN_TEST_ERRORS = {"NameError", "UnboundLocalError", "SyntaxError", "IndentationError", "TabError", "FixtureLookupError"}

MISSING_PACKAGE_ERRORS = {"ImportError", "ModuleNotFoundError"}

# The test called a function with arguments its signature does not accept
SIGNATURE_ERROR = re.compile(
    r"takes \d+ positional argument|positional arguments? but \d+|missing \d+ required|unexpected keyword argument"
    r"|got multiple values for argument|takes no arguments"
)


def verdict(status, reason, **details):

    return {"status": status, "reason": reason, "observed": "", "line": None, "line_text": "", **details}


def group_cases(records):
    """
    ({test name: [case, ...]}, violations outside any test) from the
    plugin's records. A case is one pytest item - a parametrized test has
    several: {"nodeid", "started", "finished", "reports": {when: record},
    "exceptions": {when: record}, "violations": [...]}.
    """

    cases, outside = {}, []

    for record in records:

        event, nodeid = record.get("event"), record.get("nodeid")

        if event == "violation" and not nodeid:

            outside.append(record)

            continue

        if event not in ("start", "finish", "report", "exception", "violation") or not nodeid:

            continue

        if event == "exception" and record.get("when") == "collect":

            continue

        case = cases.setdefault(nodeid, {
            "nodeid": nodeid, "started": False, "finished": False, "reports": {}, "exceptions": {}, "violations": [],
        })

        if event == "start":

            case["started"] = True

        elif event == "finish":

            case["finished"] = True

        elif event == "report":

            case["reports"][record.get("when")] = record

        elif event == "exception":

            case["exceptions"][record.get("when")] = record

        else:

            case["violations"].append(record)

    grouped = {}

    for nodeid, case in cases.items():

        grouped.setdefault(test_name(nodeid), []).append(case)

    return grouped, outside


def where_raised(frames, test_path):
    """
    ("code", "file.py:LINE") when the exception came from inside the
    project's code - a frame under rag/ after the test's own last frame,
    test files and installed packages excluded - else ("test", None): the
    test raised it itself, possibly through the standard library or pytest.
    """

    if not test_path:

        return "test", None

    test_file = os.path.realpath(str(test_path))

    project = os.path.realpath(RAG_DIR)

    tests_dir = os.path.join(project, "tests")

    paths = [os.path.realpath(str(frame[0])) for frame in frames]

    last_test = max((index for index, path in enumerate(paths) if path == test_file), default=None)

    if last_test is None:

        return "test", None

    for index in range(len(paths) - 1, last_test, -1):

        path = paths[index]

        if path.startswith(project + os.sep) and not path.startswith(tests_dir + os.sep) and "site-packages" not in path:

            return "code", f"{os.path.relpath(path, project)}:{frames[index][1]}"

    return "test", None


def failing_line(frames, test_path, source):
    """(line number, text) of the innermost frame inside the test file: the assertion or call that failed."""

    if not test_path:

        return None, ""

    test_file = os.path.realpath(str(test_path))

    for path, line, _ in reversed(frames):

        if os.path.realpath(str(path)) == test_file:

            lines = source.splitlines()

            return line, (lines[line - 1].strip() if 0 < line <= len(lines) else "")

    return None, ""


def missing_name(kind, message):
    """The attribute or key an AttributeError / KeyError is about, or None."""

    if kind == "AttributeError":

        match = re.search(r"has no attribute '([^']+)'", message)

        return match.group(1) if match else None

    name = message.strip().strip("'\"")

    return name if re.fullmatch(r"[A-Za-z_][\w.-]*", name) else None


def is_mentioned(name, docs_text):

    return re.search(rf"(?<![\w]){re.escape(name)}(?![\w])", docs_text or "") is not None


def classify_failure(exception, test_path, docs_text, source=""):
    """The verdict for a failed call phase (see the rules above this section)."""

    if not exception:

        return verdict(FAIL, "the test failed (no exception details recorded)")

    kind = exception.get("type", "")

    message = exception.get("message", "")

    frames = exception.get("frames") or []

    where, location = where_raised(frames, test_path)

    line, line_text = failing_line(frames, test_path, source)

    details = {"observed": f"{kind}: {message}".strip(), "line": line, "line_text": line_text, "where": location}

    if kind == "SandboxViolation":

        return verdict(ERROR, message, **details)

    if kind in MISSING_PACKAGE_ERRORS:

        return verdict(ERROR, f"needs a package the unit-test environment does not have ({first_line(message)})", **details)

    if where == "code":

        return verdict(FAIL, f"the documented call raised {kind} inside {location}", **details)

    if kind == "Failed" and "DID NOT RAISE" in message:

        return verdict(FAIL, "the documented exception was not raised", **details)

    if kind in ("AssertionError", "Failed"):

        return verdict(FAIL, "the assertion on the documented behaviour failed", **details)

    if kind in BROKEN_TEST_ERRORS:

        return verdict(ERROR, f"broken test: {kind}: {first_line(message)}", **details)

    if kind in ("AttributeError", "KeyError"):

        name = missing_name(kind, message)

        thing = "attribute" if kind == "AttributeError" else "key"

        if name and is_mentioned(name, docs_text):

            return verdict(FAIL, f"the documentation mentions {name!r}, but there is no such {thing}", **details)

        if name:

            return verdict(ERROR, f"broken test: {kind} for {name!r}, which the documentation never mentions", **details)

    if kind == "TypeError" and SIGNATURE_ERROR.search(message):

        return verdict(ERROR, f"broken test: arguments the signature does not accept ({first_line(message)})", **details)

    return verdict(FAIL, f"{kind} while checking the documented result", **details)


def error_summary(case, when):
    """
    One line for a setup / teardown error: pytest's own "E   ..." line when
    there is one ("fixture 'x' not found" reads better than the
    FixtureLookupError tuple), else the exception, else the last line.
    """

    longrepr = case["reports"].get(when, {}).get("longrepr", "")

    marked = re.search(r"^E\s+(\S.*)$", longrepr, re.MULTILINE)

    if marked:

        return marked.group(1).strip()[:200]

    exception = case["exceptions"].get(when)

    if exception:

        return f"{exception.get('type')}: {first_line(exception.get('message'))}"

    return last_line(longrepr)


def classify_case(case, test_path=None, docs_text="", source=""):
    """The verdict for one pytest item from its reports, exception and violations."""

    if case["violations"]:

        first = case["violations"][0]

        return verdict(ERROR, f"sandbox: {first['kind']} blocked ({first['detail']})")

    reports = case["reports"]

    for when in ("setup", "call", "teardown"):

        report = reports.get(when)

        if report and report.get("outcome") == "skipped":

            return verdict(ERROR, f"skipped or xfail ({last_line(report.get('longrepr'))}): generated tests must not skip")

    if reports.get("setup", {}).get("outcome") == "failed":

        return verdict(ERROR, "setup failed: " + error_summary(case, "setup"))

    call = reports.get("call")

    if call is None:

        return verdict(ERROR, "did not run to the end (pytest was stopped)")

    if call.get("wasxfail"):

        return verdict(ERROR, "marked xfail: generated tests must assert, not expect a failure")

    if call.get("outcome") == "failed":

        return classify_failure(case["exceptions"].get("call"), test_path, docs_text, source)

    if reports.get("teardown", {}).get("outcome") == "failed":

        return verdict(ERROR, "teardown failed: " + error_summary(case, "teardown"))

    return verdict(PASS, "")


def combine(verdicts):
    """One verdict for a test from its parametrized cases: any FAIL first (the mismatch matters most), then any ERROR."""

    for status in (FAIL, ERROR):

        hits = [v for v in verdicts if v["status"] == status]

        if hits:

            chosen = dict(hits[0])

            if len(verdicts) > 1:

                chosen["reason"] += f" ({len(hits)} of {len(verdicts)} parametrized cases)"

            return chosen

    return verdicts[0] if verdicts else verdict(ERROR, "no result recorded")


def classify_run(names, run, test_path=None, docs_text="", source="", hung=None):
    """[{"name", "status", "reason", ...}] for `names` from one sandbox run."""

    hung = hung or {}

    grouped, outside = group_cases(run["records"])

    collect_errors = [r for r in run["records"] if r.get("event") == "collect"]

    verdicts = []

    for name in names:

        if name in hung:

            result = verdict(ERROR, f"hung: pytest was stopped after {hung[name]} s while this test ran (tests must not hang)")

        elif outside:

            result = verdict(ERROR, f"sandbox: {outside[0]['kind']} blocked while the test file was imported ({outside[0]['detail']})")

        elif name in grouped:

            result = combine([classify_case(case, test_path, docs_text, source) for case in grouped[name]])

        elif collect_errors:

            result = verdict(ERROR, "the test file could not be collected: " + last_line(collect_errors[0].get("longrepr")))

        elif run.get("timed_out"):

            result = verdict(ERROR, "not run: pytest timed out on an earlier test")

        else:

            result = verdict(ERROR, f"not run (pytest exit code {run.get('returncode')}): {last_line(run.get('output'))}")

        verdicts.append({"name": name, **result})

    return verdicts


def classify(names, plain, keyed=None, test_path=None, docs_text="", source="", hung=None):
    """
    Verdicts for `names` from the run without an LLM key (`plain`) and,
    when given, the run with a placeholder key (`keyed`). A test whose
    status differs between the two is an ERROR: kept, it would call the
    LLM (burning scarce keys) or fail wherever a key is (not) configured.
    """

    first = classify_run(names, plain, test_path, docs_text, source, hung)

    if keyed is None:

        return first

    second = classify_run(names, keyed, test_path, docs_text, source, hung)

    merged = []

    for without, with_key in zip(first, second, strict=True):

        if without["status"] == with_key["status"]:

            merged.append(without)

            continue

        detail = with_key if with_key["status"] != PASS else without

        merged.append({
            **detail,
            "status": ERROR,
            "reason": (
                f"depends on whether an LLM key is configured: {without['status']} without a key, "
                f"{with_key['status']} with a placeholder key ({detail['reason']})"
            ),
        })

    return merged


# ============================================================
# 8. Kept file
# ============================================================

def kept_header(module, model, sources, date, report):
    """The AUTO-GENERATED header: model, documentation used, date, and where the dropped mismatches are listed."""

    lines = [
        f"# AUTO-GENERATED by tools/doc_tests.py from {module}.py on {date} with {model}.",
        "# Documentation-based tests: written from the documentation only, never from the code:",
    ]

    lines += [f"#   - {source}" for source in sources]

    lines += [
        "# Every test here passed against the code at generation time. Tests whose documented",
        f"# claim the code does not satisfy are not kept: see {report}.",
        "# Review before trusting; regenerate when the documentation changes.",
    ]

    return "\n".join(lines) + "\n\n"


def kept_body(code, keep):
    """The test file reduced to the tests in `keep`, without orphaned imports."""

    dropped = set(test_units(code)) - set(keep)

    return tidy(remove_unused_imports(drop_units(code, dropped)))


def ruff_command():
    """The ruff executable (the venv's, else PATH), or None."""

    beside = Path(sys.executable).parent / "ruff"

    if beside.is_file():

        return str(beside)

    return shutil.which("ruff")


def lint_findings(code, runner=None):
    """
    [{"code", "message", "line"}] from ruff with the project's settings
    (rag/ruff.toml), run on the text through stdin. The kept file joins
    the suite that CI lints, so it must be clean. None when ruff is not
    available or fails.
    """

    command = ruff_command()

    if not command:

        return None

    runner = runner or subprocess.run

    try:

        result = runner(
            [command, "check", "--no-cache", "--config", str(RAG_DIR / "ruff.toml"), "--output-format", "json",
             "--stdin-filename", "tests/generated/test_doc.py", "-"],
            input=code, capture_output=True, text=True, timeout=60, cwd=RAG_DIR,
        )

        # 0 = clean, 1 = findings; anything else is ruff failing, not a clean file
        if result.returncode not in (0, 1):

            return None

        findings = json.loads(result.stdout or "[]")

    except (OSError, ValueError, subprocess.TimeoutExpired):

        return None

    return [
        {"code": f.get("code") or "?", "message": f.get("message", ""), "line": (f.get("location") or {}).get("row", 0)}
        for f in findings if isinstance(f, dict)
    ]


def lint_kept(code, keep, lint=None):
    """
    (keep, dropped {name: reason}, notes): passing tests with lint findings
    (an unused variable, `== None` ...) are dropped, at most three rounds.
    A finding outside every test (in the imports) would fail the lint job
    for the whole file, so nothing is kept then.
    """

    lint = lint or lint_findings

    keep, dropped, notes = list(keep), {}, []

    for _ in range(3):

        if not keep:

            break

        body = kept_body(code, keep)

        findings = lint(body)

        if findings is None:

            notes.append("ruff was not available, so the kept file was not linted.")

            break

        spans = unit_spans(body)

        per_test, outside = {}, []

        for finding in findings:

            owner = next((name for name, (start, end) in spans.items() if start <= finding["line"] <= end), None)

            text = f"{finding['code']} {finding['message']}"

            if owner:

                per_test.setdefault(owner, []).append(text)

            else:

                outside.append(f"line {finding['line']}: {text}")

        if outside:

            notes.append("The file would fail the project lint outside any test, so nothing was kept: " + "; ".join(outside[:5]))

            dropped.update({name: "not kept: the file failed the project lint outside the tests" for name in keep})

            return [], dropped, notes

        if not per_test:

            break

        for name, problems in per_test.items():

            dropped[name] = "passed, but fails the project lint (ruff " + "; ".join(problems[:3]) + ")"

        keep = [name for name in keep if name not in per_test]

    return keep, dropped, notes


def write_kept(code, keep, header, path, docs_text, run=None):
    """
    (kept names, dropped {name: reason}, notes): write the tests in `keep`
    to `path` and run them there once more (sandboxed, without a key), so
    that a test that passed only next to a dropped one is caught where the
    suite will run it. Whatever still fails is dropped; if the file cannot
    be made to pass it is removed. Nothing is written when `keep` is empty
    (an older file from an earlier run is then left as it is).
    """

    run = run or run_sandboxed

    keep, dropped, notes = list(keep), {}, []

    if not keep:

        return keep, dropped, notes

    path = Path(path)

    path.parent.mkdir(parents=True, exist_ok=True)

    (path.parent / "__init__.py").touch()

    try:

        for attempt in range(2):

            text = header + kept_body(code, keep)

            path.write_text(text, encoding="utf-8")

            results = classify_run(keep, run(path, with_key=False), test_path=path, docs_text=docs_text, source=text)

            broken = {r["name"]: r for r in results if r["status"] != PASS}

            if not broken:

                return keep, dropped, notes

            for name, result in broken.items():

                dropped[name] = f"passed alone, but failed when re-run in {display(path)}: {result['reason']}"

            keep = [name for name in keep if name not in broken]

            if not keep or attempt == 1:

                break

    except BaseException:

        path.unlink(missing_ok=True)

        raise

    path.unlink(missing_ok=True)

    dropped.update({name: f"not kept: {display(path)} could not be made to pass" for name in keep})

    notes.append(f"{display(path)} was removed: the re-run in place kept failing.")

    return [], dropped, notes


# ============================================================
# 9. Report
# ============================================================

# A rejected reply is shown in the report up to this size
REJECTED_CODE_CHARS = 8000


def cell(text, limit=300):
    """Text that fits in one Markdown table cell."""

    text = " ".join(str(text or "").split()).replace("|", "\\|")

    return text if len(text) <= limit else text[:limit - 3] + "..."


def observed_block(text, max_lines=15, max_chars=1500):
    """The observed exception text for a code block: memory addresses masked (they change every run), fences defused."""

    text = re.sub(r" at 0x[0-9a-fA-F]+", " at 0x...", str(text or ""))

    lines = text.strip().splitlines()[:max_lines]

    return "\n".join(lines)[:max_chars].replace("```", "'''")


def render_report(record):
    """The Markdown report (also the GitHub step summary)."""

    tests = record.get("tests", [])

    counts = collections.Counter(test["status"] for test in tests)

    kept = [test for test in tests if test.get("kept")]

    lines = [
        f"# Documentation-based tests - `{record['module']}.py` ({record['when']})",
        "",
        f"Command (from `rag/`): `{record['command']}`",
        "",
        "The LLM saw only the documentation listed below - the module docstring, the public signatures and "
        "their docstrings (extracted with `ast`; function bodies were not shown) and the extra Markdown - and "
        "wrote tests for what it promises. The tests ran against the real code in a sandboxed pytest "
        "(no network, no LLM, no subprocesses, file writes only in tmp_path, no secrets), once without and "
        "once with a placeholder LLM key.",
        "",
        f"Model: `{record.get('model') or '-'}` (provider `{record.get('provider') or '-'}`); prompt "
        f"{record['prompt_chars']:,} chars (~{record['prompt_chars'] // 4:,} tokens), reply capped at {MAX_TOKENS} tokens"
        + (f", answered in {record['generation_s']} s" if record.get("generation_s") is not None else "") + ".",
        "",
        "## Documentation used",
        "",
    ]

    lines += [f"- {source}" for source in record["sources"]]

    lines += [
        "",
        "## Result",
        "",
        "| generated | passed | failed (doc/code mismatch) | errored (broken test) | kept |",
        "|---:|---:|---:|---:|---:|",
        f"| {len(tests)} | {counts[PASS]} | {counts[FAIL]} | {counts[ERROR]} | {len(kept)} |",
        "",
    ]

    if record.get("kept_file") and kept:

        lines += [f"Kept: `{record['kept_file']}` ({len(kept)} test(s)).", ""]

    else:

        lines += ["Nothing was kept (no test both passed and survived the checks).", ""]

    if record.get("llm_error"):

        lines += [f"**The LLM request failed:** {record['llm_error']}", ""]

    if record.get("rejected"):

        lines += ["**The reply was rejected:** " + "; ".join(record["rejected"]), ""]

        if record.get("reply_code"):

            code = record["reply_code"][:REJECTED_CODE_CHARS].replace("```", "'''")

            lines += ["<details><summary>Rejected test file</summary>", "", "```python", code.rstrip(), "```", "", "</details>", ""]

    failed = [test for test in tests if test["status"] == FAIL]

    lines += ["## Documentation vs implementation mismatches to review", ""]

    if not failed:

        lines += ["None: every test that ran cleanly agrees with the documentation.", ""]

    else:

        lines += [
            "Each item is a documented claim the code does not satisfy: fix the documentation or the code. "
            "These tests are not in the suite.",
            "",
        ]

    for number, test in enumerate(failed, 1):

        where = f" (test line {test['line']}: `{test['line_text']}`)" if test.get("line") and test.get("line_text") else ""

        lines += [
            f"### {number}. `{test['name']}`",
            "",
            f"**Documented claim:** {test['claim']}",
            "",
            f"**Observed behaviour:** {test['reason']}{where}.",
            "",
        ]

        if test.get("observed"):

            lines += ["```text", observed_block(test["observed"]), "```", ""]

        lines += ["<details><summary>Generated test</summary>", "", "```python", test["source"].rstrip(), "```", "", "</details>", ""]

    errored = [test for test in tests if test["status"] == ERROR]

    if errored:

        lines += ["## Broken generated tests (dropped)", "", "| test | why |", "|---|---|"]

        lines += [f"| `{test['name']}` | {cell(test['reason'])} |" for test in errored]

        lines.append("")

    passed = [test for test in tests if test["status"] == PASS]

    if passed:

        lines += ["## Passing tests", "", "| test | documented claim | kept |", "|---|---|---|"]

        lines += [
            f"| `{test['name']}` | {cell(test['claim'], 200)} | {'yes' if test.get('kept') else cell(test.get('kept_note') or 'no', 200)} |"
            for test in passed
        ]

        lines.append("")

    if record.get("notes"):

        lines += ["## Notes", ""] + [f"- {note}" for note in record["notes"]] + [""]

    return "\n".join(lines)


def write_report(record, output=None):

    path = Path(output) if output else REPORTS_DIR / f"doc-tests-{record['date']}-{record['module']}.md"

    path.parent.mkdir(parents=True, exist_ok=True)

    text = render_report(record)

    path.write_text(text, encoding="utf-8")

    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):

        with open(summary, "a", encoding="utf-8") as file:

            file.write(text + "\n")

    return path


# ============================================================
# 10. Main
# ============================================================

def evaluate_reply(reply, record, docs_text, header_for, kept_path, run=None, lint=None):
    """
    Turn the reply into classified tests and the kept file; fills
    record["tests"], ["kept_file"], ["notes"], ["rejected"]. Returns the
    exit code: 1 when no generated test could even run, else 0.
    """

    module = record["module"]

    code = extract_code(reply)

    record["reply_code"] = code

    if not code.strip():

        record["rejected"] = ["the reply held no Python code (cut off while reasoning?)"]

        return 1

    try:

        code, broken = split_syntax_errors(code)

        code = dedupe_test_names(code)

    except SyntaxError as error:

        record["rejected"] = [f"syntax error outside the tests: {error}"]

        return 1

    file_problems, per_test = static_problems(code, module)

    if file_problems:

        record["rejected"] = [f"unsafe code outside the tests: {', '.join(file_problems)}"]

        return 1

    details = unit_details(code)

    runnable = drop_units(code, set(per_test))

    names = test_units(runnable)

    if not names and not per_test and not broken:

        record["rejected"] = ["the reply held no test functions"]

        return 1

    results = {}

    if names:

        print(f"Running {len(names)} generated test(s) in the sandbox (no network, no LLM, no subprocesses, writes only in tmp_path)...")

        results = {v["name"]: v for v in run_candidate(runnable, module, docs_text, run=run)}

    tests = []

    for name in test_units(code):

        if name in per_test:

            result = verdict(ERROR, "unsafe, not run: " + ", ".join(per_test[name]))

        else:

            result = results[name]

        tests.append({"name": name, **result, **details[name], "kept": False, "kept_note": ""})

    for name, error, source in broken:

        tests.append({
            "name": name, **verdict(ERROR, f"syntax error, not run (the reply was probably cut off): {error}"),
            "claim": "", "source": source, "kept": False, "kept_note": "",
        })

    record["tests"] = tests

    for test in tests:

        print(f"  {test['status']:<5}  {test['name']}" + (f" - {first_line(test['reason'], 150)}" if test["reason"] else ""))

    passing = [test["name"] for test in tests if test["status"] == PASS]

    keep, dropped, notes = lint_kept(runnable, passing, lint=lint)

    header = header_for(record)

    final, more, more_notes = write_kept(runnable, keep, header, kept_path, docs_text, run=run)

    dropped.update(more)

    record["notes"] = notes + more_notes

    for test in tests:

        test["kept"] = test["name"] in final

        test["kept_note"] = dropped.get(test["name"], "")

    record["kept_file"] = display(kept_path) if final else None

    if not final and kept_path.exists():

        record["notes"].append(f"{display(kept_path)} from an earlier run was left unchanged.")

    # Nothing ran (every test unsafe or cut off): the reply was not usable
    return 0 if names else 1


def main(argv=None):

    argv = sys.argv[1:] if argv is None else list(argv)

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    parser.add_argument("module", help="module of rag/ to test from its documentation (e.g. sourcegraph.py)")

    parser.add_argument(
        "--docs", action="append", default=[], metavar="PATH[#HEADING]",
        help="extra Markdown documentation: a whole file or the section under one heading (repeatable)",
    )

    parser.add_argument("--model", help="model id from config.LLM_MODELS (default GROQ_MODEL); ollama:<name> asks the local model")

    parser.add_argument("--dry-run", action="store_true", help="build and print the prompt and its size; no LLM call, nothing written")

    parser.add_argument("--output", help="markdown report path (default reports/doc-tests-<date>-<module>.md)")

    args = parser.parse_args(argv)

    try:

        module_path, module = resolve_module(args.module)

        spec = extract_spec(module_path.read_text(encoding="utf-8"), module)

        docs = [load_doc(argument) for argument in args.docs]

        llm_module.validate_model(args.model)

    except (OSError, SyntaxError, UnicodeDecodeError, ValueError) as error:

        print(f"doc_tests: {error}")

        return 2

    prompt, docs = build_prompt(module, spec, docs)

    sources = docs_used(module_path, spec, docs)

    requested = args.model or config.GROQ_MODEL

    if len(prompt) > MAX_PROMPT_CHARS:

        print(
            f"Warning: the documentation of {module}.py alone makes a {len(prompt):,}-char prompt (budget "
            f"{MAX_PROMPT_CHARS:,}); Groq's free tier may refuse it (8K tokens per minute)."
        )

    if args.dry_run:

        print(f"DRY RUN - documentation-based test prompt for {module}.py (no LLM call, nothing written)")

        print("Documentation used:")

        for source in sources:

            print(f"  - {source}")

        print(f"Prompt: {len(prompt):,} chars (~{len(prompt) // 4:,} tokens); reply capped at max_tokens={MAX_TOKENS}; model {requested}")

        print("-" * 72)

        print(prompt)

        return 0

    llm = get_llm(max_tokens=MAX_TOKENS, model=args.model)

    if llm is None:

        print("No LLM configured (GROQ_API_KEY/GROQ_API_KEYS or OLLAMA_MODEL): skipping documentation-based test generation.")

        return 0

    local = llm_module.is_local_model(args.model)

    if not getattr(llm, "api_keys", None) and not local:

        print(
            "No Groq key configured (GROQ_API_KEYS/GROQ_API_KEY): skipping documentation-based test generation. "
            "The local model answers only when asked for by name (--model ollama:<name>)."
        )

        return 0

    now = datetime.datetime.now()

    record = {
        "module": module,
        "date": now.strftime("%Y-%m-%d"),
        "when": now.strftime("%Y-%m-%d %H:%M"),
        "command": "python tools/doc_tests.py " + shlex.join(argv),
        "sources": sources,
        "prompt_chars": len(prompt),
        "model": None,
        "provider": None,
        "generation_s": None,
        "tests": [],
        "kept_file": None,
        "notes": [],
    }

    report_path = Path(args.output) if args.output else REPORTS_DIR / f"doc-tests-{record['date']}-{module}.md"

    print(f"Documentation for {module}.py: {len(prompt):,}-char prompt; asking {requested} for tests (max_tokens={MAX_TOKENS})...")

    started = time.monotonic()

    try:

        reply = invoke_with_retry(llm, prompt, attempts=2, max_wait=20, fallback=local)

    except LLMRequestError as error:

        record["llm_error"] = str(error)

        print(f"LLM request failed: {error}")

        print(f"Report written to {write_report(record, report_path)}")

        return 1

    record["generation_s"] = round(time.monotonic() - started, 1)

    record["model"] = llm_module.last_model() or requested

    record["provider"] = llm_module.last_provider()

    print(f"Reply from {record['model']} ({record['provider']}) in {record['generation_s']} s.")

    header_sources = [f"module and public docstrings of {display(module_path)}"] + [
        doc["label"] + (" (truncated to the prompt budget)" if doc["truncated"] else "") for doc in docs if doc["shown"]
    ]

    def header_for(rec):

        return kept_header(module, rec["model"], header_sources, rec["date"], display(report_path))

    # What the LLM was told (the rules' own examples excluded): a missing
    # key or attribute that appears here is a documented one
    docs_text = render_spec(spec) + "".join(doc["shown"] for doc in docs)

    status = evaluate_reply(reply, record, docs_text, header_for, OUT_DIR / f"test_doc_{module}.py")

    counts = collections.Counter(test["status"] for test in record["tests"])

    if record.get("rejected"):

        print("Reply rejected: " + "; ".join(record["rejected"]))

    else:

        print(
            f"{len(record['tests'])} generated: {counts[PASS]} passed, {counts[FAIL]} failed (doc/code mismatch), "
            f"{counts[ERROR]} errored (broken test); kept {sum(t['kept'] for t in record['tests'])}"
            + (f" in {record['kept_file']}" if record["kept_file"] else "")
        )

    print(f"Report written to {write_report(record, report_path)}")

    return status


if __name__ == "__main__":

    sys.exit(main())
