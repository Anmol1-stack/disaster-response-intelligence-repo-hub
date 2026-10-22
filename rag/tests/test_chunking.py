import chunking
from chunking import (
    build_embedding_text,
    build_metadata,
    collect_chunks,
    markdown_chunks_from_text,
    php_chunks_from_code,
    split_into_windows,
)


INCLUDE_DIRS = {"src", "routes"}

DOC_DIRS = {"src"}


def test_short_content_is_one_window():
    assert split_into_windows("a\nb\nc", 10) == [("a\nb\nc", 10, 12)]


def test_long_content_is_split_with_overlap():
    lines = [f"line {i}" for i in range(1, 151)]
    windows = split_into_windows("\n".join(lines), 1)

    # Every line is covered and windows overlap
    covered = set()
    for text, first, last in windows:
        assert len(text.split("\n")) <= chunking.MAX_CHUNK_LINES
        assert text.split("\n")[0] == f"line {first}"
        assert text.split("\n")[-1] == f"line {last}"
        covered.update(range(first, last + 1))
    assert covered == set(range(1, 151))
    assert windows[1][1] <= windows[0][2]


def test_long_method_is_split_into_parts():
    body = "\n".join(f"        $x{i} = {i};" for i in range(100))
    code = f"<?php\nclass Big {{\n    public function huge()\n    {{\n{body}\n    }}\n}}\n"

    chunks = php_chunks_from_code(code, "src/Big.php", "Big.php")

    assert len(chunks) > 1
    assert all(c["method"] == "huge" and c["class"] == "Big" for c in chunks)
    assert [c["part"] for c in chunks] == list(range(1, len(chunks) + 1))
    assert all(c["parts"] == len(chunks) for c in chunks)


def test_markdown_split_by_heading(read_fixture):
    chunks = markdown_chunks_from_text(
        read_fixture("src/Ushahidi/DataSource/data-flows.md"),
        "src/Ushahidi/DataSource/data-flows.md",
        "data-flows.md",
    )

    headings = [c["method"] for c in chunks]
    assert headings == ["Data source flows", "Incoming SMS", "Outgoing messages"]
    assert all(c["type"] == "doc" for c in chunks)
    assert "Twilio" in chunks[1]["content"]
    assert chunks[1]["start_line"] == 5


def test_metadata_only_contains_chroma_compatible_values(read_fixture):
    chunks = php_chunks_from_code(
        read_fixture("src/Ushahidi/DataSource/Twilio/TwilioController.php"),
        "src/Ushahidi/DataSource/Twilio/TwilioController.php",
        "TwilioController.php",
    )

    for chunk in chunks:
        metadata = build_metadata(chunk)
        for value in metadata.values():
            assert isinstance(value, (str, int, float, bool))
        # Needed by the retriever's implementation signal
        assert metadata["abstract"] is False
        assert metadata["start_line"] >= 1


def test_embedding_text_contains_identifiers(read_fixture):
    chunks = php_chunks_from_code(
        read_fixture("src/Ushahidi/Contracts/EntityExists.php"),
        "src/Ushahidi/Contracts/EntityExists.php",
        "EntityExists.php",
    )

    text = build_embedding_text(chunks[0])
    assert "Interface: EntityExists" in text
    assert "Method: exists" in text
    assert "src/Ushahidi/Contracts/EntityExists.php" in text


def test_collect_chunks_covers_code_routes_and_docs(sample_repo):
    php_files, doc_files, chunks = collect_chunks(sample_repo, INCLUDE_DIRS, DOC_DIRS)

    sources = {c["source"] for c in chunks}

    assert len(php_files) == 4
    assert len(doc_files) == 1
    assert "routes/api.php" in sources
    assert "src/Ushahidi/DataSource/data-flows.md" in sources
    # Sources always use forward slashes, even on Windows
    assert all("\\" not in s for s in sources)


# ---- multi-language / multi-repo chunking (2026-10-21) ------------------

