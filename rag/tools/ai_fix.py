"""
Sweep-style "issue -> patch" automation for this repository (and, in a
scratch worktree, for the indexed Ushahidi checkout).

Flow:  issue text -> retrieve the relevant code -> prompt the LLM for ONE
unified diff (at most two files, max_tokens 900) -> new git worktree under
.ai-fix/<slug> on branch ai-fix/<slug> from HEAD -> validate the diff and
apply it there (git apply --recount, then with --ignore-whitespace, then
patch --fuzz=2; every method is dry-run first so a half-applied patch is
never left behind) -> run the unit suite there (repo self only) ->
reports/ai-fix-<date>-<slug>.md with the issue, the retrieved context,
the diff, the apply and test results and the next steps.

Retrieval: the definitions of the functions/classes the issue names
(git grep at HEAD), then the running app's hybrid search (GET /api/search),
or `git grep` over the issue's words when the app is unreachable /
--no-api, or exactly the files given with --files. Every chunk is re-read
from the repository at HEAD - the commit the worktree starts from - so the
model sees the exact text and line numbers its diff has to apply to: the
vector index may be older than HEAD, and its chunks lose the indentation
of their first line.

Safety: the main working tree is never modified and nothing is committed,
pushed or deleted; files change only inside the new worktree (the report
goes to reports/). A diff is refused when it touches a file that was not
retrieved, more than two files, an absolute or ".." path, anything under
.git or behind a symlink, or when it renames, creates or deletes files,
changes modes or carries binary data. The tests execute the patched
(LLM-written) code locally, with API keys and tokens removed from their
environment; pass --no-run-tests to review the diff first. A human
reviews the branch and keeps it or removes the worktree.

Usage (from rag/, host venv):
    python tools/ai_fix.py --issue "generate_tests.run_pytest does not catch TimeoutExpired" --dry-run
    python tools/ai_fix.py --issue-file issue.md --repo self --k 5
    python tools/ai_fix.py --issue "..." --files rag/tools/ai_review.py --no-run-tests
    python tools/ai_fix.py --issue "..." --repo ushahidi --no-api    # grep retrieval, no tests

Exit codes: 0 patch applied (or --dry-run / no LLM configured), 1 nothing
retrieved or no usable diff, 2 the diff did not apply, 3 tests failed on
the patched worktree. Without a Groq key / OLLAMA_MODEL the script
explains and exits 0 (CI jobs never fail on a missing secret).
"""

import argparse
import ast
import datetime
import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path, PurePosixPath

RAG_DIR = Path(__file__).resolve().parent.parent

sys.path.insert(0, str(RAG_DIR))

import config  # noqa: E402
import llm as llm_module  # noqa: E402
from llm import LLMRequestError, UnknownModelError, get_llm, invoke_with_retry, strip_reasoning  # noqa: E402


REPORTS_DIR = config.PROJECT_DIR / "reports"

# Scratch worktrees live here (gitignored); one directory per issue slug
WORKTREES_DIR = config.PROJECT_DIR / ".ai-fix"

BRANCH_PREFIX = "ai-fix/"

# Repositories a patch may target: name -> git checkout root
REPO_ROOTS = {"self": config.PROJECT_DIR, "ushahidi": config.REPO_PATH}

DEFAULT_REPO = "self"

DEFAULT_API = os.environ.get("HUB_API", "http://localhost:8080")

API_TIMEOUT = 60

DEFAULT_K = 5

# GET /api/search accepts k in 1..30 and q up to 500 characters (app.py)
API_MAX_K = 30

API_MAX_QUERY = 500

# One patch request: ~9,000 chars of context (~2.3K tokens) plus a 900-token
# reply stays inside the free tier's 8K tokens/min, so a fix can follow an
# /api/ask without waiting (2026-10-21)
MAX_TOKENS = 900

CONTEXT_CHARS = 2500

MAX_CONTEXT_CHARS = 9000

# --files: whole files are shown up to this size (the LLM must see real
# line numbers, so a file is cut, never sampled)
FILE_CHARS = 6000

# git grep fallback: file types searched and the window shown around hits
GREP_GLOBS = ["*.py", "*.php", "*.md", "*.js", "*.sh", "*.yml", "*.yaml", "*.html", "*.css", "*.toml", "*.ini", "*.txt"]

GREP_WINDOW = 25

MAX_KEYWORDS = 8

# Definitions of identifiers named in the issue ("rag_api.effective_repo"):
# the most specific evidence there is, shown before the search results
DEFINITION_GLOBS = ["*.py", "*.php", "*.js"]

MAX_DEFINITIONS = 3

# Lines shown after a non-Python definition (Python uses the real span)
DEFINITION_LINES = 40

# File extensions that end a dotted name in issue text ("ai_review.py")
FILE_EXTENSIONS = {"py", "php", "js", "md", "json", "yml", "yaml", "sh", "html", "css", "txt", "toml", "ini"}

# At most this many files in one patch (a Sweep-style fix is small by design)
MAX_PATCH_FILES = 2

# The unit suite takes ~1 s; the whole pytest run is cut here so a patch
# that introduces an infinite loop cannot hang the tool
TEST_TIMEOUT = 600

SLUG_CHARS = 40

STOPWORDS = {
    "the", "and", "that", "this", "with", "when", "from", "into", "does", "doesn", "should", "would", "could", "have",
    "been", "being", "there", "their", "which", "where", "what", "while", "about", "after", "before", "because", "also",
    "then", "than", "them", "they", "will", "make", "sure", "only", "some", "such", "each", "even", "ever", "very",
    "please", "issue", "error", "bug", "fix", "file", "files", "code", "function", "method", "class", "line", "lines",
    "instead", "currently", "always", "never", "still", "just", "like", "need", "needs", "used", "uses", "using",
}

# A bare NO-PATCH line is the model's honest way out
NO_PATCH = "NO-PATCH"

DEV_NULL = "/dev/null"

PROMPT = """You are an automated maintainer (in the style of Sweep.dev) for the repository "{repo}". A developer filed the issue below; retrieval found the code shown after it. Write the fix.

ISSUE:
{issue}

RELEVANT CODE (retrieved for this issue; every path is relative to the repository root, line numbers are real):
{context}

Rules:
1. Fix the issue with the smallest change a reviewer would accept. Touch at most {max_files} files, and only files shown above (you may add a test to a shown test file).
2. Output ONE unified diff and nothing else: no prose, no markdown fences, no JSON. Begin with "--- a/<path>" and "+++ b/<path>" for each file, then hunks whose "@@ -start,count +start,count @@" headers use the real line numbers shown above. Copy context lines exactly, indentation included, from the code above.
3. Keep the file's existing style (blank lines between statements, docstrings) and do not rename public functions.
4. If the issue cannot be fixed from the code shown, output exactly one line: {no_patch}: <what is missing>.
"""

