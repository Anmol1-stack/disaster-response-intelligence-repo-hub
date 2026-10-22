from py_extractor import extract_python_units


SAMPLE = '''"""Module docstring."""
import os
from abc import ABC, abstractmethod


class Repository(ABC):
    """Loads entities."""

    def __init__(self, client: Client, name="posts"):
        self.client = client
        self.name = name

    @abstractmethod
    def get(self, entity_id: int) -> dict:
        """Return one entity."""

    def load(self, entity_id: int):
        entity = self.client.fetch(self.name, entity_id)
        if not entity:
            raise NotFoundError(entity_id)
        return entity

    @staticmethod
    async def ping(host: str = "localhost"):
        return await probe(host)


def helper(x, *args, **kwargs):
    def inner(y):
        return y * 2
    return os.path.join(x, inner(x))


def declared_only():
    ...
'''


def test_methods_and_functions_are_split():
    units = extract_python_units(SAMPLE)

    names = [(u["class"], u["method"], u["type"]) for u in units if u["type"] in ("method", "function")]

    assert names == [
        ("Repository", "__init__", "method"),
        ("Repository", "get", "method"),
        ("Repository", "load", "method"),
        ("Repository", "ping", "method"),
        (None, "helper", "function"),
        (None, "declared_only", "function"),
    ]

    assert all(u["class_kind"] == ("class" if u["class"] else None) for u in units)

    # Every unit in source order: module docstring + imports, the class
    # header with its docstring, the methods, the functions
    assert [(u["type"], u["start_line"]) for u in units] == [
        ("module", 1), ("class", 6), ("method", 9), ("method", 13), ("method", 17),
        ("method", 23), ("function", 28), ("function", 34),
    ]


def test_closures_stay_inside_their_function():
    units = extract_python_units(SAMPLE)

    helper = next(u for u in units if u["method"] == "helper")

    assert "def inner(y):" in helper["content"]
    assert not any(u["method"] == "inner" for u in units)


def test_decorators_are_part_of_the_unit_and_lines_are_right():
    units = extract_python_units(SAMPLE)

    ping = next(u for u in units if u["method"] == "ping")

    assert ping["content"].startswith("@staticmethod")
    assert SAMPLE.split("\n")[ping["start_line"] - 1].strip() == "@staticmethod"
    assert SAMPLE.split("\n")[ping["end_line"] - 1].strip() == "return await probe(host)"


def test_abstract_detection():
    units = {u["method"]: u for u in extract_python_units(SAMPLE)}

    assert units["get"]["abstract"] is True          # @abstractmethod, docstring only
    assert units["declared_only"]["abstract"] is True  # body is "..."
    assert units["load"]["abstract"] is False
    assert units["__init__"]["abstract"] is False


def test_calls_parameter_types_and_assignments():
    units = {u["method"]: u for u in extract_python_units(SAMPLE)}

    load = units["load"]

    assert {"object": "self.client", "method": "fetch"} in load["calls"]
    assert {"object": "", "method": "NotFoundError"} in load["calls"]
    assert load["parameter_types"] == {"entity_id": "int"}

    init = units["__init__"]

    assert init["parameter_types"] == {"client": "Client"}
    assert {"left": "self.client", "right": "client"} in init["assignments"]

    assert units["ping"]["parameter_types"] == {"host": "str"}


def test_file_without_functions_becomes_one_file_unit():
    code = "import os\n\nSETTINGS = {'debug': True}\nload(SETTINGS)\n"

    units = extract_python_units(code)

    assert len(units) == 1
    assert units[0]["type"] == "file"
    assert units[0]["method"] is None
    assert units[0]["start_line"] == 1
    # 4 lines: the final newline ends line 4, it does not open a line 5
    # (count("\n") + 1 said 5 before 2026-10-22)
    assert units[0]["end_line"] == 4
    assert {"object": "", "method": "load"} in units[0]["calls"]
    assert units[0]["assignments"][0]["left"] == "SETTINGS"


