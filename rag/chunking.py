import re

from php_extractor import extract_php_units


# BGE reads at most 512 tokens (~2000 characters of code). Longer
# units are split into overlapping windows so the end of a long
# method is still searchable instead of being silently cut off.
MAX_CHUNK_LINES = 60

CHUNK_OVERLAP_LINES = 10

MAX_DOC_CHARS = 1800


# ============================================================
# 1. Read Source Files
# ============================================================

def read_source_file(file_path):

    try:

        return file_path.read_text(encoding="utf-8")

    except UnicodeDecodeError:

        return file_path.read_text(encoding="utf-8", errors="ignore")


# File patterns per language. Markdown is a "language" too, so one
# selection function covers code and documentation.
LANGUAGE_PATTERNS = {
    "php": "*.php",
    "python": "*.py",
    "javascript": "*.js",
    "markdown": "*.md",
}

# Folders that never hold anything worth indexing, whatever the repo
DEFAULT_EXCLUDE_DIRS = frozenset({"__pycache__", "node_modules", ".git"})


def is_excluded(relative_path, exclude_dirs):
    """
    True when a directory of the file's repo-relative path is excluded:
    either one component ("__pycache__") or a multi-component entry
    ("tests/generated") matching consecutive directories ANYWHERE in the
    path (rag/tests/generated/x.py too), never the file name itself.
    Measured 2026-10-21 on this project: without this, rglob("*.py")
    descended into .venv (thousands of files) and tests/generated.
    """

    if not exclude_dirs:

        return False

    parts = relative_path.parts[:-1]

    if any(part in exclude_dirs for part in parts):

        return True

    # Multi-component entries ("tests/generated") match wherever they
    # occur in the path, e.g. rag/tests/generated/x.py
    return any(
        "/".join(parts[start:end]) in exclude_dirs
        for start in range(len(parts))
        for end in range(start + 2, len(parts) + 1)
    )


def find_files(repo_path, include_dirs, pattern, exclude_dirs=()):
    """
    Files matching `pattern` whose FIRST path component is one of
    include_dirs, or whose leading components are a nested entry
    ("src/backend": the Drone / Field Tasking Managers keep their backend
    there, next to a frontend that is not indexed). "." in include_dirs
    selects files in the repository root itself (README.md,
    PROJECT_REPORT.md). exclude_dirs skips a file when any component of its
    path is excluded.
    """

    nested = {entry.strip("/") for entry in include_dirs if "/" in entry.strip("/")}

    files = []

    for file in sorted(repo_path.rglob(pattern)):

        if not file.is_file():

            continue

        relative_path = file.relative_to(repo_path)

        if is_excluded(relative_path, exclude_dirs):

            continue

        if len(relative_path.parts) == 1:

            if "." in include_dirs:

                files.append(file)

            continue

        if relative_path.parts[0] in include_dirs:

            files.append(file)

        elif nested and any("/".join(relative_path.parts[:k]) in nested for k in range(2, len(relative_path.parts))):

            files.append(file)

    return files


# ============================================================
# 2. Split Long Units into Windows
# ============================================================

def split_lines(text):
    """
    The lines of `text` as editors, GitHub and tree-sitter number them:
    a final newline ends the last line instead of opening an empty one,
    so a 3-line file is 3 lines (text.split("\\n") said 4, which put the
    end_line of every whole-file unit and last markdown chunk one past
    the end of the file; fixed 2026-10-22). Unlike str.splitlines(), only
    "\\n" breaks a line (a form feed or U+2028 inside the code would
    otherwise shift every later line number against tree-sitter's), and
    each line's text is kept as is ("\\r" of CRLF files included), so
    "\\n".join(lines) gives the text back.
    """

    lines = text.split("\n")

    if len(lines) > 1 and lines[-1] == "":

        lines.pop()

    return lines


def split_into_windows(content, start_line):
    """
    Return (window_text, first_line, last_line) tuples.
    Short content is returned unchanged as a single window.
    """

    lines = split_lines(content)

    if len(lines) <= MAX_CHUNK_LINES:

        return [(content, start_line, start_line + len(lines) - 1)]

    windows = []

    step = MAX_CHUNK_LINES - CHUNK_OVERLAP_LINES

    for offset in range(0, len(lines), step):

        window = lines[offset:offset + MAX_CHUNK_LINES]

        windows.append((
            "\n".join(window),
            start_line + offset,
            start_line + offset + len(window) - 1,
        ))

        if offset + MAX_CHUNK_LINES >= len(lines):

            break

    return windows


