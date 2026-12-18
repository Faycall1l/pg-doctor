"""Compare graph values (C expressions from the source) with pg_settings text.

The graph stores compiled-in defaults as the C expression written in the
source (`0.9`, `true`, `"pg_catalog.simple"`, `64 * 1024`, `WAL_LEVEL_REPLICA`);
the server reports the resolved value as text (`0.9`, `on`, `pg_catalog.simple`,
`65536`, `replica`). Literals and arithmetic on numbers are compared after
normalisation; anything naming a C symbol is not comparable here, since its
value is defined elsewhere (ADR-0004, ADR-0006).
"""

from __future__ import annotations

import ast
import operator
import re
from collections.abc import Callable, Mapping, Sequence

__all__ = ["CONTEXTS", "bind", "matches_build", "matching_condition", "normalize", "same_value"]

# Graph context concepts (guc.h GucContext) and the names pg_settings uses.
CONTEXTS = {
    "PGC_INTERNAL": "internal",
    "PGC_POSTMASTER": "postmaster",
    "PGC_SIGHUP": "sighup",
    "PGC_SU_BACKEND": "superuser-backend",
    "PGC_BACKEND": "backend",
    "PGC_SUSET": "superuser",
    "PGC_USERSET": "user",
}

_BOOLEANS = {"true": "on", "false": "off", "on": "on", "off": "off"}
_STRING = re.compile(r'^"((?:[^"\\]|\\.)*)"$')
_OPERATORS: dict[type[ast.operator], Callable[[float, float], float]] = {
    ast.Add: operator.add,
    ast.Sub: operator.sub,
    ast.Mult: operator.mul,
    ast.Div: operator.truediv,
}


def normalize(expr: str | None) -> str | float | None:
    """A comparable form of a graph value or a pg_settings value.

    Returns "on"/"off" for booleans, a float for numbers and number arithmetic,
    the unescaped text for C string literals, the empty string for a NULL
    pointer (pg_settings shows it as SQL NULL, which psql exports as empty), and
    None for anything else (C symbols, function calls, unparsable text).
    """
    if expr is None:
        return None
    text = expr.strip()
    if text == "NULL":
        return ""
    if text.lower() in _BOOLEANS:
        return _BOOLEANS[text.lower()]
    string = _STRING.match(text)
    if string:
        return re.sub(r"\\(.)", r"\1", string.group(1))
    return _number(text)


def same_value(graph: str | None, server: str | None) -> bool | None:
    """Whether a graph value and a server value agree; None if not comparable.

    A server value is plain text, so a non-numeric, non-boolean server value is
    compared with C string literals of the graph only.
    """
    g = normalize(graph)
    if g is None:
        return None
    if isinstance(g, float):
        s = _number(server or "")
        return None if s is None else abs(g - s) <= 1e-9 * max(1.0, abs(g))
    if g in ("on", "off") and graph is not None and graph.strip().lower() in _BOOLEANS:
        return _BOOLEANS.get((server or "").strip().lower()) == g
    # psql writes SQL NULL and the empty string alike in CSV.
    return g == (server or "")


def bind(text: str | None, constants: Mapping[str, str]) -> str | None:
    """`text` with build constants replaced by the server's values."""
    if text is None or not constants:
        return text
    pattern = r"\b(" + "|".join(map(re.escape, constants)) + r")\b"
    return re.sub(pattern, lambda m: constants[m[1]], text)


def matching_condition(alternatives: Sequence[tuple[str, str]], server: str | None) -> str | None:
    """The build condition whose value the server reports, if exactly one has it."""
    found = {c for c, v in alternatives if same_value(v, server) is True}
    return found.pop() if len(found) == 1 else None


def matches_build(alternatives: Sequence[tuple[str, str]], server: str | None) -> bool | None:
    """Whether some build's value is the server's: None if any is not comparable
    and none matches."""
    results = [same_value(v, server) for _, v in alternatives]
    if True in results:
        return True
    if not results or None in results:
        return None
    return False


def _number(text: str) -> float | None:
    text = text.rstrip("LlUuFf") if _plain_number(text) else text
    # C reads a leading zero as octal (data_directory_mode 0700); Python wants 0o.
    text = _OCTAL.sub(r"0o\1", text)
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError:
        return None
    return _evaluate(tree.body)


_OCTAL = re.compile(r"(?<![\w.])0([0-7]+)\b(?!\.)")


def _plain_number(text: str) -> bool:
    return re.fullmatch(r"-?\d+(\.\d+)?[LlUuFf]*", text) is not None


def _evaluate(node: ast.expr) -> float | None:
    if isinstance(node, ast.Constant) and isinstance(node.value, int | float):
        return float(node.value)
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        inner = _evaluate(node.operand)
        return None if inner is None else -inner
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        left, right = _evaluate(node.left), _evaluate(node.right)
        if left is None or right is None or (isinstance(node.op, ast.Div) and right == 0):
            return None
        return _OPERATORS[type(node.op)](left, right)
    return None