def test_python_chunks_have_module_namespace_and_repo(sample_py_repo):
    code = (sample_py_repo / "pkg" / "dispatcher.py").read_text(encoding="utf-8")

    chunks = chunking.python_chunks_from_code(code, "pkg/dispatcher.py", "dispatcher.py", repo="self")

    assert [(c["class"], c["method"], c["type"]) for c in chunks] == [
        ("", "", "module"),                                     # docstring + import
        ("AlertDispatcher", "", "class"),                       # class header + docstring
        ("AlertDispatcher", "__init__", "method"),
        ("AlertDispatcher", "pick_responder", "method"),
        ("AlertDispatcher", "dispatch", "method"),
    ]
    assert all(c["language"] == "python" and c["repo"] == "self" and c["namespace"] == "pkg.dispatcher" for c in chunks)
    dispatch = chunks[4]
    assert dispatch["parameter_types"] == {"alert": "dict"}
    assert {"object": "self.channel", "method": "send"} in dispatch["calls"]

    metadata = build_metadata(dispatch)
    assert metadata["repo"] == "self" and metadata["commit"] == ""
    assert "self.channel->send" in metadata["calls"]
    assert all(isinstance(v, (str, int, float, bool)) for v in metadata.values())

    text = build_embedding_text(dispatch)
    assert "Namespace: pkg.dispatcher" in text and "Class: AlertDispatcher" in text


def test_module_and_class_chunks_have_chroma_metadata_and_embedding_text(sample_py_repo):
    code = (sample_py_repo / "pkg" / "dispatcher.py").read_text(encoding="utf-8")
    module, header = chunking.python_chunks_from_code(code, "pkg/dispatcher.py", "dispatcher.py", repo="self")[:2]

    assert (module["start_line"], module["end_line"]) == (1, 3)
    assert module["content"] == '"""Route incident alerts to responders."""\n\nfrom pkg.channels import SmsChannel'
    assert (header["start_line"], header["end_line"]) == (6, 7)
    assert header["content"].startswith("class AlertDispatcher:")

    for chunk in (module, header):
        metadata = build_metadata(chunk)
        assert all(isinstance(v, (str, int, float, bool)) for v in metadata.values())
        assert metadata["abstract"] is False and metadata["method"] == ""
        assert metadata["type"] == chunk["type"]

    assert "Type: module" in build_embedding_text(module) and "Class: \n" in build_embedding_text(module)
    assert "Class: AlertDispatcher" in build_embedding_text(header) and "Type: class" in build_embedding_text(header)


def test_python_module_name():
    assert chunking.python_module_name("rag/tools/tag_repo.py") == "rag.tools.tag_repo"
    assert chunking.python_module_name("setup.py") == "setup"


def test_code_chunks_from_units_is_the_shared_builder(read_fixture):
    from php_extractor import extract_php_units

    code = read_fixture("src/Ushahidi/Contracts/EntityExists.php")
    via_php = php_chunks_from_code(code, "src/X.php", "X.php", repo="ushahidi")
    via_units = chunking.code_chunks_from_units(extract_php_units(code), "src/X.php", "X.php", "php", "ushahidi")

    assert via_php == via_units
    assert via_php[0]["repo"] == "ushahidi"
    # Old call signature (no repo) still works
    assert php_chunks_from_code(code, "src/X.php", "X.php")[0]["repo"] == ""


def test_is_excluded_matches_components_and_subpaths():
    from pathlib import PurePosixPath

    excluded = {"__pycache__", "tests/generated", ".venv"}
    assert chunking.is_excluded(PurePosixPath("rag/__pycache__/a.py"), excluded)
    assert chunking.is_excluded(PurePosixPath("rag/tests/generated/test_x.py"), excluded)
    assert chunking.is_excluded(PurePosixPath(".venv/lib/x.py"), excluded)
    assert not chunking.is_excluded(PurePosixPath("rag/tests/test_x.py"), excluded)
    assert not chunking.is_excluded(PurePosixPath("generated.py"), excluded)      # file names are never "dirs"
    assert not chunking.is_excluded(PurePosixPath("rag/x.py"), set())