# ============================================================
# 3. Code Chunks (PHP, Python)
# ============================================================

def code_chunks_from_units(units, relative_path, filename, language, repo=""):
    """
    Turn extractor units (php_extractor / py_extractor share one shape)
    into chunk dicts, splitting long units into overlapping windows.
    `repo` is the name of the repository the file belongs to; the
    ingestion stamps it, callers that only test chunking may leave it "".
    """

    chunks = []

    for unit in units:

        windows = split_into_windows(unit["content"], unit["start_line"])

        for part, (text, first_line, last_line) in enumerate(windows, 1):

            chunks.append({

                "repo": repo,

                "source": relative_path,

                "filename": filename,

                "language": language,

                "namespace": unit["namespace"] or "",

                "class": unit["class"] or "",

                "class_kind": unit["class_kind"] or "",

                "method": unit["method"] or "",

                "type": unit["type"],

                "abstract": unit["abstract"],

                "start_line": first_line,

                "end_line": last_line,

                "part": part,

                "parts": len(windows),

                "content": text,

                "calls": unit["calls"],

                "parameter_types": unit["parameter_types"],

                "assignments": unit["assignments"],

            })

    return chunks


def php_chunks_from_code(code, relative_path, filename, repo=""):

    return code_chunks_from_units(extract_php_units(code), relative_path, filename, "php", repo)


def python_module_name(relative_path):
    """"rag/tools/tag_repo.py" -> "rag.tools.tag_repo" (the Python "namespace")."""

    path = relative_path[:-3] if relative_path.endswith(".py") else relative_path

    return ".".join(part for part in path.split("/") if part)


def python_chunks_from_code(code, relative_path, filename, repo=""):
    """
    Python units via tree-sitter-python. Python has no namespace
    declaration, so the dotted module path fills that field: it gives
    the identifier scorer the same words a PHP namespace would.
    """

    from py_extractor import extract_python_units

    units = extract_python_units(code)

    module = python_module_name(relative_path)

    for unit in units:

        unit["namespace"] = unit.get("namespace") or module

    return code_chunks_from_units(units, relative_path, filename, "python", repo)


CODE_CHUNKERS = {
    "php": php_chunks_from_code,
    "python": python_chunks_from_code,
}


# ============================================================
# 4. Markdown Documentation Chunks
# ============================================================

def markdown_chunks_from_text(text, relative_path, filename, repo=""):
    """
    Split a markdown document on headings, then split long
    sections into pieces of at most MAX_DOC_CHARS characters
    (contiguous line ranges; part/parts number the pieces of one
    section like the windows of a long code unit).
    """

    sections = []

    current_heading = ""

    current_lines = []

    current_start = 1

    for line_number, line in enumerate(split_lines(text), 1):

        if re.match(r"^#{1,6}\s", line) and current_lines:

            sections.append((current_heading, current_start, current_lines))

            current_lines = []

            current_start = line_number

        if re.match(r"^#{1,6}\s", line):

            current_heading = line.lstrip("#").strip()

        current_lines.append(line)

    if current_lines:

        sections.append((current_heading, current_start, current_lines))

    chunks = []

    for heading, start, lines in sections:

        pieces = []

        buffer = []

        buffer_start = start

        for offset, line in enumerate(lines):

            buffer.append(line)

            if sum(len(x) + 1 for x in buffer) >= MAX_DOC_CHARS:

                pieces.append((buffer_start, start + offset, buffer))

                buffer = []

                buffer_start = start + offset + 1

        if buffer:

            pieces.append((buffer_start, start + len(lines) - 1, buffer))

        # A whitespace-only piece (blank lines before the first heading) is
        # no chunk; the remaining pieces of the section are numbered
        pieces = [piece for piece in pieces if "\n".join(piece[2]).strip()]

        for part, (first_line, last_line, piece_lines) in enumerate(pieces, 1):

            chunks.append((heading, first_line, last_line, piece_lines, part, len(pieces)))

    return [

        {
            "repo": repo,
            "source": relative_path,
            "filename": filename,
            "language": "markdown",
            "namespace": "",
            "class": "",
            "class_kind": "",
            "method": heading,
            "type": "doc",
            "abstract": False,
            "start_line": first_line,
            "end_line": last_line,
            "part": part,
            "parts": parts,
            "content": "\n".join(lines),
            "calls": [],
            "parameter_types": {},
            "assignments": [],
        }

        for heading, first_line, last_line, lines, part, parts in chunks

    ]


