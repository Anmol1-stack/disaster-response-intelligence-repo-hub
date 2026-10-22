"""
Python counterpart of php_extractor.py (tree-sitter-python).

Produces the same unit shape, so chunking.py / ingestion.py can index a
Python repository (for example this project itself) next to Ushahidi's
PHP code:

    namespace, class, class_kind, method, type, abstract,
    start_line, end_line, content, calls, parameter_types, assignments

Unit types: "function" / "method" (one per definition), "class" (the
part of a class body outside its methods: header, docstring, class
attributes; or the whole class when it has no methods), "module" (runs
of top-level statements between the definitions: imports, constants,
settings, `if __name__ == "__main__"`) and "file" (the whole file, when
it defines no function and no class at all).
"""

from tree_sitter import Language, Parser
import tree_sitter_python


parser = Parser(
    Language(tree_sitter_python.language())
)


def node_text(node, code_bytes):

    return code_bytes[
        node.start_byte:
        node.end_byte
    ].decode("utf-8", errors="ignore")


# ============================================================
# Extract Calls
# ============================================================

def extract_calls(node, code_bytes):
    """
    Every call inside the node: `self.repo.get(x)` -> object "self.repo",
    method "get"; a plain `helper(x)` -> object "", method "helper".
    """

    calls = []

    def visit(current):

        if current.type == "call":

            function_node = current.child_by_field_name("function")

            if function_node is not None and function_node.type == "attribute":

                object_node = function_node.child_by_field_name("object")
                name_node = function_node.child_by_field_name("attribute")

                calls.append({
                    "object": node_text(object_node, code_bytes) if object_node else "",
                    "method": node_text(name_node, code_bytes) if name_node else "",
                })

            elif function_node is not None:

                calls.append({
                    "object": "",
                    "method": node_text(function_node, code_bytes),
                })

        for child in current.children:

            visit(child)

    visit(node)

    return calls


# ============================================================
# Extract Parameter Types
# ============================================================

def extract_parameter_types(node, code_bytes):
    """Type annotations of the parameters: {"entity": "Entity", ...}."""

    parameters = {}

    parameters_node = node.child_by_field_name("parameters")

    if parameters_node is None:

        return parameters

    for parameter in parameters_node.children:

        if parameter.type in ("typed_parameter", "typed_default_parameter"):

            type_node = parameter.child_by_field_name("type")

            # typed_parameter has no "name" field: the identifier is its first child
            name_node = parameter.child_by_field_name("name") or next(
                (child for child in parameter.children if child.type == "identifier"),
                None,
            )

            if type_node is not None and name_node is not None:

                parameters[node_text(name_node, code_bytes)] = node_text(type_node, code_bytes)

    return parameters


# ============================================================
# Extract Assignments
# ============================================================

def extract_assignments(node, code_bytes):

    assignments = []

    def visit(current):

        if current.type == "assignment":

            left_node = current.child_by_field_name("left")
            right_node = current.child_by_field_name("right")

            assignments.append({
                "left": node_text(left_node, code_bytes) if left_node else "",
                "right": node_text(right_node, code_bytes) if right_node else "",
            })

        for child in current.children:

            visit(child)

    visit(node)

    return assignments


# ============================================================
# Abstract-ness
# ============================================================

def is_abstract(definition_node, decorators, code_bytes):
    """
    A function counts as abstract (declaration only) when it is marked
    @abstractmethod or its body is just `pass`, `...` or
    `raise NotImplementedError`.
    """

    if any("abstractmethod" in decorator for decorator in decorators):

        return True

    body = definition_node.child_by_field_name("body")

    if body is None:

        return True

    statements = [
        child for child in body.children
        if child.type not in ("comment",)
    ]

    # Skip a leading docstring
    if statements and statements[0].type == "expression_statement":

        first = statements[0]

        if first.children and first.children[0].type == "string":

            statements = statements[1:]

    if not statements:

        return True

    if len(statements) != 1:

        return False

    only = statements[0]

    if only.type == "pass_statement":

        return True

    if only.type == "expression_statement" and node_text(only, code_bytes).strip() == "...":

        return True

    if only.type == "raise_statement" and "NotImplementedError" in node_text(only, code_bytes):

        return True

    return False


# ============================================================
# Build one unit
# ============================================================