# Headers git can apply but this tool refuses: they rename, copy, change
# modes (a symlink is mode 120000) or carry binary data, none of which a
# small reviewed text fix needs
REFUSED_HEADER = re.compile(
    r"^(?:old mode|new mode|deleted file mode|new file mode|rename from|rename to|copy from|copy to|"
    r"similarity index|dissimilarity index|GIT binary patch|Binary files )"
)

# Environment variables never handed to the test run of LLM-written code
SECRET_NAME = re.compile(r"(?:KEY|KEYS|TOKEN|SECRET|PASSWORD|CREDENTIALS?)$|^(?:GROQ|HF|OPENAI|ANTHROPIC|AWS|GH|GITHUB)_", re.IGNORECASE)

# Swappable for tests (no network, no subprocess)
urlopen = urllib.request.urlopen

run = subprocess.run


class RetrievalUnavailable(RuntimeError):
    """The app did not answer /api/search (connection refused, timeout, HTTP error, bad JSON)."""


class GitError(RuntimeError):
    """A git command could not run (git missing, timeout) or failed where it must not."""


class WorktreeError(GitError):
    """git worktree add failed (not a repository root, branch exists), or a path is not a scratch worktree."""


# ============================================================
# 1. Issue text -> slug, keywords, named identifiers
# ============================================================

_IDENTIFIER = re.compile(
    r"[A-Za-z_][A-Za-z0-9_]*(?:\.[A-Za-z_][A-Za-z0-9_]*)+|[a-z]+(?:_[a-z0-9]+)+|[A-Z][a-z0-9]+(?:[A-Z][a-z0-9]+)+|[a-z]+[A-Z]\w+"
)


def slugify(text, max_length=SLUG_CHARS):
    """"Fix run_pytest TimeoutExpired!" -> "fix-run-pytest-timeoutexpired" (lowercase, dashes, cut at a word)."""

    words = re.findall(r"[A-Za-z0-9]+", str(text or "").lower())

    slug = ""

    for word in words:

        candidate = f"{slug}-{word}" if slug else word

        if len(candidate) > max_length:

            break

        slug = candidate

    return slug or "issue"


def issue_keywords(text, limit=MAX_KEYWORDS):
    """
    Search terms for the grep fallback, most specific first: identifiers
    (CamelCase, snake_case, dotted names, file names) before plain words
    of four or more letters that are not stop words. De-duplicated,
    original case kept (git grep is case-sensitive by default; the caller
    adds -i).
    """

    text = str(text or "")

    identifiers = _IDENTIFIER.findall(text)

    words = [w for w in re.findall(r"[A-Za-z][A-Za-z0-9]{3,}", text) if w.lower() not in STOPWORDS]

    seen, keywords = set(), []

    for term in identifiers + words:

        key = term.lower()

        if key in seen or key in STOPWORDS:

            continue

        seen.add(key)

        keywords.append(term)

        if len(keywords) >= limit:

            break

    return keywords


def issue_identifiers(text):
    """
    (names, file_hints): the function/class names an issue mentions and
    the module or file names around them. "rag_api.effective_repo" gives
    the name effective_repo with the hint rag_api; "ai_review.py" is a
    file (hint ai_review), not a name. Only identifier-shaped words count
    (snake_case, CamelCase, dotted), so ordinary prose never triggers a
    definition lookup.
    """

    names, hints = [], []

    for term in _IDENTIFIER.findall(str(text or "")):

        parts = [p for p in term.split(".") if p]

        if len(parts) > 1 and parts[-1].lower() in FILE_EXTENSIONS:

            hints.append(parts[-2])

            continue

        *modules, name = parts

        hints.extend(modules)

        if len(name) >= 3 and name not in names:

            names.append(name)

    return names, hints


# ============================================================
# 2. The repository at HEAD (what the worktree starts from)
# ============================================================

def git(args, cwd, runner=None, check=False, timeout=120, input=None):
    """
    Run git in `cwd` with UTF-8 output (undecodable bytes replaced). A
    missing git or a timeout raises GitError; check=True also raises
    (as WorktreeError) when git exits non-zero.
    """

    runner = runner or run

    try:

        result = runner(
            ["git", *args], cwd=str(cwd), capture_output=True, text=True, encoding="utf-8", errors="replace",
            timeout=timeout, input=input,
        )

    except (OSError, subprocess.TimeoutExpired) as error:

        raise GitError(f"git {' '.join(args[:2])} failed: {error}") from error

    if check and result.returncode != 0:

        raise WorktreeError((result.stderr or result.stdout or "git failed").strip()[:400])

    return result


class HeadFiles:
    """
    Text of tracked files at HEAD of one repository (`git show HEAD:path`),
    cached per file. Reading HEAD rather than the disk matters twice: the
    worktree is created from HEAD (uncommitted edits are not in it), and
    the diff the model writes must match that text exactly.
    """

    def __init__(self, root, runner=None):

        self.root = Path(root)

        self.runner = runner

        self.cache = {}

    def text(self, path):
        """The file's text at HEAD, or None when HEAD has no such file."""

        if path not in self.cache:

            result = git(["show", f"HEAD:{path}"], self.root, runner=self.runner)

            self.cache[path] = result.stdout if result.returncode == 0 else None

        return self.cache[path]

    def lines(self, path):

        text = self.text(path)

        return None if text is None else text.splitlines()


def head_commit(root, runner=None):
    """Short id of HEAD in `root`, or "" when it cannot be read."""

    try:

        result = git(["rev-parse", "--short", "HEAD"], root, runner=runner)

    except GitError:

        return ""

    return result.stdout.strip() if result.returncode == 0 else ""


def dirty_files(root, runner=None):
    """Tracked files whose working-tree version differs from HEAD (those edits are not in the worktree)."""

    try:

        result = git(["diff", "--name-only", "HEAD"], root, runner=runner)

    except GitError:

        return set()

    return {line.strip() for line in (result.stdout or "").splitlines() if line.strip()}


def locate_chunk(lines, chunk_lines, start_line, name=None):
    """
    1-based line where an indexed chunk starts inside `lines` (the file at
    HEAD), or None when it is gone. Lines are compared stripped, because a
    chunk's first line lost its indentation when it was extracted. Tries
    the indexed position, then the chunk's first non-blank line when it is
    distinctive (nearest match to the indexed position), then a
    def / function / class line with the chunk's `name`.
    """

    wanted = [line.strip() for line in chunk_lines]

    start = max(1, int(start_line or 1))

    if wanted and [line.strip() for line in lines[start - 1:start - 1 + len(wanted)]] == wanted:

        return start

    def nearest(numbers):

        numbers = [n for n in numbers if n >= 1]

        return min(numbers, key=lambda n: (abs(n - start), n)) if numbers else None

    offset, anchor = next(((i, w) for i, w in enumerate(wanted) if w), (0, ""))

    stripped = [line.strip() for line in lines]

    # A short or repeated line ("return None", "}") would match the wrong place
    if len(anchor) >= 10 and stripped.count(anchor) <= 3:

        found = nearest([i + 1 - offset for i, line in enumerate(stripped) if line == anchor])

        if found:

            return found

    if name:

        pattern = re.compile(rf"\b(?:def|function|class)\s+&?{re.escape(name)}\b")

        found = nearest([i + 1 for i, line in enumerate(lines) if pattern.search(line)])

        if found:

            return found

    return None