# ============================================================
# 5. Text that gets Embedded
# ============================================================

def build_embedding_text(chunk):

    if chunk["type"] == "doc":

        return (
            f"Documentation: {chunk['source']}\n"
            f"Section: {chunk['method']}\n\n"
            f"{chunk['content']}"
        )

    calls_text = " ".join(
        f'{call["object"]} {call["method"]}'
        for call in chunk["calls"]
    )

    parameter_text = " ".join(
        f"{name} {parameter_type}"
        for name, parameter_type in chunk["parameter_types"].items()
    )

    assignment_text = " ".join(
        f'{assignment["left"]} {assignment["right"]}'
        for assignment in chunk["assignments"]
    )

    text = f"""
File: {chunk["source"]}
Namespace: {chunk["namespace"]}
{chunk["class_kind"].capitalize() or "Class"}: {chunk["class"]}
Method: {chunk["method"]}
Type: {chunk["type"]}

Calls:
{calls_text}

Parameter types:
{parameter_text}

Property assignments:
{assignment_text}

Code:
{chunk["content"]}
"""

    return text.strip()


# ============================================================
# 6. Metadata stored in ChromaDB
# ============================================================
# ChromaDB metadata values must be str / int / float / bool.

def build_metadata(chunk):

    return {

        "repo": chunk.get("repo", ""),

        "commit": chunk.get("commit", ""),

        "source": chunk["source"],

        "filename": chunk["filename"],

        "language": chunk["language"],

        "namespace": chunk["namespace"],

        "class": chunk["class"],

        "class_kind": chunk["class_kind"],

        "method": chunk["method"],

        "type": chunk["type"],

        "abstract": bool(chunk["abstract"]),

        "start_line": int(chunk["start_line"]),

        "end_line": int(chunk["end_line"]),

        "part": int(chunk["part"]),

        "parts": int(chunk["parts"]),

        "calls": " | ".join(
            f'{call["object"]}->{call["method"]}'
            for call in chunk["calls"]
        ),

        "parameter_types": " | ".join(
            f"{name}->{parameter_type}"
            for name, parameter_type in chunk["parameter_types"].items()
        ),

        "assignments": " | ".join(
            f'{assignment["left"]}={assignment["right"]}'
            for assignment in chunk["assignments"]
        ),

    }


# ============================================================
# 7. Collect every Chunk of a Repository
# ============================================================

def collect_chunks(repo_path, include_dirs, doc_dirs, languages=("php", "markdown"), exclude_dirs=(), repo=""):
    """
    Every chunk of one repository.

    languages selects the file types: code languages ("php", "python")
    are searched under include_dirs, "markdown" under doc_dirs.
    Returns (code_files, doc_files, chunks) - the first element used to
    be "php_files"; it now holds every code file regardless of language.
    """

    exclude_dirs = set(DEFAULT_EXCLUDE_DIRS) | set(exclude_dirs)

    chunks = []

    code_files = []

    for language in languages:

        if language == "markdown":

            continue

        chunker = CODE_CHUNKERS.get(language)

        if chunker is None:

            raise ValueError(f"No chunker for language {language!r} (known: {sorted(CODE_CHUNKERS)})")

        files = find_files(repo_path, include_dirs, LANGUAGE_PATTERNS[language], exclude_dirs)

        code_files.extend(files)

        for file in files:

            chunks.extend(chunker(
                read_source_file(file),
                file.relative_to(repo_path).as_posix(),
                file.name,
                repo,
            ))

    doc_files = []

    if "markdown" in languages:

        doc_files = find_files(repo_path, doc_dirs, LANGUAGE_PATTERNS["markdown"], exclude_dirs)

        for file in doc_files:

            chunks.extend(markdown_chunks_from_text(
                read_source_file(file),
                file.relative_to(repo_path).as_posix(),
                file.name,
                repo,
            ))

    return code_files, doc_files, chunks