def build_unit(definition_node, span_node, decorators, code_bytes, current_class, unit_type):

    name_node = definition_node.child_by_field_name("name")

    return {

        "namespace": None,

        "class": current_class,

        "class_kind": "class" if current_class else None,

        "method": node_text(name_node, code_bytes),

        "type": unit_type,

        "abstract": is_abstract(definition_node, decorators, code_bytes),

        "start_line": span_node.start_point[0] + 1,

        "end_line": span_node.end_point[0] + 1,

        "content": node_text(span_node, code_bytes),

        "calls": extract_calls(definition_node, code_bytes),

        "parameter_types": extract_parameter_types(definition_node, code_bytes),

        "assignments": extract_assignments(definition_node, code_bytes),

    }


# ============================================================
# Code outside functions: module and class-body statements
# ============================================================
#
# Added 2026-10-22 after a review of this project's own index: only
# functions and methods became units, so everything else in a file that
# had at least one function was in no chunk at all (prompts.py: 261 of
# 297 lines, config.py: REPOS / RERANK_TOP_K / DEFAULT_REPO unsearchable).

DEFINITION_TYPES = ("function_definition", "class_definition")

# Module-level values can be whole prompt templates or config dicts. The
# value is already in the chunk's code; repeating all of it in the
# "assignments" metadata (and the embedding text built from it) would push
# the code itself past BGE's 512-token window, so only its start is kept.
MAX_VALUE_CHARS = 80


def line_count(text):
    """
    Lines in `text` the way editors, GitHub and tree-sitter number them:
    a final newline ends the last line instead of opening an empty one
    ("a\\nb\\n" has 2 lines, the old `count("\\n") + 1` said 3). Only "\\n"
    breaks a line: str.splitlines() would also break on form feeds and
    other separators and shift the numbers against tree-sitter's.
    """

    if not text:

        return 0

    return text.count("\n") + (0 if text.endswith("\n") else 1)


def is_definition(node):
    """True for a (possibly decorated) function or class definition."""

    if node.type == "decorated_definition":

        node = node.child_by_field_name("definition")

    return node is not None and node.type in DEFINITION_TYPES


def statement_runs(children):
    """
    Maximal runs of consecutive nodes in `children` (a module's or a class
    body's) that are no function/class definition, as node lists.

    A run keeps the comments in front of and between its statements (they
    explain them) and same-line trailing comments, but not comments on
    the lines after its last statement: those introduce the next
    definition (section banners, "# Load secrets ..."). A run made of
    comments only is no unit.
    """

    runs, current = [], []

    for child in children:

        if is_definition(child):

            runs.append(current)

            current = []

        elif child.is_named:

            current.append(child)

    runs.append(current)

    kept = []

    for run in runs:

        statements = [node for node in run if node.type != "comment"]

        if not statements:

            continue

        last_row = statements[-1].end_point[0]

        while run[-1].type == "comment" and run[-1].start_point[0] > last_row:

            run = run[:-1]

        kept.append(run)

    return kept


def unique(items):
    """Dicts in first-seen order without repeats (a module calls os.environ.get twenty times)."""

    seen, out = set(), []

    for item in items:

        key = tuple(sorted(item.items()))

        if key not in seen:

            seen.add(key)

            out.append(item)

    return out


def short_value(text):
    """First line of an assigned value, at most MAX_VALUE_CHARS characters ("..." when cut)."""

    text = (text or "").strip()

    first = text.split("\n", 1)[0]

    if len(first) > MAX_VALUE_CHARS:

        return first[:MAX_VALUE_CHARS].rstrip() + " ..."

    return first + (" ..." if "\n" in text else "")


def block_calls_and_assignments(nodes, code_bytes):
    """Calls and assignments of statement-level code, without repeats and with shortened values."""

    calls = unique(call for node in nodes for call in extract_calls(node, code_bytes))

    assignments = unique(
        {"left": assignment["left"], "right": short_value(assignment["right"])}
        for node in nodes
        for assignment in extract_assignments(node, code_bytes)
    )

    return calls, assignments