def refresh_context(context, lines):
    """
    The context re-read from the file at HEAD: located with locate_chunk,
    content replaced by the file's real lines (same length as the indexed
    chunk). None when the chunk no longer exists at HEAD.
    """

    chunk_lines = context["content"].splitlines()

    start = locate_chunk(lines, chunk_lines, context.get("start_line"), context.get("name"))

    if start is None:

        return None

    end = min(len(lines), start + max(len(chunk_lines), 1) - 1)

    refreshed = dict(context, start_line=start, end_line=end, content="\n".join(lines[start - 1:end]))

    if start != context.get("start_line"):

        refreshed["note"] = f"indexed at lines {context.get('start_line')}-{context.get('end_line')}, moved at HEAD"

    return refreshed


def python_span(text, line):
    """(start, end) of the def/class that starts on `line` of a Python file, decorators included; None if none does."""

    try:

        tree = ast.parse(text)

    except (SyntaxError, ValueError):

        return None

    for node in ast.walk(tree):

        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and node.lineno == line:

            start = min([node.lineno] + [d.lineno for d in node.decorator_list])

            return start, node.end_lineno

    return None


def overlaps(a, b):
    """Same file and intersecting line ranges."""

    return a["file"] == b["file"] and a["start_line"] <= b["end_line"] and b["start_line"] <= a["end_line"]


# ============================================================
# 3. Retrieval: named definitions, API, git grep, explicit files
# ============================================================

