"""
Unit tests for tools/ai_fix.py. Retrieval, prompt, diff validation and
the report are tested with fakes; the git parts run real git against a
throwaway repository in tmp_path (git init, two files, one commit), so
worktree creation, `git apply` and the safety guards are exercised for
real - never against this project's own repository. No network, no LLM:
the Groq client is llm.LLMClient with llm.make_groq_client replaced by a
fake whose .invoke(prompt) returns an object with .content.
"""

import json
import os
import shutil
import subprocess
import sys
import urllib.error
from pathlib import Path

import pytest

import llm
from tools import ai_fix


pytestmark = pytest.mark.skipif(shutil.which("git") is None, reason="needs the git command")

CALC = '''def add(a, b):

    return a + b


def scale(x, factor=2):
    """Multiply x."""

    return x * factor
'''

NOTES = "# Notes\n\nScaling uses a factor.\n"

ISSUE = "calc.scale should reject a zero factor"

# The fix the fake model writes: no a/ b/ prefixes and wrong hunk counts,
# both of which normalize_diff / --recount must cope with
GOOD_DIFF = '''--- pkg/calc.py
+++ pkg/calc.py
@@ -6,9 +6,2 @@
 def scale(x, factor=2):
     """Multiply x."""

+    if factor == 0:
+        raise ValueError("factor must not be zero")
+
     return x * factor
'''

FIXED_CALC = CALC.replace(
    '    """Multiply x."""\n\n',
    '    """Multiply x."""\n\n    if factor == 0:\n        raise ValueError("factor must not be zero")\n\n',
)

# Context that exists nowhere in the file
BAD_DIFF = '''--- a/pkg/calc.py
+++ b/pkg/calc.py
@@ -6,3 +6,3 @@
 def multiply(a, b):
-    return a * b
+    return b * a
'''

TRAVERSAL_DIFF = '''--- a/../outside.py
+++ b/../outside.py
@@ -0,0 +1 @@
+print("escaped")
'''