def build_block_unit(nodes, code_bytes, unit_type, class_name=None, start_node=None):
    """
    One "module" or "class" unit covering nodes[0] (or start_node, e.g. a
    class header) to nodes[-1]: a contiguous slice of the file, so the
    line numbers are the real ones.
    """

    first = start_node or nodes[0]

    last = nodes[-1]

    calls, assignments = block_calls_and_assignments(nodes, code_bytes)

    return {
        "namespace": None,
        "class": class_name,
        "class_kind": "class" if class_name else None,
        "method": None,
        "type": unit_type,
        "abstract": False,
        "start_line": first.start_point[0] + 1,
        "end_line": last.end_point[0] + 1,
        "content": code_bytes[first.start_byte:last.end_byte].decode("utf-8", errors="ignore"),
        "calls": calls,
        "parameter_types": {},
        "assignments": assignments,
    }


def class_units(definition, span, class_name, code_bytes):
    """
    "class" units of one class: the whole class when its body defines no
    method (exceptions, dataclasses, enums, constant holders), otherwise
    each run of body statements outside the methods; the run that opens
    the body starts at the class header (decorators, bases), so the
    header, the docstring and the class attributes form one unit.
    """

    body = definition.child_by_field_name("body")

    children = list(body.children) if body is not None else []

    decorators = [child for child in span.children if child.type == "decorator"] if span is not definition else []

    if not any(is_definition(child) for child in children):

        return [build_block_unit([span], code_bytes, "class", class_name)]

    first_definition = next(child for child in children if is_definition(child))

    units = []

    for run in statement_runs(children):

        opens_body = run[0].start_byte < first_definition.start_byte

        units.append(build_block_unit(
            decorators + run if opens_body else run, code_bytes, "class", class_name,
            start_node=span if opens_body else None,
        ))

    return units


# ============================================================
# Extract Python Code Units
# ============================================================

def extract_python_units(code):
    """
    Split a Python file into units, in source order (see the module
    docstring for the types).

    Nested functions (closures) and classes defined inside a function
    stay inside their enclosing function. Files without any function or
    class (an __init__.py that only imports, a settings module) become a
    single "file" unit, like PHP files without methods.
    """

    code_bytes = code.encode("utf-8")

    tree = parser.parse(code_bytes)

    units = []

    def unwrap(node):
        """(definition, span, decorator texts) for a possibly decorated definition."""

        if node.type == "decorated_definition":

            definition = node.child_by_field_name("definition")

            decorators = [
                node_text(child, code_bytes)
                for child in node.children
                if child.type == "decorator"
            ]

            return definition, node, decorators

        return node, node, []

    def visit(node, current_class=None):

        definition, span, decorators = unwrap(node)

        if definition is None:

            return

        if definition.type == "class_definition":

            name_node = definition.child_by_field_name("name")

            class_name = node_text(name_node, code_bytes) if name_node else current_class

            units.extend(class_units(definition, span, class_name, code_bytes))

            body = definition.child_by_field_name("body")

            if body is not None:

                for child in body.children:

                    visit(child, class_name)

            return

        if definition.type == "function_definition":

            if definition.child_by_field_name("name") is not None:

                units.append(build_unit(
                    definition, span, decorators, code_bytes, current_class,
                    "method" if current_class else "function",
                ))

            # Closures are part of their enclosing function: no recursion
            return

        for child in node.children:

            visit(child, current_class)

    visit(tree.root_node)

    # --------------------------------------------------------
    # Fallback: whole file (no function, no class at all)
    # --------------------------------------------------------

    if not units:

        if code.strip():

            calls, assignments = block_calls_and_assignments([tree.root_node], code_bytes)

            units.append({
                "namespace": None,
                "class": None,
                "class_kind": None,
                "method": None,
                "type": "file",
                "abstract": False,
                "start_line": 1,
                "end_line": line_count(code),
                "content": code,
                "calls": calls,
                "parameter_types": {},
                "assignments": assignments,
            })

        return units

    # --------------------------------------------------------
    # Module-level code between the definitions
    # --------------------------------------------------------
    # A compound statement that contains a definition (a function inside
    # `if __name__ == "__main__":` or a try/except import fallback) is part
    # of its run as a whole; the nested function is also a unit of its own

    units.extend(
        build_block_unit(run, code_bytes, "module")
        for run in statement_runs(tree.root_node.children)
    )

    units.sort(key=lambda unit: unit["start_line"])

    return units
