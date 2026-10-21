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

    names = [(u["class"], u["method"], u["type"]) for u in units]

    assert names == [
        ("Repository", "__init__", "method"),
        ("Repository", "get", "method"),
        ("Repository", "load", "method"),
        ("Repository", "ping", "method"),
        (None, "helper", "function"),
        (None, "declared_only", "function"),
    ]

    assert all(u["class_kind"] == ("class" if u["class"] else None) for u in units)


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
    assert units[0]["end_line"] == 5
    assert {"object": "", "method": "load"} in units[0]["calls"]
    assert units[0]["assignments"][0]["left"] == "SETTINGS"


def test_empty_and_broken_code_do_not_crash():
    assert extract_python_units("") == []
    assert extract_python_units("   \n") == []

    # tree-sitter is error tolerant: unparsable lines do not stop extraction
    units = extract_python_units("def ok():\n    return 1\n\ndef broken(:\n")
    assert any(u["method"] == "ok" for u in units)
