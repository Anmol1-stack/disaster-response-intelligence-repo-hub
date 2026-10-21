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
        ("AlertDispatcher", "__init__", "method"),
        ("AlertDispatcher", "pick_responder", "method"),
        ("AlertDispatcher", "dispatch", "method"),
    ]
    assert all(c["language"] == "python" and c["repo"] == "self" and c["namespace"] == "pkg.dispatcher" for c in chunks)
    assert chunks[2]["parameter_types"] == {"alert": "dict"}
    assert {"object": "self.channel", "method": "send"} in chunks[2]["calls"]

    metadata = build_metadata(chunks[2])
    assert metadata["repo"] == "self" and metadata["commit"] == ""
    assert "self.channel->send" in metadata["calls"]
    assert all(isinstance(v, (str, int, float, bool)) for v in metadata.values())

    text = build_embedding_text(chunks[2])
    assert "Namespace: pkg.dispatcher" in text and "Class: AlertDispatcher" in text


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