def test_empty_and_broken_code_do_not_crash():
    assert extract_python_units("") == []
    assert extract_python_units("   \n") == []

    # tree-sitter is error tolerant: unparsable lines do not stop extraction
    units = extract_python_units("def ok():\n    return 1\n\ndef broken(:\n")
    assert any(u["method"] == "ok" for u in units)


# ---- module-level code and class bodies (2026-10-22) ------------------------

MODULE = '''#!/usr/bin/env python
"""Settings and helpers."""
import os  # stdlib only

# Where the index lives
CHROMA_PATH = os.environ.get("CHROMA_PATH", "chroma_db")


# ============================================================
# 1. Helpers
# ============================================================

def helper():
    return CHROMA_PATH


# ============================================================
# 2. Constants
# ============================================================

REPOS = {
    "ushahidi": {"path": "ushahidi"},
}
DEFAULT_REPO = os.environ.get("DEFAULT_REPO", "ushahidi")


@dataclass(frozen=True)
class Settings:
    """Typed view of the settings."""

    repo: str = DEFAULT_REPO
    candidates: int = 30

    def describe(self):
        return f"{self.repo}/{self.candidates}"

    ALIASES = ("a", "b")


class NotReady(RuntimeError):
    pass


if __name__ == "__main__":
    def run():
        return helper()
    run()
'''


def lines_of(code, unit):
    """The source lines a unit claims to cover (its first line from the unit's first column)."""
    lines = code.split("\n")[unit["start_line"] - 1:unit["end_line"]]
    return "\n".join([lines[0].lstrip()] + lines[1:])


def test_module_level_statements_become_module_units_with_exact_lines():
    units = extract_python_units(MODULE)
    modules = [u for u in units if u["type"] == "module"]

    assert [(u["start_line"], u["end_line"]) for u in modules] == [(1, 6), (17, 24), (44, 47)]
    for unit in units:
        assert unit["content"] == lines_of(MODULE, unit), unit["type"]

    head, constants, main = modules
    # Leading and same-line comments stay; the section banner after the
    # last statement introduces the next function and is left out
    assert head["content"].startswith("#!/usr/bin/env python") and "# stdlib only" in head["content"]
    assert "# Where the index lives" in head["content"] and "1. Helpers" not in head["content"]
    assert all(u["method"] is None and u["class"] is None and u["abstract"] is False for u in modules)
    # The banner in front of REPOS introduces it, so it is part of that run
    assert constants["content"].startswith("# ====") and "2. Constants" in constants["content"]
    assert "REPOS = {" in constants["content"] and constants["end_line"] == 24
    assert [a["left"] for a in constants["assignments"]] == ["REPOS", "DEFAULT_REPO"]
    assert {"object": "os.environ", "method": "get"} in constants["calls"]
    # The main guard is module code; the function inside it is a unit too
    assert main["content"].startswith('if __name__ == "__main__":') and "run()" in main["content"]
    assert any(u["type"] == "function" and u["method"] == "run" for u in units)


def test_class_bodies_outside_methods_become_class_units():
    units = extract_python_units(MODULE)
    classes = [u for u in units if u["type"] == "class"]

    assert [(u["class"], u["start_line"], u["end_line"]) for u in classes] == [
        ("Settings", 27, 32),              # decorator + header + docstring + fields
        ("Settings", 37, 37),              # attribute after the methods
        ("NotReady", 40, 41),              # no methods: the whole class
    ]
    header, late, exception = classes
    assert header["content"].startswith("@dataclass(frozen=True)\nclass Settings:")
    assert "candidates: int = 30" in header["content"] and "def describe" not in header["content"]
    assert {"object": "", "method": "dataclass"} in header["calls"]
    assert [a["left"] for a in header["assignments"]] == ["repo", "candidates"]
    assert late["content"] == 'ALIASES = ("a", "b")'
    assert exception["content"] == "class NotReady(RuntimeError):\n    pass"
    assert all(u["class_kind"] == "class" and u["method"] is None and u["abstract"] is False for u in classes)
    # The method still belongs to its class
    assert [(u["class"], u["method"]) for u in units if u["type"] == "method"] == [("Settings", "describe")]