def test_collect_chunks_python_repo_with_root_docs_and_exclusions(sample_py_repo, tmp_path):
    import shutil

    repo = tmp_path / "repo"
    shutil.copytree(sample_py_repo, repo)
    (repo / "pkg" / "__pycache__").mkdir(exist_ok=True)
    (repo / "pkg" / "__pycache__" / "cached.py").write_text("def cached(): pass\n")
    (repo / ".venv" / "lib").mkdir(parents=True)
    (repo / ".venv" / "lib" / "site.py").write_text("def site(): pass\n")
    (repo / "notes.md").write_text("# Notes\nroot level\n")

    code_files, doc_files, chunks = collect_chunks(
        repo, {"pkg"}, {"docs", "."}, languages=("python", "markdown"),
        exclude_dirs={"tests/generated", ".venv"}, repo="self",
    )

    code_sources = sorted(f.relative_to(repo).as_posix() for f in code_files)
    assert code_sources == ["pkg/__init__.py", "pkg/channels.py", "pkg/dispatcher.py", "pkg/tools/__init__.py", "pkg/tools/cli.py"]
    assert sorted(f.relative_to(repo).as_posix() for f in doc_files) == ["README.md", "docs/channels.md", "notes.md"]

    sources = {c["source"] for c in chunks}
    assert "README.md" in sources and "docs/channels.md" in sources
    assert not any("generated" in s or "__pycache__" in s or ".venv" in s for s in sources)
    assert all(c["repo"] == "self" for c in chunks)
    # pkg/__init__.py has no function: indexed as one "file" unit
    init_chunks = [c for c in chunks if c["source"] == "pkg/__init__.py"]
    assert len(init_chunks) == 1 and init_chunks[0]["type"] == "file"
    # The empty pkg/tools/__init__.py yields nothing
    assert not [c for c in chunks if c["source"] == "pkg/tools/__init__.py"]


def test_collect_chunks_default_languages_match_the_old_behaviour(sample_repo):
    old = collect_chunks(sample_repo, INCLUDE_DIRS, DOC_DIRS)
    explicit = collect_chunks(sample_repo, INCLUDE_DIRS, DOC_DIRS, languages=("php", "markdown"), exclude_dirs=())

    assert [f.name for f in old[0]] == [f.name for f in explicit[0]]
    assert len(old[2]) == len(explicit[2])
    assert all(c["repo"] == "" for c in old[2])

    only_code = collect_chunks(sample_repo, INCLUDE_DIRS, DOC_DIRS, languages=("php",))
    assert only_code[1] == [] and all(c["type"] != "doc" for c in only_code[2])


def test_collect_chunks_rejects_unknown_language(sample_repo):
    import pytest

    with pytest.raises(ValueError):
        collect_chunks(sample_repo, INCLUDE_DIRS, DOC_DIRS, languages=("cobol",))


# ---- line numbers and long markdown sections (2026-10-22) -------------------

def test_split_lines_ignores_only_the_final_newline():
    assert chunking.split_lines("a\nb\nc\n") == ["a", "b", "c"]
    assert chunking.split_lines("a\nb\nc") == ["a", "b", "c"]
    assert chunking.split_lines("a\n\n") == ["a", ""]                  # the blank line 2 is real
    assert chunking.split_lines("a\r\nb\r\n") == ["a\r", "b\r"]        # CRLF text kept, still 2 lines
    assert chunking.split_lines("a\x0cb\n") == ["a\x0cb"]               # a form feed is no line break
    assert chunking.split_lines("") == [""] and chunking.split_lines("\n") == [""]


def test_window_end_line_ignores_the_trailing_newline():
    assert split_into_windows("a\nb\nc\n", 10) == [("a\nb\nc\n", 10, 12)]

    lines = [f"line {i}" for i in range(1, 101)]
    windows = split_into_windows("\n".join(lines) + "\n", 1)
    assert windows[-1][2] == 100 and windows[-1][0].split("\n")[-1] == "line 100"


def test_whole_file_units_end_on_the_last_line(sample_repo):
    code = (sample_repo / "routes" / "api.php").read_text(encoding="utf-8")
    assert code.endswith("\n") and len(code.splitlines()) == 7

    chunks = php_chunks_from_code(code, "routes/api.php", "api.php")

    assert [(c["type"], c["start_line"], c["end_line"]) for c in chunks] == [("file", 1, 7)]


def test_markdown_last_chunk_ends_on_the_last_line(read_fixture):
    text = read_fixture("src/Ushahidi/DataSource/data-flows.md")
    assert text.endswith("\n") and len(text.splitlines()) == 13

    chunks = markdown_chunks_from_text(text, "x.md", "x.md")

    assert [(c["start_line"], c["end_line"]) for c in chunks] == [(1, 4), (5, 10), (11, 13)]
    five = markdown_chunks_from_text("# A\none\ntwo\nthree\nfour\n", "y.md", "y.md")
    assert [(c["start_line"], c["end_line"]) for c in five] == [(1, 5)]


