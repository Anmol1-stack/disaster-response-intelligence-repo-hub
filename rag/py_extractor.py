"""
Python counterpart of php_extractor.py (tree-sitter-python).

Produces the same unit shape, so chunking.py / ingestion.py can index a
Python repository (for example this project itself) next to Ushahidi's
PHP code:

    namespace, class, class_kind, method, type, abstract,
    start_line, end_line, content, calls, parameter_types, assignments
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
# Extract Python Code Units
# ============================================================

def extract_python_units(code):
    """
    Split a Python file into functions and methods.

    Nested functions (closures) stay inside their enclosing function.
    Files without any function (for example an __init__.py that only
    imports, or a settings module) become a single "file" unit so they
    are still searchable.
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
    # Fallback: whole file (no functions at all)
    # --------------------------------------------------------

    if not units and code.strip():

        units.append({
            "namespace": None,
            "class": None,
            "class_kind": None,
            "method": None,
            "type": "file",
            "abstract": False,
            "start_line": 1,
            "end_line": code.count("\n") + 1,
            "content": code,
            "calls": extract_calls(tree.root_node, code_bytes),
            "parameter_types": {},
            "assignments": extract_assignments(tree.root_node, code_bytes),
        })

    return units