def test_comment_only_run_between_definitions_is_no_unit():
    code = "def a():\n    pass\n\n# ====\n# 2. Banner\n# ====\n\ndef b():\n    pass\n"

    units = extract_python_units(code)

    assert [(u["type"], u["method"]) for u in units] == [("function", "a"), ("function", "b")]


def test_class_with_only_methods_has_no_header_unit():
    code = "class Retriever:\n\n    def search(self):\n        return []\n"

    units = extract_python_units(code)

    assert [(u["type"], u["class"], u["method"]) for u in units] == [("method", "Retriever", "search")]


def test_module_unit_values_are_shortened_and_calls_unique():
    template = "TEMPLATE = \"\"\"\n" + "\n".join(f"line {i} of a long prompt" for i in range(40)) + "\n\"\"\"\n"
    code = (
        "import os\n"
        "A = os.environ.get('A', '1')\n"
        "B = os.environ.get('B', '2')\n"
        + template
        + "LONG = '" + "x" * 200 + "'\n"
        "\n\ndef f():\n    return A\n"
    )

    module = next(u for u in extract_python_units(code) if u["type"] == "module")

    assert module["calls"] == [{"object": "os.environ", "method": "get"}]
    values = {a["left"]: a["right"] for a in module["assignments"]}
    assert values["TEMPLATE"] == '""" ...'                     # first line only, the rest is in the code
    assert values["LONG"].endswith(" ...") and len(values["LONG"]) <= 84
    assert values["A"] == "os.environ.get('A', '1')"
    assert "line 39 of a long prompt" in module["content"]      # the code itself is complete


def test_abstract_detection_branches():
    code = (
        "def only_pass():\n    pass\n\n"
        "def only_ellipsis():\n    ...\n\n"
        "def not_implemented():\n    raise NotImplementedError\n\n"
        "def not_implemented_call(x):\n    \"\"\"Subclasses decide.\"\"\"\n    raise NotImplementedError(f'{x}')\n\n"
        "def docstring_only():\n    \"\"\"Nothing else.\"\"\"\n\n"
        "def comment_and_pass():\n    # to do\n    pass\n\n"
        "def other_error():\n    raise ValueError('no')\n\n"
        "def pass_then_work():\n    pass\n    return 1\n\n"
        "def one_liner(): return 2\n\n"
        "class Base(ABC):\n"
        "    @abstractmethod\n    def run(self):\n        return 1\n"
    )

    abstract = {u["method"]: u["abstract"] for u in extract_python_units(code) if u["method"]}

    assert abstract == {
        "only_pass": True, "only_ellipsis": True, "not_implemented": True, "not_implemented_call": True,
        "docstring_only": True, "comment_and_pass": True, "other_error": False, "pass_then_work": False,
        "one_liner": False, "run": True,
    }


def test_end_lines_do_not_count_the_final_newline():
    for code in ("A = 1\nB = 2\nC = 3\n", "A = 1\nB = 2\nC = 3", "A = 1\r\nB = 2\r\nC = 3\r\n"):
        unit = extract_python_units(code)[0]
        assert (unit["start_line"], unit["end_line"]) == (1, 3), repr(code)

    # A form feed is no line break for tree-sitter, GitHub or the counter
    unit = extract_python_units("A = 1\n\x0c\nB = 2\n")[0]
    assert unit["end_line"] == 3


def test_comment_only_file_is_still_one_file_unit():
    units = extract_python_units("# nothing but a note\n")

    assert [(u["type"], u["start_line"], u["end_line"]) for u in units] == [("file", 1, 1)]