def find_definitions(names, root, runner=None):
    """
    [(path, line, name)] for every def / class / PHP-JS function at HEAD
    named in `names` (git grep -E over DEFINITION_GLOBS; POSIX classes
    because git's ERE has no \\s or \\b).
    """

    names = [n for n in names if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", n)]

    if not names:

        return []

    command = ["grep", "-n", "-I", "-E", "--no-color"]

    for name in names:

        command += [
            "-e", rf"^[[:space:]]*(async[[:space:]]+)?def[[:space:]]+{name}[[:space:]]*\(",
            "-e", rf"^[[:space:]]*((abstract|final)[[:space:]]+)?class[[:space:]]+{name}([^[:alnum:]_]|$)",
            "-e", rf"function[[:space:]]+&?{name}[[:space:]]*\(",
        ]

    result = git([*command, "HEAD", "--", *DEFINITION_GLOBS], root, runner=runner, timeout=60)

    found = []

    for line in (result.stdout or "").splitlines():

        # "HEAD:rag/rag_api.py:229:def effective_repo(repo):"
        rest = line[len("HEAD:"):] if line.startswith("HEAD:") else line

        path, _, rest = rest.partition(":")

        number, _, text = rest.partition(":")

        if not number.isdigit():

            continue

        name = next((n for n in names if re.search(rf"(?<![A-Za-z0-9_]){re.escape(n)}(?![A-Za-z0-9_])", text)), None)

        if name:

            found.append((path, int(number), name))

    return found


def definition_contexts(issue, root, heads, runner=None, limit=MAX_DEFINITIONS):
    """
    Contexts for the definitions of the identifiers an issue names, read
    at HEAD: the whole def/class for Python, DEFINITION_LINES lines from
    the definition otherwise. Definitions in a file the issue hints at
    ("rag_api.effective_repo" -> rag_api.py) come first; tests last.
    """

    names, hints = issue_identifiers(issue)

    hits = find_definitions(names, root, runner=runner)

    def rank(hit):

        path = PurePosixPath(hit[0])

        return (path.stem not in hints, "test" in path.name, names.index(hit[2]), hit[0], hit[1])

    contexts = []

    for path, number, name in sorted(hits, key=rank):

        text = heads.text(path)

        if text is None:

            continue

        lines = text.splitlines()

        span = python_span(text, number) if path.endswith(".py") else None

        start, end = span or (number, min(len(lines), number + DEFINITION_LINES - 1))

        context = {
            "file": path, "start_line": start, "end_line": end, "content": "\n".join(lines[start - 1:end]),
            "origin": "definition", "label": f"definition of {name}", "score": None, "name": name,
        }

        if any(overlaps(context, c) for c in contexts):

            continue

        contexts.append(context)

        if len(contexts) >= limit:

            break

    return contexts


def context_from_api(item):
    """One /api/search result -> context dict {file, start_line, end_line, content, origin, label, score, name}."""

    file = item.get("file") or item.get("source") or ""

    where = "::".join(x for x in (item.get("class"), item.get("method")) if x)

    return {
        "file": file,
        "start_line": item.get("start_line"),
        "end_line": item.get("end_line"),
        "content": item.get("content") or "",
        "origin": "api",
        "label": where or (item.get("type") or ""),
        "score": item.get("score"),
        "name": item.get("method") or item.get("class") or None,
    }


def retrieve_api(issue, api=DEFAULT_API, repo=DEFAULT_REPO, k=DEFAULT_K, timeout=API_TIMEOUT):
    """
    Context chunks from the running app (hybrid search, repo filter).
    Raises RetrievalUnavailable when the app cannot be reached or refuses
    the request, so the caller can fall back to grep.
    """

    params = {"q": issue[:API_MAX_QUERY], "k": max(1, min(int(k), API_MAX_K)), "repo": repo}

    url = f"{api.rstrip('/')}/api/search?{urllib.parse.urlencode(params)}"

    try:

        with urlopen(url, timeout=timeout) as response:

            body = json.loads(response.read().decode("utf-8"))

    except (urllib.error.URLError, OSError, ValueError) as error:

        raise RetrievalUnavailable(f"{url}: {error}") from error

    if not isinstance(body, dict):

        raise RetrievalUnavailable(f"{url}: the reply is not a JSON object")

    return [context_from_api(item) for item in body.get("results") or [] if isinstance(item, dict)]


def grep_hits(keywords, root, runner=None):
    """{path: [line numbers]} from `git grep -n -i` at HEAD for any keyword (-I skips binaries)."""

    if not keywords:

        return {}

    command = ["grep", "-n", "-i", "-I", "--no-color"]

    for keyword in keywords:

        command += ["-e", keyword]

    result = git([*command, "HEAD", "--", *GREP_GLOBS], root, runner=runner, timeout=60)

    hits = {}

    for line in (result.stdout or "").splitlines():

        rest = line[len("HEAD:"):] if line.startswith("HEAD:") else line

        path, _, rest = rest.partition(":")

        number, _, _ = rest.partition(":")

        if path and number.isdigit():

            hits.setdefault(path, []).append(int(number))

    return hits


def window(lines, hits, radius=GREP_WINDOW):
    """(start, end) 1-based inclusive line range around the first few hits of one file."""

    hits = sorted(hits)[:5]

    start = max(1, hits[0] - radius)

    end = min(len(lines), hits[-1] + radius)

    return start, end


def retrieve_grep(issue, root, k=DEFAULT_K, runner=None, heads=None):
    """
    Fallback retrieval without the vector database: the files with the
    most keyword hits at HEAD, each shown as a window around its first
    hits. Deterministic and offline; weaker than the hybrid search but
    good enough for issues that name an identifier.
    """

    heads = heads or HeadFiles(root, runner)

    keywords = issue_keywords(issue)

    hits = grep_hits(keywords, root, runner=runner)

    ranked = sorted(hits.items(), key=lambda kv: (-len(kv[1]), kv[0]))[:k]

    contexts = []

    for path, numbers in ranked:

        lines = heads.lines(path)

        if not lines:

            continue

        start, end = window(lines, numbers)

        contexts.append({
            "file": path,
            "start_line": start,
            "end_line": end,
            "content": "\n".join(lines[start - 1:end]),
            "origin": "grep",
            "label": f"{len(numbers)} hit(s) for {', '.join(keywords[:3])}",
            "score": len(numbers),
            "name": None,
        })

    return contexts


def unsafe_path_reason(path):
    """Why a repository-relative path must not be read or patched, or None when it is fine."""

    text = str(path or "")

    if not text.strip():

        return "empty path"

    if "\\" in text or "\0" in text:

        return "backslash or NUL in the path"

    if text.startswith(("/", "~")) or re.match(r"^[A-Za-z]:", text):

        return "absolute path"

    parts = PurePosixPath(text).parts

    if ".." in parts:

        return "leaves the repository (..)"

    if any(part.lower() == ".git" for part in parts):

        return "inside .git"

    if PurePosixPath(text).name.lower().startswith(".env"):

        return "secrets file"

    return None


def contexts_from_files(files, root, runner=None, heads=None):
    """
    Whole files named with --files (cut at FILE_CHARS), read at HEAD.
    Refuses paths that leave the repository, .git and .env files, and
    files HEAD does not track (the worktree would not have them).
    """

    heads = heads or HeadFiles(root, runner)

    contexts = []

    for name in files:

        relative = str(PurePosixPath(Path(name).as_posix()))

        reason = unsafe_path_reason(relative)

        if reason:

            raise FileNotFoundError(f"{name}: refused ({reason})")

        text = heads.text(relative)

        if text is None:

            raise FileNotFoundError(f"{name} is not a file tracked at HEAD in {root}")

        lines = text.splitlines()

        shown = text[:FILE_CHARS]

        shown_lines = shown.count("\n") + (0 if shown.endswith("\n") else 1) if shown else 0

        contexts.append({
            "file": relative,
            "start_line": 1,
            "end_line": min(len(lines), shown_lines) if lines else 0,
            "content": "\n".join(lines[:shown_lines]) if len(text) > FILE_CHARS else text.rstrip("\n"),
            "origin": "files",
            "label": "whole file" if len(text) <= FILE_CHARS else f"first {shown_lines} lines ({FILE_CHARS} of {len(text)} chars)",
            "score": None,
            "name": None,
        })

    return contexts


def retrieve(issue, repo=DEFAULT_REPO, api=DEFAULT_API, k=DEFAULT_K, files=None, use_api=True, runner=None, progress=print):
    """
    (contexts, how): the files given with --files; otherwise the
    definitions the issue names plus the API's hybrid search (each chunk
    re-read at HEAD; chunks gone from HEAD are dropped), or git grep when
    the app is unreachable or found nothing. `how` says which paths
    answered so the report can show it honestly.
    """

    root = REPO_ROOTS[repo]

    heads = HeadFiles(root, runner)

    if files:

        return contexts_from_files(files, root, runner=runner, heads=heads), "files given on the command line (read at HEAD)"

    contexts = definition_contexts(issue, root, heads, runner=runner)

    how = [f"definitions at HEAD ({', '.join(c['name'] for c in contexts)})"] if contexts else []

    found = []

    if use_api:

        try:

            dropped = 0

            for context in retrieve_api(issue, api=api, repo=repo, k=k):

                lines = heads.lines(context["file"]) if not unsafe_path_reason(context["file"]) else None

                refreshed = refresh_context(context, lines) if lines else None

                if refreshed is None:

                    dropped += 1

                    continue

                found.append(refreshed)

            if found:

                how.append(f"GET {api}/api/search (repo={repo}, k={k}; chunks re-read at HEAD"
                           + (f", {dropped} no longer at HEAD dropped)" if dropped else ")"))

            else:

                progress("The app returned no results that still exist at HEAD; falling back to git grep.")

        except RetrievalUnavailable as error:

            progress(f"The app is unreachable ({str(error)[:120]}); falling back to git grep.")

    if not found:

        found = retrieve_grep(issue, root, k=k, runner=runner, heads=heads)

        if found:

            how.append(f"git grep at HEAD of {root} (keywords: {', '.join(issue_keywords(issue))})")

    for context in found:

        if not any(overlaps(context, c) for c in contexts):

            contexts.append(context)

    return contexts, " + ".join(how) or "nothing found"


# ============================================================
# 4. Prompt
# ============================================================

def format_context(contexts, per_chunk=CONTEXT_CHARS, total=MAX_CONTEXT_CHARS):
    """The RELEVANT CODE block: one labelled section per chunk, cut per chunk and in total."""

    blocks = []

    used = 0

    for c in contexts:

        content = c["content"]

        if len(content) > per_chunk:

            content = content[:per_chunk] + "\n...[cut for size]..."

        header = f"----- {c['file']} (lines {c['start_line']}-{c['end_line']}){' ' + c['label'] if c.get('label') else ''} -----"

        block = f"{header}\n{content}\n"

        if used + len(block) > total and blocks:

            blocks.append(f"----- {len(contexts) - len(blocks)} more chunk(s) omitted for size -----\n")

            break

        blocks.append(block)

        used += len(block)

    return "\n".join(blocks)


def build_prompt(issue, contexts, repo=DEFAULT_REPO):

    return PROMPT.format(repo=repo, issue=issue.strip(), context=format_context(contexts), max_files=MAX_PATCH_FILES, no_patch=NO_PATCH)


def shown_files(prompt, contexts):
    """
    Files whose chunks made it into the prompt. A diff may only touch
    these: a chunk omitted for size was retrieved but never seen by the
    model, so a patch for its file would be guesswork.
    """

    return {c["file"] for c in contexts if f"----- {c['file']} (lines {c['start_line']}-{c['end_line']})" in prompt}


# ============================================================
# 5. Diff extraction, normalisation and validation
# ============================================================

_HEADER = re.compile(r"^(?:diff --git |--- )", re.MULTILINE)


def extract_diff(reply):
    """
    (diff, reason): the unified diff in the model reply (after dropping a
    <think> block, fence lines and any prose before the first header), or
    (None, reason) for a NO-PATCH answer or a reply without a diff. Only
    fences at column 0 are dropped: an indented "```" is a context line
    of a Markdown file.
    """

    text = strip_reasoning(reply or "")

    text = "\n".join(line for line in text.splitlines() if not line.startswith("```"))

    stripped = text.strip()

    if stripped.upper().startswith(NO_PATCH):

        return None, stripped.splitlines()[0][:300]

    match = _HEADER.search(text)

    if not match:

        return None, "the reply holds no unified diff (no 'diff --git' or '--- a/' header)"

    diff = text[match.start():].rstrip("\n") + "\n"

    return diff, None


def header_path(line):
    """Path of a '--- ' / '+++ ' line without a tab-separated or trailing ISO timestamp."""

    path = line[4:].split("\t")[0].strip()

    return re.sub(r"\s+\d{4}-\d\d-\d\d[ T][\d:.]+(?:\s*[+-]\d{4})?$", "", path)


def strip_prefix(path):
    """"a/x" / "b/x" -> "x"; /dev/null unchanged."""

    return path[2:] if path.startswith(("a/", "b/")) else path


def is_file_header(lines, index):
    """
    A file header: a '--- ' line, then '+++ ', then an '@@' hunk header.
    Inside a hunk, '--- x' and '+++ y' are the removed line '-- x' and the
    added line '++ y', and they are not followed by '@@'.
    """

    return (
        lines[index].startswith("--- ") and index + 2 < len(lines)
        and lines[index + 1].startswith("+++ ") and lines[index + 2].startswith("@@")
    )


def normalize_diff(diff):
    """
    The diff in the form `git apply -p1 --recount` reads reliably: every
    file header gets a "diff --git a/P b/P" line in front (without those
    separators --recount reads the next file's ---/+++ lines as part of
    the previous hunk), the model's own "diff --git" and "index" lines are
    dropped (it cannot know real blob ids), timestamps are cut from the
    header paths, and a/ b/ prefixes are put back where the model left
    them out ("--- rag/x.py" would otherwise lose its first directory to
    -p1). Mode, rename and binary lines are kept so validate_diff refuses
    them.
    """

    lines = diff.splitlines()

    out = []

    skip = 0

    for index, line in enumerate(lines):

        if skip:

            skip -= 1

            continue

        if line.startswith("diff --git ") or re.match(r"^index [0-9a-fA-F]+\.\.[0-9a-fA-F]+", line):

            continue

        if is_file_header(lines, index):

            old = strip_prefix(header_path(line))

            new = strip_prefix(header_path(lines[index + 1]))

            name = new if new != DEV_NULL else old

            out.append(f"diff --git a/{old if old != DEV_NULL else name} b/{name}")

            out.append("--- " + (old if old == DEV_NULL else f"a/{old}"))

            out.append("+++ " + (new if new == DEV_NULL else f"b/{new}"))

            skip = 1

            continue

        out.append(line)

    return "\n".join(out) + "\n"


def file_pairs(diff):
    """[(old, new)] paths of every file header pair, a/ b/ prefixes removed."""

    lines = diff.splitlines()

    return [
        (strip_prefix(header_path(lines[i])), strip_prefix(header_path(lines[i + 1])))
        for i in range(len(lines)) if is_file_header(lines, i)
    ]


def diff_files(diff):
    """Every repository path a unified diff names ("+++ b/x" -> "x"; /dev/null skipped), in order."""

    files = []

    for old, new in file_pairs(diff):

        for path in (new, old):

            if path != DEV_NULL and path not in files:

                files.append(path)

    return files


def validate_diff(diff, allowed_files=None, max_files=MAX_PATCH_FILES):
    """
    Problems that make a diff unsafe to apply: no file header or hunk,
    more than `max_files` files, a rename / creation / deletion / mode
    change / binary patch, an absolute, ".." or .git path, or (when
    `allowed_files` is given) a file that was never shown to the model.
    Both the --- and the +++ path are checked: git takes the name from
    "---" when "+++" is /dev/null. An empty list means "apply it".
    """

    problems = []

    pairs = file_pairs(diff)

    if not pairs:

        problems.append("no '--- a/<path>' + '+++ b/<path>' file header")

    if not re.search(r"^@@ ", diff, re.MULTILINE):

        problems.append("no '@@' hunk header")

    for line in diff.splitlines():

        if REFUSED_HEADER.match(line):

            problems.append(f"refused header {line.strip()[:60]!r} (renames, copies, mode changes and binary patches are not applied)")

    for old, new in pairs:

        if DEV_NULL in (old, new):

            problems.append(f"{'creates' if old == DEV_NULL else 'deletes'} {new if old == DEV_NULL else old} (only edits of retrieved files are applied)")

        elif old != new:

            problems.append(f"renames {old} to {new}")

    files = diff_files(diff)

    if len(files) > max_files:

        problems.append(f"{len(files)} files changed (limit {max_files})")

    for path in files:

        reason = unsafe_path_reason(path)

        if reason:

            problems.append(f"unsafe path {path!r} ({reason})")

        elif allowed_files is not None and path not in allowed_files:

            problems.append(f"{path} was not among the retrieved files")

    return list(dict.fromkeys(problems))


# ============================================================
# 6. Worktree, apply, tests
# ============================================================

def scratch_dir(worktrees_dir=None):
    """The directory scratch worktrees live in (module default read at call time, so tests can redirect it)."""

    return Path(worktrees_dir or WORKTREES_DIR)


def is_scratch_worktree(path, worktrees_dir=None):
    """
    True only for a linked git worktree (its .git is a file) inside the
    scratch directory. Every command that changes files checks this
    first, so no bug can ever point it at the main working tree.
    """

    path = Path(path).resolve()

    base = scratch_dir(worktrees_dir).resolve()

    return path != base and path.is_relative_to(base) and (path / ".git").is_file()


def require_scratch(path, worktrees_dir=None):

    if not is_scratch_worktree(path, worktrees_dir):

        raise WorktreeError(f"refusing to change files in {path}: not a scratch worktree under {scratch_dir(worktrees_dir)}")


def unique_slug(repo_root, slug, worktrees_dir=None, runner=None):
    """`slug`, or `slug-2`, `slug-3`, ... when the branch or directory already exists."""

    existing = set()

    result = git(["branch", "--list", f"{BRANCH_PREFIX}{slug}*", "--format=%(refname:short)"], repo_root, runner=runner)

    for line in (result.stdout or "").splitlines():

        existing.add(line.strip()[len(BRANCH_PREFIX):])

    candidate, n = slug, 1

    while candidate in existing or (scratch_dir(worktrees_dir) / candidate).exists():

        n += 1

        candidate = f"{slug}-{n}"

    return candidate


def create_worktree(repo_root, slug, worktrees_dir=None, runner=None):
    """
    New worktree at <worktrees_dir>/<slug> on branch ai-fix/<slug> from
    HEAD of `repo_root`. Returns (path, branch). The main working tree
    is not touched (uncommitted changes there are NOT in the worktree).
    `repo_root` must be the top of its own repository: a plain folder
    inside another checkout would silently branch the enclosing one.
    """

    top = git(["rev-parse", "--show-toplevel"], repo_root, runner=runner)

    if top.returncode != 0 or Path(top.stdout.strip()).resolve() != Path(repo_root).resolve():

        raise WorktreeError(f"{repo_root} is not the top directory of a git repository")

    slug = unique_slug(repo_root, slug, worktrees_dir=worktrees_dir, runner=runner)

    path = scratch_dir(worktrees_dir) / slug

    path.parent.mkdir(parents=True, exist_ok=True)

    branch = f"{BRANCH_PREFIX}{slug}"

    git(["worktree", "add", "-q", "-b", branch, str(path), "HEAD"], repo_root, runner=runner, check=True)

    return path, branch


def confinement_problems(worktree, paths):
    """
    Paths that would write outside the worktree once resolved: through a
    symlinked directory or file, or (defence in depth after
    validate_diff) by escaping with "..".
    """

    root = Path(worktree).resolve()

    problems = []

    for path in paths:

        current = Path(worktree)

        for part in PurePosixPath(path).parts:

            current = current / part

            if current.is_symlink():

                problems.append(f"{path} goes through the symlink {current.relative_to(worktree)}")

                break

        else:

            if not (Path(worktree) / path).resolve().is_relative_to(root):

                problems.append(f"{path} resolves outside the worktree")

    return problems


def reset_worktree(worktree, runner=None, worktrees_dir=None):
    """Back to a clean HEAD after a failed apply (only ever inside a scratch worktree)."""

    require_scratch(worktree, worktrees_dir)

    git(["reset", "-q", "--hard", "HEAD"], worktree, runner=runner)

    git(["clean", "-fdq"], worktree, runner=runner)


# (label, git apply options): strict first, then tolerant of the
# whitespace damage models do to context lines. --recount ignores the
# line counts in "@@" headers, which models often get wrong. No --3way:
# a model cannot know the blob ids a three-way merge needs.
GIT_APPLY_METHODS = [
    ("git apply --recount", ["--recount"]),
    ("git apply --recount --ignore-whitespace", ["--recount", "--ignore-whitespace"]),
]

PATCH_COMMAND = ["patch", "-p1", "--forward", "--fuzz=2", "--ignore-whitespace", "--batch", "--no-backup-if-mismatch", "--reject-file=-"]


def output_tail(result, empty="ok"):

    return ((result.stderr or "") + (result.stdout or "")).strip()[:300] or empty


def apply_patch(worktree, diff, runner=None, worktrees_dir=None):
    """
    Apply `diff` inside the scratch worktree, read from stdin (no patch
    file is written anywhere): each method of GIT_APPLY_METHODS, then GNU
    patch --fuzz=2, each with a dry run (--check / --dry-run) before the
    real run, so the worktree never holds a half-applied patch. Returns
    {"applied", "method", "output"}.
    """

    runner = runner or run

    require_scratch(worktree, worktrees_dir)

    refused = confinement_problems(worktree, diff_files(diff))

    if refused:

        return {"applied": False, "method": None, "output": "refused: " + "; ".join(refused)}

    attempts = []

    for label, options in GIT_APPLY_METHODS:

        check = git(["apply", "--check", *options], worktree, runner=runner, input=diff)

        attempts.append(f"{label} --check: {output_tail(check)}")

        if check.returncode != 0:

            continue

        result = git(["apply", *options], worktree, runner=runner, input=diff)

        if result.returncode == 0:

            return {"applied": True, "method": label, "output": "\n".join(attempts)}

        attempts.append(f"{label}: {output_tail(result, 'failed')}")

        reset_worktree(worktree, runner=runner, worktrees_dir=worktrees_dir)

    try:

        dry = runner([*PATCH_COMMAND, "--dry-run"], cwd=str(worktree), input=diff, capture_output=True, text=True, timeout=60)

        attempts.append(f"patch --fuzz=2 --dry-run: {output_tail(dry)}")

        if dry.returncode == 0:

            result = runner(PATCH_COMMAND, cwd=str(worktree), input=diff, capture_output=True, text=True, timeout=60)

            if result.returncode == 0:

                return {"applied": True, "method": "patch -p1 --fuzz=2", "output": "\n".join(attempts)}

            attempts.append(f"patch --fuzz=2: {output_tail(result, 'failed')}")

            reset_worktree(worktree, runner=runner, worktrees_dir=worktrees_dir)

    except (OSError, subprocess.TimeoutExpired) as error:

        attempts.append(f"patch --fuzz=2: could not run ({error})")

    return {"applied": False, "method": None, "output": "\n".join(attempts)}


def changed_files(worktree, runner=None):
    """Paths with changes in the worktree (git status --porcelain)."""

    result = git(["status", "--porcelain"], worktree, runner=runner)

    return [line[3:].strip() for line in (result.stdout or "").splitlines() if line.strip()]


def test_environment(environ=None):
    """
    The environment for the test run of the patched code: everything but
    secrets (API keys, tokens, passwords), because that code was written
    by a model. The Groq / Ollama settings are set empty rather than
    removed, so config.load_env_file can never fill them back in.
    """

    environ = os.environ if environ is None else environ

    env = {name: value for name, value in environ.items() if not SECRET_NAME.search(name)}

    env.update({"GROQ_API_KEYS": "", "GROQ_API_KEY": "", "OLLAMA_MODEL": "", "HF_TOKEN": ""})

    return env


def sandbox_test_environment():
    """test_environment() plus what the sandbox plugin needs: its folder on PYTHONPATH, processes allowed."""

    env = test_environment()

    tools_dir = str(Path(__file__).resolve().parent)

    env["PYTHONPATH"] = os.pathsep.join(p for p in (tools_dir, env.get("PYTHONPATH", "")) if p)

    env["SANDBOX_ALLOW_SUBPROCESS"] = "1"

    return env


def run_tests(worktree, python=None, runner=None, timeout=TEST_TIMEOUT, worktrees_dir=None):
    """
    The unit suite in <worktree>/rag with the host venv's interpreter and
    no secrets in the environment. {"ok", "returncode", "summary"
    (pytest's last line), "output" (tail)}. A timeout is reported, not
    raised.
    """

    runner = runner or run

    require_scratch(worktree, worktrees_dir)

    # The patched code is model-written: run it inside the audit-hook sandbox
    # (no network, no .env, writes only in the temp dir; review of 2026-10-23)
    # (loaded from this project's tools/ via PYTHONPATH, so it also works for a repository without one)
    command = [python or sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "sandbox_plugin"]

    cwd = Path(worktree) / "rag"

    try:

        result = runner(command, cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                        env=sandbox_test_environment())

    except subprocess.TimeoutExpired:

        return {"ok": False, "returncode": None, "summary": f"pytest timed out after {timeout} s", "output": ""}

    except OSError as error:

        return {"ok": False, "returncode": None, "summary": f"pytest could not start: {error}", "output": ""}

    output = (result.stdout or "") + (result.stderr or "")

    tail = [line for line in output.strip().splitlines() if line.strip()]

    return {
        "ok": result.returncode == 0,
        "returncode": result.returncode,
        "summary": tail[-1] if tail else f"exit code {result.returncode}",
        "output": "\n".join(tail[-40:]),
    }


# ============================================================
# 7. Report
# ============================================================

def table_cell(text):
    """Text safe inside a Markdown table cell."""

    return str(text or "").replace("|", "\\|").replace("\n", " ")


def fenced(text, language=""):
    """
    Lines of a Markdown code block the text cannot close early: the fence
    is longer than any run of backticks inside (a retrieved README chunk
    or a diff of a Markdown file may contain ``` itself).
    """

    longest = max((len(run) for run in re.findall(r"`+", text or "")), default=0)

    fence = "`" * max(3, longest + 1)

    return [f"{fence}{language}", text or "", fence]


def render_report(record):
    """Markdown report of one run (dry runs say so and stop after the prompt)."""

    model = record.get("llm_model") or record.get("model") or "default"

    if record.get("dry_run"):

        called = "not called: dry run"

    elif record.get("llm_model"):

        called = "answered"

    else:

        called = "request failed" if record.get("llm_error") else "not called"

    head = f" at `{record['head']}`" if record.get("head") else ""

    lines = [
        f"# AI fix — {record['slug']} — {record['when']}",
        "",
        f"Repository `{record['repo']}` (`{record['repo_root']}`){head}, model `{model}` ({called}), "
        f"retrieval: {record['retrieval']}.{' DRY RUN: no LLM call, no worktree.' if record.get('dry_run') else ''}",
        "",
        "## Issue",
        "",
        *[f"> {line}" for line in record["issue"].strip().splitlines()],
        "",
        "## Retrieved context",
        "",
        "| # | file | lines | origin | note |",
        "|---|---|---|---|---|",
    ]

    for i, c in enumerate(record["contexts"], 1):

        note = "; ".join(x for x in (c.get("label"), c.get("note")) if x)

        lines.append(f"| {i} | `{c['file']}` | {c['start_line']}-{c['end_line']} | {c['origin']} | {table_cell(note)} |")

    if not record["contexts"]:

        lines.append("| - | (nothing retrieved) | | | |")

    lines.append("")

    if record.get("uncommitted"):

        lines += [
            "Uncommitted changes in " + ", ".join(f"`{f}`" for f in record["uncommitted"])
            + " are not in the context or the worktree (both use HEAD).",
            "",
        ]

    lines += [f"Prompt: {len(record.get('prompt') or '')} chars (~{len(record.get('prompt') or '') // 4} tokens), max_tokens {MAX_TOKENS}.", ""]

    if record.get("dry_run"):

        lines += ["## Prompt that would be sent", "", *fenced(record.get("prompt"), "text"), ""]

        return "\n".join(lines) + "\n"

    lines += ["## LLM reply", ""]

    if record.get("llm_error"):

        lines += [f"Request failed: {record['llm_error']}", ""]

    elif record.get("diff"):

        lines += [f"Unified diff ({record['generation_ms']} ms, files: {', '.join('`' + f + '`' for f in diff_files(record['diff']))}):", "",
                  *fenced(record["diff"].rstrip("\n"), "diff"), ""]

    else:

        lines += [f"No usable diff: {record.get('diff_reason')}", ""]

        if record.get("raw_reply"):

            lines += [*fenced(record["raw_reply"][:3000], "text"), ""]

    if record.get("diff_problems"):

        lines += ["Validation problems (diff refused): " + "; ".join(record["diff_problems"]), ""]

    lines += ["## Apply", ""]

    if record.get("worktree_error"):

        lines += [f"Worktree could not be created: {record['worktree_error']}", ""]

    if record.get("worktree"):

        lines.append(f"Worktree `{record['worktree']}` on branch `{record['branch']}` (from `{record.get('head')}`).")

        lines.append("")

    apply = record.get("apply")

    if apply:

        lines += [f"Result: **{'applied with ' + apply['method'] if apply['applied'] else 'FAILED'}**", "", *fenced(apply["output"], "text"), ""]

        if record.get("changed_files"):

            lines += ["Changed files: " + ", ".join(f"`{f}`" for f in record["changed_files"]), ""]

    else:

        lines += ["Not attempted.", ""]

    lines += ["## Tests", ""]

    tests = record.get("tests")

    if tests:

        lines += [f"Result: **{'passed' if tests['ok'] else 'FAILED'}** - {tests['summary']}", "", *fenced(tests["output"], "text"), ""]

    else:

        lines += [f"Not run ({record.get('tests_skipped_reason') or 'no patch applied'}).", ""]

    lines += ["## Next steps", ""]

    if record.get("worktree") and apply and apply["applied"]:

        lines += [
            f"1. Review the change: `git -C {record['worktree']} diff HEAD`",
            f"2. Keep it: commit on the branch (`git -C {record['worktree']} commit -am \"...\"`) and `git cherry-pick`/merge `{record['branch']}`, "
            "or apply the diff above to your working tree with `git apply`.",
            f"3. Drop it: `git worktree remove --force {record['worktree']} && git branch -D {record['branch']}`",
            "",
            "Nothing was committed and the main working tree was not modified.",
        ]

    elif record.get("worktree"):

        lines += [
            f"The patch did not apply; the clean worktree is still at `{record['worktree']}` for a manual attempt "
            f"(`git worktree remove --force {record['worktree']} && git branch -D {record['branch']}` to drop it).",
        ]

    else:

        lines += ["Refine the issue text (name the function or file) or pass --files to point the tool at the right code."]

    return "\n".join(lines) + "\n"


def write_report(record, output=None):
    """Write the Markdown (and a JSON twin) under reports/; returns the Markdown path."""

    suffix = "-dry-run" if record.get("dry_run") else ""

    path = Path(output) if output else Path(REPORTS_DIR) / f"ai-fix-{record['date']}-{record['slug']}{suffix}.md"

    path.parent.mkdir(parents=True, exist_ok=True)

    path.write_text(render_report(record), encoding="utf-8")

    path.with_suffix(".json").write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")

    return path


# ============================================================
# 8. Main
# ============================================================

def read_issue(args):

    if args.issue_file:

        return Path(args.issue_file).read_text(encoding="utf-8").strip()

    return (args.issue or "").strip()


def main(argv=None):

    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)

    source = parser.add_mutually_exclusive_group(required=True)

    source.add_argument("--issue", help="issue text")

    source.add_argument("--issue-file", help="file with the issue text")

    parser.add_argument("--repo", choices=sorted(REPO_ROOTS), default=DEFAULT_REPO, help="repository to patch (default self)")

    parser.add_argument("--files", help="comma list of files to show instead of retrieving (relative to the repository root)")

    parser.add_argument("--k", type=int, default=DEFAULT_K, help=f"chunks to retrieve (default {DEFAULT_K}, at most {API_MAX_K})")

    parser.add_argument("--api", default=DEFAULT_API, help="base URL of the running app (env HUB_API)")

    parser.add_argument("--no-api", action="store_true", help="skip the app, retrieve with git grep")

    parser.add_argument("--model", help="model id from config.LLM_MODELS (default GROQ_MODEL)")

    parser.add_argument("--dry-run", action="store_true", help="retrieve and build the prompt only; print it, no LLM call, no worktree")

    tests = parser.add_mutually_exclusive_group()

    tests.add_argument("--run-tests", dest="run_tests", action="store_true", default=None, help="run the unit suite in the worktree (default for repo self)")

    tests.add_argument("--no-run-tests", dest="run_tests", action="store_false", help="do not run tests")

    parser.add_argument("--output", help="markdown report path (default reports/ai-fix-<date>-<slug>.md)")

    args = parser.parse_args(argv)

    if not 1 <= args.k <= API_MAX_K:

        parser.error(f"--k must be between 1 and {API_MAX_K}")

    try:

        issue = read_issue(args)

    except (OSError, UnicodeDecodeError) as error:

        print(f"Cannot read the issue file: {error}")

        return 1

    if not issue:

        print("The issue text is empty.")

        return 1

    now = datetime.datetime.now()

    repo_root = REPO_ROOTS[args.repo]

    record = {
        "when": now.strftime("%Y-%m-%d %H:%M"),
        "date": now.strftime("%Y-%m-%d"),
        "slug": slugify(issue),
        "issue": issue,
        "repo": args.repo,
        "repo_root": str(repo_root),
        "head": head_commit(repo_root),
        "model": args.model or config.GROQ_MODEL,
        "dry_run": args.dry_run,
    }

    files = [f.strip() for f in (args.files or "").split(",") if f.strip()]

    try:

        contexts, how = retrieve(issue, repo=args.repo, api=args.api, k=args.k, files=files, use_api=not args.no_api)

    except FileNotFoundError as error:

        print(error)

        return 1

    except GitError as error:

        print(f"Retrieval failed: {error}")

        return 1

    record["contexts"] = contexts

    record["retrieval"] = how

    record["uncommitted"] = sorted(dirty_files(repo_root) & {c["file"] for c in contexts})

    if not contexts:

        print(f"Nothing retrieved for this issue ({how}); name a function or file, or pass --files.")

        record["prompt"] = ""

        print(f"Report written to {write_report(record, args.output)}")

        return 1

    prompt = build_prompt(issue, contexts, repo=args.repo)

    record["prompt"] = prompt

    print(f"Retrieved {len(contexts)} chunk(s) via {how}:")

    for c in contexts:

        print(f"  {c['file']}:{c['start_line']}-{c['end_line']} ({c['origin']}{': ' + c['note'] if c.get('note') else ''})")

    if record["uncommitted"]:

        print(f"Note: uncommitted changes in {', '.join(record['uncommitted'])} are not used (context and worktree come from HEAD).")

    if args.dry_run:

        print(f"\nDRY RUN - prompt ({len(prompt)} chars, ~{len(prompt) // 4} tokens) that would go to {record['model']} with max_tokens={MAX_TOKENS}:\n")

        print(prompt)

        print(f"Report written to {write_report(record, args.output)}")

        return 0

    try:

        llm = get_llm(max_tokens=MAX_TOKENS, model=args.model)

    except UnknownModelError as error:

        print(error)

        return 1

    if llm is None:

        print("No LLM configured (GROQ_API_KEY/GROQ_API_KEYS or OLLAMA_MODEL): skipping the fix.")

        return 0

    local = llm_module.is_local_model(args.model)

    if not getattr(llm, "api_keys", None) and not local:

        print("No Groq key configured (GROQ_API_KEYS/GROQ_API_KEY): skipping the fix. "
              "The local model answers only when asked for by name (--model ollama:<name>, ~1 token/s on this CPU).")

        return 0

    started = datetime.datetime.now()

    try:

        reply = invoke_with_retry(llm, prompt, attempts=2, max_wait=20, fallback=local)

    except LLMRequestError as error:

        record["llm_error"] = str(error)

        print(f"LLM request failed: {error}")

        print(f"Report written to {write_report(record, args.output)}")

        return 1

    record["generation_ms"] = round((datetime.datetime.now() - started).total_seconds() * 1000)

    record["llm_model"] = llm_module.last_model()

    record["raw_reply"] = reply

    diff, reason = extract_diff(reply)

    if diff is not None:

        diff = normalize_diff(diff)

    record["diff"], record["diff_reason"] = diff, reason

    if diff is None:

        print(f"No usable diff: {reason}")

        print(f"Report written to {write_report(record, args.output)}")

        return 1

    problems = validate_diff(diff, allowed_files=shown_files(prompt, contexts))

    record["diff_problems"] = problems

    if problems:

        print("Diff rejected: " + "; ".join(problems))

        print(f"Report written to {write_report(record, args.output)}")

        return 1

    try:

        worktree, branch = create_worktree(repo_root, record["slug"])

    except GitError as error:

        record["worktree_error"] = str(error)

        print(f"git worktree add failed: {error}")

        print(f"Report written to {write_report(record, args.output)}")

        return 2

    record["slug"] = worktree.name

    record["worktree"], record["branch"] = str(worktree), branch

    record["head"] = head_commit(worktree) or record["head"]

    print(f"Worktree {worktree} on {branch} (from {record['head']})")

    try:

        record["apply"] = apply_patch(worktree, diff)

        record["changed_files"] = changed_files(worktree) if record["apply"]["applied"] else []

    except GitError as error:

        record["apply"] = {"applied": False, "method": None, "output": f"git failed: {error}"}

        record["changed_files"] = []

    print(f"Apply: {'ok via ' + record['apply']['method'] if record['apply']['applied'] else 'FAILED'}")

    if not record["apply"]["applied"]:

        print(f"Report written to {write_report(record, args.output)}")

        return 2

    run_suite = args.run_tests if args.run_tests is not None else args.repo == "self"

    if run_suite and args.repo != "self":

        run_suite = False

        record["tests_skipped_reason"] = "tests run only for repo self (Ushahidi needs PHP/composer)"

    elif not run_suite:

        record["tests_skipped_reason"] = "--no-run-tests"

    if run_suite:

        print("Running the unit suite in the worktree (secrets removed from its environment)...")

        record["tests"] = run_tests(worktree)

        print(f"Tests: {'passed' if record['tests']['ok'] else 'FAILED'} - {record['tests']['summary']}")

    path = write_report(record, args.output)

    print(f"Report written to {path}")

    if summary := os.environ.get("GITHUB_STEP_SUMMARY"):

        with open(summary, "a", encoding="utf-8") as file:

            file.write(render_report(record))

    return 3 if record.get("tests") and not record["tests"]["ok"] else 0


if __name__ == "__main__":

    sys.exit(main())