def test_long_markdown_section_is_split_into_contiguous_parts():
    body = [f"Line {i:03d} of a long section about message routing and responders." for i in range(1, 121)]
    text = "\n".join(["# Intro", "short", "", "## Long section"] + body + ["", "## After", "tail"]) + "\n"
    lines = text.splitlines()

    chunks = markdown_chunks_from_text(text, "docs/long.md", "long.md")
    long_parts = [c for c in chunks if c["method"] == "Long section"]

    assert len(long_parts) >= 3
    assert long_parts[0]["start_line"] == 4 and long_parts[-1]["end_line"] == 125
    for previous, current in zip(long_parts[:-1], long_parts[1:], strict=True):
        assert current["start_line"] == previous["end_line"] + 1                  # no gap, no overlap
    for chunk in chunks:
        assert chunk["content"] == "\n".join(lines[chunk["start_line"] - 1:chunk["end_line"]])
        assert len(chunk["content"]) <= chunking.MAX_DOC_CHARS + 80               # at most one line over
    assert [c["part"] for c in long_parts] == list(range(1, len(long_parts) + 1))
    assert {c["parts"] for c in long_parts} == {len(long_parts)}
    assert [(c["method"], c["part"], c["parts"]) for c in chunks if c["method"] != "Long section"] == [
        ("Intro", 1, 1), ("After", 1, 1),
    ]
    assert chunks[-1]["end_line"] == len(lines)


# ---- indexing scope: which files a repository config selects -----------------

def scoped_repo(sample_repo, tmp_path):
    """sample_repo plus files that must stay out of the Ushahidi index."""
    import shutil

    repo = tmp_path / "ushahidi"
    shutil.copytree(sample_repo, repo)
    for relative in ("vendor/x.php", "tests/y.php", "index.php", "src/vendor/z.php"):
        (repo / relative).parent.mkdir(parents=True, exist_ok=True)
        (repo / relative).write_text("<?php function outside() { return 1; }\n", encoding="utf-8")
    (repo / "README.md").write_text("# Platform\nroot readme\n", encoding="utf-8")
    (repo / "tests" / "notes.md").write_text("# Test notes\n", encoding="utf-8")
    return repo


def test_indexing_scope_follows_the_ushahidi_config(sample_repo, tmp_path):
    import config

    repo = scoped_repo(sample_repo, tmp_path)

    code_files, doc_files, chunks = collect_chunks(repo, config.INCLUDE_DIRS, config.DOC_DIRS, languages=("php", "markdown"))

    relative = sorted(f.relative_to(repo).as_posix() for f in code_files)
    assert relative == [
        "routes/api.php",
        "src/Ushahidi/Contracts/EntityExists.php",
        "src/Ushahidi/Core/Usecase/Concerns/VerifyEntityLoaded.php",
        "src/Ushahidi/DataSource/Twilio/TwilioController.php",
        "src/vendor/z.php",                       # only the FIRST path component is checked
    ]
    assert [f.relative_to(repo).as_posix() for f in doc_files] == ["src/Ushahidi/DataSource/data-flows.md"]
    sources = {c["source"] for c in chunks}
    assert not sources & {"vendor/x.php", "tests/y.php", "index.php", "README.md", "tests/notes.md"}


def test_indexing_scope_root_files_only_with_dot_and_exclusions_win(sample_repo, tmp_path):
    import config

    repo = scoped_repo(sample_repo, tmp_path)

    code_files, doc_files, _ = collect_chunks(
        repo, set(config.INCLUDE_DIRS) | {"."}, set(config.DOC_DIRS) | {"."},
        languages=("php", "markdown"), exclude_dirs={"vendor"},
    )

    code = {f.relative_to(repo).as_posix() for f in code_files}
    docs = {f.relative_to(repo).as_posix() for f in doc_files}
    assert "index.php" in code and "README.md" in docs                         # "." = files in the root
    assert not {"vendor/x.php", "tests/y.php", "src/vendor/z.php"} & code      # excluded anywhere / not included
    assert "tests/notes.md" not in docs