def git(cwd, *args):
    return subprocess.run(
        ["git", "-c", "user.name=Test", "-c", "user.email=test@example.com", "-c", "commit.gpgsign=false", *args],
        cwd=cwd, capture_output=True, text=True, check=True,
    ).stdout


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    """No keys, no network, git without the user's global config, reports and worktrees inside tmp_path."""
    for name in ("GROQ_API_KEYS", "GROQ_API_KEY", "OLLAMA_MODEL"):
        monkeypatch.setenv(name, "")
    monkeypatch.delenv("GITHUB_STEP_SUMMARY", raising=False)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")
    monkeypatch.setattr(llm, "_DEAD_KEYS", set())
    monkeypatch.setattr(llm.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(ai_fix, "REPORTS_DIR", tmp_path / "reports")
    monkeypatch.setattr(ai_fix, "WORKTREES_DIR", tmp_path / "scratch")

    def no_network(*args, **kwargs):
        raise urllib.error.URLError("no network in unit tests")

    monkeypatch.setattr(ai_fix, "urlopen", no_network)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A committed throwaway repository: pkg/calc.py, docs/notes.md, a trivial test suite under rag/tests."""
    root = tmp_path / "repo"
    (root / "pkg").mkdir(parents=True)
    (root / "docs").mkdir()
    (root / "rag" / "tests").mkdir(parents=True)
    (root / "pkg" / "calc.py").write_text(CALC)
    (root / "docs" / "notes.md").write_text(NOTES)
    (root / "rag" / "tests" / "test_ok.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n")
    git(root, "init", "-q", "-b", "main")
    git(root, "add", ".")
    git(root, "commit", "-qm", "init")
    monkeypatch.setattr(ai_fix, "REPO_ROOTS", {"self": root, "ushahidi": tmp_path / "missing"})
    return root


def scratch(tmp_path):
    return tmp_path / "scratch"


def state(root):
    """Everything a run must not change in the main repository: status, commits, file contents."""
    return (
        git(root, "status", "--porcelain"),
        git(root, "rev-list", "--all", "--count"),
        (root / "pkg" / "calc.py").read_text(),
    )


class Reply:
    def __init__(self, content):
        self.content = content


class FakeChat:
    """Stands in for langchain's ChatGroq: records prompts, answers with the scripted reply or raises it."""

    def __init__(self, reply, prompts):
        self.reply, self.prompts = reply, prompts

    def invoke(self, prompt):
        self.prompts.append(prompt)
        if isinstance(self.reply, Exception):
            raise self.reply
        return Reply(self.reply)


@pytest.fixture
def model(monkeypatch):
    """One fake Groq key; set holder["reply"] to the model's answer. holder["prompts"] records what was sent."""
    monkeypatch.setenv("GROQ_API_KEYS", "gsk_fake")
    holder = {"reply": "NO-PATCH: nothing set", "prompts": []}
    monkeypatch.setattr(llm, "make_groq_client", lambda key, max_tokens=None, model=None: FakeChat(holder["reply"], holder["prompts"]))
    return holder


# ---- issue text ------------------------------------------------------------------

def test_slugify_keywords_and_identifiers():
    assert ai_fix.slugify("Fix run_pytest TimeoutExpired!") == "fix-run-pytest-timeoutexpired"
    assert ai_fix.slugify("word " * 30) == "-".join(["word"] * 8) and ai_fix.slugify("!!!") == "issue"

    keywords = ai_fix.issue_keywords("rag_api.effective_repo should also accept the repo name in upper case")
    assert keywords[0] == "rag_api.effective_repo" and "accept" in keywords and "should" not in keywords and "also" not in keywords

    assert ai_fix.issue_identifiers("rag_api.effective_repo should also accept the repo name in upper case") == (["effective_repo"], ["rag_api"])
    names, hints = ai_fix.issue_identifiers("ai_review.py and generate_tests.run_pytest do not catch TimeoutExpired")
    assert names == ["run_pytest", "TimeoutExpired"] and hints == ["ai_review", "generate_tests"]
    assert ai_fix.issue_identifiers("the search page is slow") == ([], [])


# ---- diff handling -----------------------------------------------------------------

def test_extract_diff_from_typical_replies():
    fenced = "<think>plan</think>Here is the fix:\n```diff\n" + GOOD_DIFF + "```\n"
    diff, reason = ai_fix.extract_diff(fenced)
    assert reason is None and diff.startswith("--- pkg/calc.py") and "```" not in diff and "plan" not in diff

    assert ai_fix.extract_diff("NO-PATCH: the config loader is not shown") == (None, "NO-PATCH: the config loader is not shown")
    assert ai_fix.extract_diff("I would change scale().")[0] is None

    # an indented fence is a context line of a Markdown file, not the model's fence
    markdown = "--- a/docs/notes.md\n+++ b/docs/notes.md\n@@ -1,3 +1,3 @@\n ```\n-old\n+new\n"
    assert ai_fix.extract_diff(markdown)[0] == markdown


def test_normalize_diff_writes_canonical_headers():
    raw = (
        "diff --git a/pkg/calc.py b/pkg/calc.py\nindex 83db48f..bf269f4 100644\n"
        "--- pkg/calc.py\t2026-10-21 10:00:00.000000000 +0000\n+++ a/pkg/calc.py 2026-10-21 10:00:01\n"
        "@@ -1,3 +1,3 @@\n x\n--- a removed SQL comment\n+++ an added line\n"
        "--- docs/notes.md\n+++ docs/notes.md\n@@ -1 +1 @@\n-a\n+b\n"
    )
    # one "diff --git" separator per file (git apply --recount needs them), the
    # in-hunk "--- "/"+++ " lines (not followed by "@@") left alone
    assert ai_fix.normalize_diff(raw) == (
        "diff --git a/pkg/calc.py b/pkg/calc.py\n--- a/pkg/calc.py\n+++ b/pkg/calc.py\n"
        "@@ -1,3 +1,3 @@\n x\n--- a removed SQL comment\n+++ an added line\n"
        "diff --git a/docs/notes.md b/docs/notes.md\n--- a/docs/notes.md\n+++ b/docs/notes.md\n@@ -1 +1 @@\n-a\n+b\n"
    )
    assert ai_fix.file_pairs(ai_fix.normalize_diff(raw)) == [("pkg/calc.py", "pkg/calc.py"), ("docs/notes.md", "docs/notes.md")]
    assert ai_fix.diff_files(ai_fix.normalize_diff(GOOD_DIFF)) == ["pkg/calc.py"]


@pytest.mark.parametrize("diff, problem", [
    (TRAVERSAL_DIFF, "unsafe path '../outside.py' (leaves the repository (..))"),
    ("--- /etc/passwd\n+++ /etc/passwd\n@@ -1 +1 @@\n-root\n+evil\n", "unsafe path '/etc/passwd' (absolute path)"),
    ("--- a/.git/hooks/pre-commit\n+++ b/.git/hooks/pre-commit\n@@ -1 +1 @@\n-a\n+b\n", "(inside .git)"),
    ("--- a/pkg/calc.py\n+++ /dev/null\n@@ -1 +0,0 @@\n-x\n", "deletes pkg/calc.py"),
    ("--- /dev/null\n+++ b/pkg/new.py\n@@ -0,0 +1 @@\n+x\n", "creates pkg/new.py"),
    # the old check only looked at "+++", so a different "---" file slipped through
    ("--- a/docs/notes.md\n+++ b/pkg/calc.py\n@@ -1 +1 @@\n-a\n+b\n", "renames docs/notes.md to pkg/calc.py"),
    ("diff --git a/l b/l\nnew file mode 120000\n--- /dev/null\n+++ b/l\n@@ -0,0 +1 @@\n+/etc/passwd\n", "refused header 'new file mode 120000'"),
    ("--- a/x.png\n+++ b/x.png\nGIT binary patch\nliteral 1\n", "refused header 'GIT binary patch'"),
    ("--- a/pkg/calc.py\n+++ b/pkg/calc.py\n", "no '@@' hunk header"),
    ("just text\n", "no '--- a/<path>' + '+++ b/<path>' file header"),
])
def test_validate_diff_refuses_unsafe_patches(diff, problem):
    problems = ai_fix.validate_diff(ai_fix.normalize_diff(diff), allowed_files={"pkg/calc.py", "docs/notes.md", "x.png", "l"})

    assert any(problem in p for p in problems), problems


def test_validate_diff_limits_files_to_the_retrieved_ones():
    diff = ai_fix.normalize_diff(GOOD_DIFF)

    assert ai_fix.validate_diff(diff, allowed_files={"pkg/calc.py"}) == []
    assert ai_fix.validate_diff(diff, allowed_files={"docs/notes.md"}) == ["pkg/calc.py was not among the retrieved files"]

    three = "".join(f"--- a/f{i}.py\n+++ b/f{i}.py\n@@ -1 +1 @@\n-a\n+b\n" for i in range(3))
    assert "3 files changed (limit 2)" in ai_fix.validate_diff(three)


@pytest.mark.parametrize("path, reason", [
    ("pkg/calc.py", None), ("./pkg/calc.py", None), ("README.md", None),
    ("", "empty path"), ("../x.py", "leaves the repository (..)"), ("docs/../../x", "leaves the repository (..)"),
    ("/etc/passwd", "absolute path"), ("~/x", "absolute path"), ("C:/x", "absolute path"),
    ("pkg\\calc.py", "backslash or NUL in the path"), ("a/.GIT/config", "inside .git"),
    (".env", "secrets file"), ("deploy/.env.production", "secrets file"),
])
def test_unsafe_path_reason(path, reason):
    assert ai_fix.unsafe_path_reason(path) == reason


# ---- reading the repository at HEAD ---------------------------------------------------

LINES = CALC.splitlines()


def test_locate_chunk_follows_moved_and_reindented_code():
    scale = LINES[5:9]

    assert ai_fix.locate_chunk(LINES, scale, 6) == 6
    # the extractor drops the first line's indentation; still the same code
    assert ai_fix.locate_chunk(["class K:", ""] + ["    " + line for line in LINES], ["def scale(x, factor=2):"], 8) == 8

    moved = ["# header", "", "import os", "", ""] + LINES
    assert ai_fix.locate_chunk(moved, scale, 6) == 11                          # found by its first line

    changed = moved[:10] + ["def scale(x, factor=3):", '    """Scale x."""'] + moved[12:]
    assert ai_fix.locate_chunk(changed, scale, 6, name="scale") == 11          # body changed: found by name
    assert ai_fix.locate_chunk(changed, scale, 6) is None
    assert ai_fix.locate_chunk(LINES, ["def gone():", "    pass"], 3, name="gone") is None

    # a short, repeated first line is no anchor
    assert ai_fix.locate_chunk(["return x"] * 5 + LINES, ["return x", "zzz"], 1) is None


def test_refresh_context_replaces_content_with_the_file_lines():
    stale = {"file": "pkg/calc.py", "start_line": 2, "end_line": 5, "name": "scale", "origin": "api",
             "content": 'def scale(x, factor=2):\n    """Multiply x."""\n\n    return x * factor'}

    fresh = ai_fix.refresh_context(stale, LINES)

    assert (fresh["start_line"], fresh["end_line"]) == (6, 9)
    assert fresh["content"] == "\n".join(LINES[5:9]) and fresh["note"] == "indexed at lines 2-5, moved at HEAD"
    assert ai_fix.refresh_context(dict(stale, start_line=6, end_line=9), LINES).get("note") is None
    assert ai_fix.refresh_context(dict(stale, content="def nowhere():", name=None), LINES) is None


def test_python_span_includes_decorators():
    text = "import x\n\n\n@decorator\n@other(1)\ndef f():\n    return 1\n\n\nclass K:\n    pass\n"

    assert ai_fix.python_span(text, 6) == (4, 7)
    assert ai_fix.python_span(text, 10) == (10, 11)
    assert ai_fix.python_span(text, 2) is None and ai_fix.python_span("def (:", 1) is None


def test_head_files_ignore_uncommitted_edits(repo):
    (repo / "pkg" / "calc.py").write_text(CALC + "\n# local edit\n")
    (repo / "untracked.py").write_text("x = 1\n")
    heads = ai_fix.HeadFiles(repo)

    assert heads.text("pkg/calc.py") == CALC and heads.lines("pkg/calc.py") == LINES
    assert heads.text("untracked.py") is None and heads.text("pkg/missing.py") is None
    assert ai_fix.dirty_files(repo) == {"pkg/calc.py"}
    assert len(ai_fix.head_commit(repo)) >= 7 and ai_fix.head_commit(repo / "nowhere") == ""


# ---- retrieval -----------------------------------------------------------------------------

class FakeResponse:
    def __init__(self, body):
        self.body = json.dumps(body).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body


def test_definitions_of_named_identifiers_come_first(repo):
    contexts = ai_fix.definition_contexts(ISSUE, repo, ai_fix.HeadFiles(repo))

    assert [(c["file"], c["start_line"], c["end_line"], c["origin"], c["label"]) for c in contexts] == [
        ("pkg/calc.py", 6, 9, "definition", "definition of scale"),
    ]
    assert contexts[0]["content"] == "\n".join(LINES[5:9])
    assert ai_fix.find_definitions(["scale", "not-an-identifier;rm"], repo) == [("pkg/calc.py", 6, "scale")]


def test_retrieve_rereads_api_chunks_at_head(repo, monkeypatch):
    seen = {}
    results = [
        # indexed before two lines were added on top: stale numbers, first line without indentation
        {"file": "pkg/calc.py", "start_line": 1, "end_line": 3, "class": "", "method": "add", "type": "function",
         "score": 0.9, "content": "def add(a, b):\n\n    return a + b"},
        {"file": "pkg/deleted.py", "start_line": 1, "end_line": 2, "method": "old", "content": "def old():\n    pass"},
        {"file": "../escape.py", "start_line": 1, "end_line": 1, "content": "x"},
    ]

    def fake_urlopen(url, timeout=None):
        seen["url"] = url
        return FakeResponse({"results": results})

    monkeypatch.setattr(ai_fix, "urlopen", fake_urlopen)
    (repo / "pkg" / "calc.py").write_text("# moved\n\n" + CALC)
    git(repo, "commit", "-qam", "move")

    contexts, how = ai_fix.retrieve("add should accept floats " + "x" * 600, repo="self", api="http://hub/", k=99)

    assert seen["url"].startswith("http://hub/api/search?q=add+should") and "&k=30&repo=self" in seen["url"]
    assert len(seen["url"].split("q=")[1].split("&")[0]) <= 600                       # q cut to 500 characters
    assert [(c["file"], c["start_line"], c["end_line"], c["origin"]) for c in contexts] == [("pkg/calc.py", 3, 5, "api")]
    assert contexts[0]["content"] == "def add(a, b):\n\n    return a + b" and "moved at HEAD" in contexts[0]["note"]
    assert how == "GET http://hub//api/search (repo=self, k=99; chunks re-read at HEAD, 2 no longer at HEAD dropped)"


def test_retrieve_falls_back_to_grep_when_the_app_is_down(repo):
    messages = []

    contexts, how = ai_fix.retrieve(ISSUE, repo="self", progress=messages.append)

    assert "unreachable" in messages[0]
    assert contexts[0]["origin"] == "definition"
    assert {c["file"] for c in contexts} == {"pkg/calc.py", "docs/notes.md"}
    assert all(not ai_fix.overlaps(a, b) for a in contexts for b in contexts if a is not b)
    assert how.startswith("definitions at HEAD (scale) + git grep at HEAD of")

    nothing, how = ai_fix.retrieve("zzqx qqzv", repo="self", use_api=False)
    assert nothing == [] and how == "nothing found"


def test_files_are_read_at_head_and_paths_are_checked(repo, monkeypatch):
    contexts, how = ai_fix.retrieve("anything", repo="self", files=["./pkg/calc.py"])

    assert how == "files given on the command line (read at HEAD)"
    assert contexts[0]["file"] == "pkg/calc.py" and contexts[0]["content"] == CALC.rstrip("\n")
    assert (contexts[0]["start_line"], contexts[0]["end_line"], contexts[0]["label"]) == (1, 9, "whole file")

    monkeypatch.setattr(ai_fix, "FILE_CHARS", 20)
    cut = ai_fix.contexts_from_files(["pkg/calc.py"], repo)[0]
    assert cut["content"] == "def add(a, b):\n\n    return a + b" and cut["end_line"] == 3 and cut["label"].startswith("first 3 lines")

    for bad, message in (("../outside.py", "refused"), (".env", r"refused \(secrets file\)"), ("new.py", "not a file tracked at HEAD")):
        with pytest.raises(FileNotFoundError, match=message):
            ai_fix.contexts_from_files([bad], repo)


def test_prompt_cuts_each_chunk_and_the_total():
    contexts = [{"file": f"f{i}.py", "start_line": 1, "end_line": 9, "content": "x" * 50, "label": "l"} for i in range(4)]

    # each block: 31-char header + 20 chars + the cut marker, ~74 chars
    text = ai_fix.format_context(contexts, per_chunk=20, total=160)

    assert text.count("...[cut for size]...") == 2 and "----- 2 more chunk(s) omitted for size -----" in text

    prompt = ai_fix.build_prompt("  Fix it.  ", contexts[:1], repo="self")
    assert 'for the repository "self"' in prompt and "ISSUE:\nFix it.\n" in prompt and "----- f0.py (lines 1-9) l -----" in prompt
    assert "Touch at most 2 files" in prompt and "NO-PATCH: <what is missing>" in prompt


# ---- worktree, apply, tests ----------------------------------------------------------------

def test_create_worktree_never_touches_the_main_tree(repo, tmp_path):
    (repo / "pkg" / "calc.py").write_text(CALC + "# uncommitted\n")
    before = state(repo)

    path, branch = ai_fix.create_worktree(repo, "fix-scale")

    assert path == scratch(tmp_path) / "fix-scale" and branch == "ai-fix/fix-scale"
    assert ai_fix.is_scratch_worktree(path) and not ai_fix.is_scratch_worktree(repo)
    assert (path / "pkg" / "calc.py").read_text() == CALC                    # HEAD, without the uncommitted edit
    assert git(repo, "rev-parse", "ai-fix/fix-scale") == git(repo, "rev-parse", "HEAD")   # no commit on the branch

    result = ai_fix.apply_patch(path, ai_fix.normalize_diff(GOOD_DIFF))

    assert result["applied"] and result["method"] == "git apply --recount"
    assert (path / "pkg" / "calc.py").read_text() == FIXED_CALC
    assert ai_fix.changed_files(path) == ["pkg/calc.py"]
    assert state(repo) == before

    # a second run gets its own branch and directory
    assert ai_fix.unique_slug(repo, "fix-scale") == "fix-scale-2"
    assert ai_fix.create_worktree(repo, "fix-scale")[1] == "ai-fix/fix-scale-2"


def test_two_file_diff_with_wrong_counts_applies(repo):
    path, _ = ai_fix.create_worktree(repo, "two")
    # traditional format, no "diff --git" lines, both hunk headers wrong:
    # without the separators normalize_diff adds, --recount would swallow
    # the second file's header into the first hunk
    diff = GOOD_DIFF + "--- docs/notes.md\n+++ docs/notes.md\n@@ -3,7 +3,1 @@\n-Scaling uses a factor.\n+Scaling uses a non-zero factor.\n"

    result = ai_fix.apply_patch(path, ai_fix.normalize_diff(diff))

    assert result["applied"], result["output"]
    assert (path / "pkg" / "calc.py").read_text() == FIXED_CALC
    assert (path / "docs" / "notes.md").read_text() == "# Notes\n\nScaling uses a non-zero factor.\n"
    assert sorted(ai_fix.changed_files(path)) == ["docs/notes.md", "pkg/calc.py"]


def test_create_worktree_refuses_a_folder_inside_another_repository(repo):
    with pytest.raises(ai_fix.WorktreeError, match="not the top directory"):
        ai_fix.create_worktree(repo / "pkg", "x")


def test_whitespace_damage_is_tolerated(repo):
    path, _ = ai_fix.create_worktree(repo, "ws")
    damaged = GOOD_DIFF.replace("     return x * factor", "   return x * factor")

    result = ai_fix.apply_patch(path, ai_fix.normalize_diff(damaged))

    assert result["applied"] and result["method"] == "git apply --recount --ignore-whitespace"
    assert "git apply --recount --check: error" in result["output"]


def test_a_diff_that_does_not_apply_leaves_a_clean_worktree(repo):
    before = state(repo)
    path, _ = ai_fix.create_worktree(repo, "bad")

    result = ai_fix.apply_patch(path, BAD_DIFF)

    assert result == {"applied": False, "method": None, "output": result["output"]}
    assert "git apply --recount --check: error" in result["output"] and "patch --fuzz=2" in result["output"]
    assert git(path, "status", "--porcelain") == ""                          # no .rej / .orig / half patch
    assert state(repo) == before


def test_paths_through_a_symlink_are_refused(repo, tmp_path):
    os.symlink(tmp_path / "outside", repo / "linked")
    git(repo, "add", "linked")
    git(repo, "commit", "-qm", "link")
    path, _ = ai_fix.create_worktree(repo, "link")
    diff = "--- a/linked/evil.py\n+++ b/linked/evil.py\n@@ -0,0 +1 @@\n+x = 1\n"

    result = ai_fix.apply_patch(path, diff)

    assert not result["applied"] and result["output"] == "refused: linked/evil.py goes through the symlink linked"
    assert not (tmp_path / "outside").exists()


def test_file_changing_commands_refuse_the_main_working_tree(repo, tmp_path):
    (tmp_path / "scratch").mkdir()
    before = state(repo)

    with pytest.raises(ai_fix.WorktreeError, match="not a scratch worktree"):
        ai_fix.apply_patch(repo, GOOD_DIFF)
    with pytest.raises(ai_fix.WorktreeError):
        ai_fix.reset_worktree(repo)
    with pytest.raises(ai_fix.WorktreeError):
        ai_fix.run_tests(repo)

    # a directory inside the scratch area that is not a linked worktree is refused too
    plain = tmp_path / "scratch" / "plain"
    plain.mkdir()
    assert not ai_fix.is_scratch_worktree(plain) and not ai_fix.is_scratch_worktree(tmp_path / "scratch")
    assert state(repo) == before


class FakeRun:
    """A subprocess.run stand-in: git apply checks fail, GNU patch behaves as scripted."""

    def __init__(self, patch_returncodes):
        self.patch_returncodes, self.calls = list(patch_returncodes), []

    def __call__(self, command, **kwargs):
        self.calls.append((command, kwargs.get("input")))
        if command[0] == "patch":
            code = self.patch_returncodes.pop(0)
            if isinstance(code, Exception):
                raise code
            return subprocess.CompletedProcess(command, code, "checking file pkg/calc.py\n", "")
        return subprocess.CompletedProcess(command, 1, "", "error: patch failed")


@pytest.fixture
def fake_worktree(tmp_path):
    """A directory the guard accepts as a linked worktree (its .git is a file)."""
    path = tmp_path / "scratch" / "fake"
    path.mkdir(parents=True)
    (path / ".git").write_text("gitdir: /nowhere\n")
    return path


def test_gnu_patch_is_the_last_resort_and_runs_a_dry_run_first(fake_worktree):
    runner = FakeRun([0, 0])

    result = ai_fix.apply_patch(fake_worktree, GOOD_DIFF, runner=runner)

    assert result["applied"] and result["method"] == "patch -p1 --fuzz=2"
    patch_calls = [command for command, _ in runner.calls if command[0] == "patch"]
    assert patch_calls[0][-1] == "--dry-run" and "--dry-run" not in patch_calls[1]
    assert "--batch" in patch_calls[0] and "--reject-file=-" in patch_calls[0]
    assert all(given == GOOD_DIFF for _, given in runner.calls if given is not None)     # the diff goes through stdin

    missing = ai_fix.apply_patch(fake_worktree, GOOD_DIFF, runner=FakeRun([FileNotFoundError("patch")]))
    assert not missing["applied"] and "patch --fuzz=2: could not run" in missing["output"]

    refused = ai_fix.apply_patch(fake_worktree, GOOD_DIFF, runner=FakeRun([1]))
    assert not refused["applied"] and sum(1 for command, _ in runner.calls if command[0] == "patch") == 2


def test_tests_run_without_secrets_and_report_timeouts(fake_worktree, monkeypatch):
    monkeypatch.setenv("GROQ_API_KEYS", "gsk_real")
    monkeypatch.setenv("MY_SERVICE_TOKEN", "t")
    monkeypatch.setenv("GH_TOKEN", "g")
    seen = {}

    def runner(command, **kwargs):
        seen.update(command=command, **kwargs)
        return subprocess.CompletedProcess(command, 1, "..F\nFAILED tests/test_x.py::test_y\n1 failed, 2 passed in 0.1s\n", "")

    result = ai_fix.run_tests(fake_worktree, python="/venv/python", runner=runner)

    assert result == {"ok": False, "returncode": 1, "summary": "1 failed, 2 passed in 0.1s", "output": result["output"]}
    assert seen["command"] == ["/venv/python", "-m", "pytest", "-q", "-p", "no:cacheprovider", "-p", "sandbox_plugin"]
    assert seen["env"]["SANDBOX_ALLOW_SUBPROCESS"] == "1" and seen["env"]["PYTHONPATH"].split(os.pathsep)[0].endswith("tools")
    assert seen["cwd"] == str(fake_worktree / "rag") and seen["timeout"] == ai_fix.TEST_TIMEOUT
    env = seen["env"]
    assert env["GROQ_API_KEYS"] == "" and env["OLLAMA_MODEL"] == "" and "MY_SERVICE_TOKEN" not in env and "GH_TOKEN" not in env
    assert env["PATH"] == os.environ["PATH"]

    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    assert ai_fix.run_tests(fake_worktree, runner=slow, timeout=5)["summary"] == "pytest timed out after 5 s"

    def missing(command, **kwargs):
        raise FileNotFoundError("no rag/ directory")

    assert ai_fix.run_tests(fake_worktree, runner=missing)["summary"].startswith("pytest could not start")


# ---- report ------------------------------------------------------------------------------------

def record(**extra):
    base = {
        "when": "2026-10-21 23:00", "date": "2026-10-21", "slug": "calc-scale", "issue": ISSUE, "repo": "self",
        "repo_root": "/repo", "head": "abc1234", "model": "qwen/qwen3.8-27b", "dry_run": False, "retrieval": "git grep",
        "contexts": [{"file": "pkg/calc.py", "start_line": 6, "end_line": 9, "origin": "definition", "label": "a | b",
                      "note": "indexed at lines 1-4, moved at HEAD", "content": "x"}],
        "prompt": "p" * 400,
    }
    base.update(extra)
    return base


def test_dry_run_report_shows_the_prompt_and_says_nothing_was_called():
    text = ai_fix.render_report(record(dry_run=True, uncommitted=["pkg/calc.py"]))

    assert "model `qwen/qwen3.8-27b` (not called: dry run)" in text and "DRY RUN: no LLM call, no worktree." in text
    assert "| 1 | `pkg/calc.py` | 6-9 | definition | a \\| b; indexed at lines 1-4, moved at HEAD |" in text
    assert "Uncommitted changes in `pkg/calc.py` are not in the context" in text
    assert "Prompt: 400 chars (~100 tokens), max_tokens 900." in text
    assert "## Prompt that would be sent" in text and "## Apply" not in text


def test_full_report_sections():
    applied = record(llm_model="qwen/qwen3.8-27b", diff=ai_fix.normalize_diff(GOOD_DIFF), generation_ms=1234,
                     worktree="/scratch/calc-scale", branch="ai-fix/calc-scale", changed_files=["pkg/calc.py"],
                     apply={"applied": True, "method": "git apply --recount", "output": "ok"},
                     tests={"ok": True, "summary": "1 passed in 0.1s", "output": "."})

    text = ai_fix.render_report(applied)

    assert "(answered)" in text and "Unified diff (1234 ms, files: `pkg/calc.py`)" in text
    assert "Result: **applied with git apply --recount**" in text and "Result: **passed** - 1 passed in 0.1s" in text
    assert "git worktree remove --force /scratch/calc-scale && git branch -D ai-fix/calc-scale" in text
    assert "Nothing was committed and the main working tree was not modified." in text

    # a failed worktree used to be stored as llm_error, which hid the diff
    failed = ai_fix.render_report(record(llm_model="m", diff=GOOD_DIFF, generation_ms=5, worktree_error="branch exists"))
    assert "```diff" in failed and "Worktree could not be created: branch exists" in failed and "Request failed" not in failed

    refused = ai_fix.render_report(record(llm_model="m", diff=TRAVERSAL_DIFF, generation_ms=5, diff_problems=["unsafe path"]))
    assert "Validation problems (diff refused): unsafe path" in refused and "Not run (no patch applied)." in refused

    error = ai_fix.render_report(record(llm_error="Groq rate limit reached"))
    assert "(request failed)" in error and "Request failed: Groq rate limit reached" in error


def test_write_report_names_dry_runs(tmp_path):
    path = ai_fix.write_report(record(dry_run=True))

    assert path == tmp_path / "reports" / "ai-fix-2026-10-21-calc-scale-dry-run.md"
    assert json.loads(path.with_suffix(".json").read_text())["issue"] == ISSUE
    assert ai_fix.write_report(record(), tmp_path / "x" / "r.md") == tmp_path / "x" / "r.md"


# ---- main ----------------------------------------------------------------------------------------

def reports(tmp_path):
    folder = tmp_path / "reports"
    return sorted(p.name for p in folder.iterdir()) if folder.exists() else []


def test_dry_run_builds_the_prompt_without_any_llm_call(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(ai_fix, "get_llm", lambda *a, **k: pytest.fail("the dry run must not create an LLM client"))
    monkeypatch.setattr(ai_fix, "urlopen", lambda url, timeout=None: FakeResponse({"results": [
        {"file": "pkg/calc.py", "start_line": 6, "end_line": 9, "method": "scale", "content": "def scale(x, factor=2):"},
    ]}))

    assert ai_fix.main(["--issue", ISSUE, "--dry-run"]) == 0

    out = capsys.readouterr().out
    assert "DRY RUN - prompt (" in out and "def scale(x, factor=2):" in out
    assert reports(tmp_path) == ["ai-fix-" + ai_fix.datetime.date.today().isoformat() + "-calc-scale-should-reject-a-zero-factor-dry-run.json",
                                 "ai-fix-" + ai_fix.datetime.date.today().isoformat() + "-calc-scale-should-reject-a-zero-factor-dry-run.md"]
    assert not scratch(tmp_path).exists()


def test_without_any_llm_the_run_stops_before_the_worktree(repo, tmp_path, capsys):
    assert ai_fix.main(["--issue", ISSUE, "--no-api"]) == 0

    assert "No LLM configured" in capsys.readouterr().out
    assert not scratch(tmp_path).exists() and reports(tmp_path) == []


def test_only_the_local_model_configured_is_not_used_implicitly(repo, tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("OLLAMA_MODEL", "llama3.2:3b")
    monkeypatch.setattr(llm, "ollama_complete", lambda *a, **k: pytest.fail("the local model must not be called"))

    assert ai_fix.main(["--issue", ISSUE, "--no-api"]) == 0
    assert "No Groq key configured" in capsys.readouterr().out and not scratch(tmp_path).exists()


def test_end_to_end_fix_in_a_worktree_with_tests(repo, tmp_path, model, capsys):
    model["reply"] = "<think>small change</think>\n```diff\n" + GOOD_DIFF + "```"
    before = state(repo)

    code = ai_fix.main(["--issue", ISSUE, "--no-api", "--run-tests"])

    out = capsys.readouterr().out
    assert code == 0, out
    worktree = scratch(tmp_path) / "calc-scale-should-reject-a-zero-factor"
    assert (worktree / "pkg" / "calc.py").read_text() == FIXED_CALC
    assert state(repo) == before                                              # main tree and history untouched
    assert git(repo, "rev-parse", "ai-fix/calc-scale-should-reject-a-zero-factor") == git(repo, "rev-parse", "HEAD")

    sent = model["prompts"][0]
    assert "definition of scale" in sent and 'def scale(x, factor=2):\n    """Multiply x."""' in sent

    report = (tmp_path / "reports" / f"ai-fix-{ai_fix.datetime.date.today()}-calc-scale-should-reject-a-zero-factor.md").read_text()
    assert "Result: **applied with git apply --recount**" in report and "Result: **passed** - 1 passed" in report
    assert "--- a/pkg/calc.py\n+++ b/pkg/calc.py" in report and "(answered)" in report


def test_failing_tests_exit_3(repo, tmp_path, model, monkeypatch):
    model["reply"] = GOOD_DIFF
    monkeypatch.setattr(ai_fix, "run_tests", lambda worktree: {"ok": False, "returncode": 1, "summary": "1 failed", "output": "F"})

    assert ai_fix.main(["--issue", ISSUE, "--no-api"]) == 3


def test_tests_are_skipped_when_asked_or_for_ushahidi(repo, tmp_path, model, monkeypatch):
    model["reply"] = GOOD_DIFF
    monkeypatch.setattr(ai_fix, "run_tests", lambda worktree: pytest.fail("tests must not run"))

    assert ai_fix.main(["--issue", ISSUE, "--no-api", "--no-run-tests"]) == 0

    monkeypatch.setattr(ai_fix, "REPO_ROOTS", {"self": tmp_path / "missing", "ushahidi": repo})
    assert ai_fix.main(["--issue", ISSUE, "--no-api", "--repo", "ushahidi", "--run-tests"]) == 0

    texts = [p.read_text() for p in (tmp_path / "reports").glob("*.md")]
    assert any("Not run (--no-run-tests)." in t for t in texts)
    assert any("Not run (tests run only for repo self (Ushahidi needs PHP/composer))." in t for t in texts)


def test_path_traversal_diff_is_refused_before_any_worktree(repo, tmp_path, model, capsys):
    model["reply"] = TRAVERSAL_DIFF

    assert ai_fix.main(["--issue", ISSUE, "--no-api"]) == 1

    assert "Diff rejected: unsafe path '../outside.py'" in capsys.readouterr().out
    assert not scratch(tmp_path).exists() and not (tmp_path / "outside.py").exists()
    assert any("Validation problems (diff refused)" in p.read_text() for p in (tmp_path / "reports").glob("*.md"))


def test_a_diff_that_does_not_apply_exits_2_and_keeps_main_clean(repo, tmp_path, model):
    model["reply"] = BAD_DIFF
    before = state(repo)

    assert ai_fix.main(["--issue", ISSUE, "--no-api"]) == 2

    worktree = scratch(tmp_path) / "calc-scale-should-reject-a-zero-factor"
    assert worktree.is_dir() and git(worktree, "status", "--porcelain") == ""
    assert state(repo) == before
    report = next((tmp_path / "reports").glob("*.md")).read_text()
    assert "Result: **FAILED**" in report and "the clean worktree is still at" in report


def test_no_patch_and_failed_requests_are_reported(repo, tmp_path, model, capsys):
    model["reply"] = "NO-PATCH: the validation helper is not shown"
    assert ai_fix.main(["--issue", ISSUE, "--no-api"]) == 1
    assert "No usable diff: NO-PATCH: the validation helper is not shown" in capsys.readouterr().out

    model["reply"] = RuntimeError("Error code: 500 - upstream down")
    assert ai_fix.main(["--issue", ISSUE, "--no-api", "--output", str(tmp_path / "failed.md")]) == 1
    assert "Request failed: Groq request failed" in (tmp_path / "failed.md").read_text()
    assert not scratch(tmp_path).exists()


def test_worktree_failure_keeps_the_diff_in_the_report(repo, tmp_path, model, monkeypatch):
    model["reply"] = GOOD_DIFF

    def refuse(root, slug):
        raise ai_fix.WorktreeError("branch ai-fix/x already exists")

    monkeypatch.setattr(ai_fix, "create_worktree", refuse)

    assert ai_fix.main(["--issue", ISSUE, "--no-api", "--output", str(tmp_path / "w.md")]) == 2
    text = (tmp_path / "w.md").read_text()
    assert "```diff" in text and "Worktree could not be created: branch ai-fix/x already exists" in text


def test_command_line_errors(repo, tmp_path, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        ai_fix.main(["--issue", ISSUE, "--k", "0"])
    with pytest.raises(SystemExit):
        ai_fix.main([])

    assert ai_fix.main(["--issue-file", str(tmp_path / "missing.md")]) == 1
    assert "Cannot read the issue file" in capsys.readouterr().out

    (tmp_path / "empty.md").write_text("  \n")
    assert ai_fix.main(["--issue-file", str(tmp_path / "empty.md")]) == 1

    assert ai_fix.main(["--issue", ISSUE, "--files", "../outside.py"]) == 1
    assert "refused" in capsys.readouterr().out

    monkeypatch.setenv("GROQ_API_KEYS", "gsk_fake")
    assert ai_fix.main(["--issue", ISSUE, "--no-api", "--model", "gpt-9"]) == 1
    assert "Unknown model 'gpt-9'" in capsys.readouterr().out

    assert ai_fix.main(["--issue", "zzqx qqzv", "--no-api"]) == 1
    assert "Nothing retrieved" in capsys.readouterr().out


def test_script_help_runs_as_a_program():
    result = subprocess.run([sys.executable, str(Path(ai_fix.__file__)), "--help"], capture_output=True, text=True, timeout=60)

    assert result.returncode == 0 and "Sweep-style" in result.stdout and "--dry-run" in result.stdout


def test_git_errors_are_wrapped(tmp_path):
    def missing(command, **kwargs):
        raise FileNotFoundError("git")

    def slow(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    with pytest.raises(ai_fix.GitError, match="git status failed"):
        ai_fix.git(["status"], tmp_path, runner=missing)
    with pytest.raises(ai_fix.GitError):
        ai_fix.git(["status"], tmp_path, runner=slow)
    with pytest.raises(ai_fix.WorktreeError, match="not a git repository"):
        ai_fix.git(["status"], tmp_path, check=True)
    assert ai_fix.git(["status"], tmp_path).returncode != 0                     # without check: just the result


def test_a_failed_apply_after_a_good_check_resets_the_worktree(fake_worktree):
    calls = []

    def runner(command, **kwargs):
        calls.append(command)
        if command[:2] == ["git", "apply"]:
            code = 0 if "--check" in command else 1
            return subprocess.CompletedProcess(command, code, "", "" if code == 0 else "error: disk full")
        if command[0] == "patch":
            return subprocess.CompletedProcess(command, 1, "Hunk #1 FAILED", "")
        return subprocess.CompletedProcess(command, 0, "", "")

    result = ai_fix.apply_patch(fake_worktree, GOOD_DIFF, runner=runner)

    assert not result["applied"] and "git apply --recount: error: disk full" in result["output"]
    assert ["git", "reset", "-q", "--hard", "HEAD"] in calls and ["git", "clean", "-fdq"] in calls


def test_dry_run_notes_uncommitted_changes(repo, tmp_path, capsys):
    (repo / "pkg" / "calc.py").write_text(CALC + "# work in progress\n")

    assert ai_fix.main(["--issue", ISSUE, "--dry-run", "--no-api", "--output", str(tmp_path / "d.md")]) == 0

    assert "Note: uncommitted changes in pkg/calc.py are not used" in capsys.readouterr().out
    text = (tmp_path / "d.md").read_text()
    assert "Uncommitted changes in `pkg/calc.py` are not in the context or the worktree (both use HEAD)." in text
    assert "# work in progress" not in text


def test_successful_runs_are_added_to_the_ci_step_summary(repo, tmp_path, model, monkeypatch):
    model["reply"] = GOOD_DIFF
    summary = tmp_path / "summary.md"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))

    assert ai_fix.main(["--issue", ISSUE, "--no-api", "--no-run-tests"]) == 0
    assert summary.read_text().startswith("# AI fix — calc-scale-should-reject-a-zero-factor")


def test_apply_errors_from_git_are_reported(repo, tmp_path, model, monkeypatch):
    model["reply"] = GOOD_DIFF

    def broken(worktree, diff):
        raise ai_fix.GitError("git apply failed: timed out")

    monkeypatch.setattr(ai_fix, "apply_patch", broken)

    assert ai_fix.main(["--issue", ISSUE, "--no-api", "--output", str(tmp_path / "a.md")]) == 2
    assert "git failed: git apply failed: timed out" in (tmp_path / "a.md").read_text()


def test_report_fences_survive_backticks_in_the_content():
    assert ai_fix.fenced("plain", "text") == ["```text", "plain", "```"]
    assert ai_fix.fenced("a ``` b ```` c")[0] == "`````" and ai_fix.fenced(None) == ["```", "", "```"]

    text = ai_fix.render_report(record(dry_run=True, prompt="README:\n```python\nx = 1\n```"))
    assert "````text\nREADME:\n```python\nx = 1\n```\n````" in text


def test_only_files_shown_in_the_prompt_may_be_patched():
    contexts = [{"file": f"f{i}.py", "start_line": 1, "end_line": 2, "content": "x" * 3000, "label": ""} for i in range(5)]

    prompt = ai_fix.build_prompt("issue", contexts)

    # three 2,500-char chunks fill the 9,000-char budget; f3/f4 were retrieved but never shown
    assert ai_fix.shown_files(prompt, contexts) == {"f0.py", "f1.py", "f2.py"}
    assert "----- 2 more chunk(s) omitted for size -----" in prompt


def test_a_non_object_api_reply_counts_as_unavailable(monkeypatch):
    monkeypatch.setattr(ai_fix, "urlopen", lambda url, timeout=None: FakeResponse(["not", "an", "object"]))

    with pytest.raises(ai_fix.RetrievalUnavailable, match="not a JSON object"):
        ai_fix.retrieve_api("q")

    monkeypatch.setattr(ai_fix, "urlopen", lambda url, timeout=None: FakeResponse({"results": ["junk", {"file": "a.py"}]}))
    assert [c["file"] for c in ai_fix.retrieve_api("q")] == ["a.py"]
