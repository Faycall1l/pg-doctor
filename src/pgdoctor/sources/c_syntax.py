"""Just enough C to read PostgreSQL's static initializer tables.

Covers: tokens (comments, string and char literals, identifiers, numbers,
operators), conditional-compilation directives (`#if`, `#ifdef`, `#ifndef`,
`#elif`, `#else`, `#endif`) and brace-initializer structure. It is not a C
parser; it only has to handle the initializer arrays it is pointed at.

Each conditional branch is represented by a condition string in C
preprocessor syntax (`defined(WIN32)`, `!(defined(USE_SSL))`), which
`evaluate_condition` evaluates against a set of defined macros. A bare
identifier in a condition is treated as "defined": the tables use `#if X`
only for feature macros that are either undefined or defined to 1.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field

__all__ = [
    "CSyntaxError",
    "Group",
    "Token",
    "conditions_by_line",
    "enclosing_conditions",
    "evaluate_condition",
    "macros_in",
    "parse_initializer",
    "render",
    "tokenize",
    "unescape",
]


class CSyntaxError(ValueError):
    def __init__(self, message: str, line_no: int) -> None:
        super().__init__(f"line {line_no}: {message}")
        self.line_no = line_no


@dataclass(frozen=True, slots=True)
class Token:
    kind: str  # "str", "char", "ident", "num", "op"
    text: str  # source text; for "str", the decoded value
    line: int


@dataclass(slots=True)
class Group:
    """A `{ ... }` initializer: comma-separated fields of tokens and nested groups."""

    fields: list[list[Token | Group]] = field(default_factory=list)
    line_start: int = 0
    line_end: int = 0


_TOKEN_RE = re.compile(
    r"""
    (?P<ws>\s+)
  | (?P<line_comment>//[^\n]*)
  | (?P<block_comment>/\*.*?\*/)
  | (?P<str>"(?:\\.|[^"\\\n])*")
  | (?P<char>'(?:\\.|[^'\\\n])+')
  | (?P<num>(?:0[xX][0-9a-fA-F]+|\d+\.?\d*(?:[eE][+-]?\d+)?|\.\d+(?:[eE][+-]?\d+)?)[uUlLfF]*)
  | (?P<ident>[A-Za-z_]\w*)
  | (?P<op>->|<<|>>|&&|\|\||==|!=|<=|>=|[-+*/%&|^!~<>=?:;,.()\[\]{}])
    """,
    re.VERBOSE | re.DOTALL,
)

_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "0": "\0"}


def unescape(body: str) -> str:
    """Decode the escapes of a C string literal's body (the text between the quotes)."""
    return re.sub(r"\\(.)", lambda m: _ESCAPES.get(m[1], m[1]), body)


def _decode_string(literal: str) -> str:
    return unescape(literal[1:-1])


def tokenize(text: str, first_line: int = 1) -> list[Token]:
    """Tokenize C source. Preprocessor lines must already be removed or blanked."""
    tokens: list[Token] = []
    pos, line = 0, first_line
    while pos < len(text):
        m = _TOKEN_RE.match(text, pos)
        if m is None:
            raise CSyntaxError(f"unexpected character {text[pos]!r}", line)
        kind = m.lastgroup
        assert kind is not None
        chunk = m.group()
        if kind == "str":
            tokens.append(Token("str", _decode_string(chunk), line))
        elif kind not in ("ws", "line_comment", "block_comment"):
            tokens.append(Token(kind, chunk, line))
        line += chunk.count("\n")
        pos = m.end()
    return tokens


def _directive(line: str) -> tuple[str, str] | None:
    m = re.match(r"^\s*#\s*(\w+)\s*(.*?)\s*(?:/\*.*\*/\s*)?$", line)
    return (m[1], m[2]) if m else None


def conditions_by_line(lines: Sequence[str]) -> list[tuple[str, ...] | None]:
    """For each line, the stack of branch conditions in effect; None for directive lines.

    Only conditional directives open or close branches; other directives
    (`#define`, `#include`) are reported as None and otherwise ignored.
    """
    stacks = enclosing_conditions(lines)
    directives = _directive_lines(lines)
    return [None if d else stack for stack, d in zip(stacks, directives, strict=True)]


def enclosing_conditions(lines: Sequence[str]) -> list[tuple[str, ...]]:
    """For each line, directive lines included, the branch conditions it is under.

    A conditional directive is reported under the conditions that enclose it,
    not the branch it opens; a `#define` under those of its branch.
    """
    # Each frame: (conditions of earlier branches, condition of the current branch).
    frames: list[tuple[list[str], str]] = []
    out: list[tuple[str, ...]] = []
    continued = False
    for no, text in enumerate(lines, start=1):
        if continued:  # continuation of a multi-line directive
            continued = text.rstrip().endswith("\\")
            out.append(tuple(cond for _, cond in frames))
            continue
        d = _directive(text)
        if d is not None:
            continued = text.rstrip().endswith("\\")
        name, arg = d if d is not None else ("", "")
        if name in ("elif", "else", "endif"):
            if not frames:
                raise CSyntaxError(f"#{name} without #if", no)
            earlier, current = frames.pop()
            out.append(tuple(cond for _, cond in frames))
            if name != "endif":
                earlier = [*earlier, current]
                negated = " && ".join(f"!({c})" for c in earlier)
                frames.append((earlier, negated if name == "else" else f"{negated} && ({arg})"))
            continue
        out.append(tuple(cond for _, cond in frames))
        if name == "ifdef":
            frames.append(([], f"defined({arg})"))
        elif name == "ifndef":
            frames.append(([], f"!defined({arg})"))
        elif name == "if":
            frames.append(([], arg))
    if frames:
        raise CSyntaxError("unterminated #if", len(lines))
    return out


def _directive_lines(lines: Sequence[str]) -> list[bool]:
    out: list[bool] = []
    continued = False
    for text in lines:
        if continued:
            continued = text.rstrip().endswith("\\")
            out.append(True)
            continue
        is_directive = _directive(text) is not None
        continued = is_directive and text.rstrip().endswith("\\")
        out.append(is_directive)
    return out


def macros_in(conditions: Iterable[str]) -> set[str]:
    names: set[str] = set()
    for cond in conditions:
        names.update(t.text for t in tokenize(cond) if t.kind == "ident" and t.text != "defined")
    return names


def evaluate_condition(condition: str, defined: set[str]) -> bool:
    tokens = tokenize(condition)
    pos = 0

    def peek() -> str | None:
        return tokens[pos].text if pos < len(tokens) else None

    def take(expected: str | None = None) -> Token:
        nonlocal pos
        if pos >= len(tokens) or (expected is not None and tokens[pos].text != expected):
            raise CSyntaxError(f"cannot evaluate condition {condition!r}", 0)
        pos += 1
        return tokens[pos - 1]

    def disjunction() -> bool:
        value = conjunction()
        while peek() == "||":
            take()
            value = conjunction() or value
        return value

    def conjunction() -> bool:
        value = unary()
        while peek() == "&&":
            take()
            value = unary() and value
        return value

    def unary() -> bool:
        if peek() == "!":
            take()
            return not unary()
        if peek() == "(":
            take()
            value = disjunction()
            take(")")
            return value
        tok = take()
        if tok.text == "defined":
            if peek() == "(":
                take()
                name = take().text
                take(")")
            else:
                name = take().text
            return name in defined
        if tok.kind == "num":
            return int(tok.text.rstrip("uUlL"), 0) != 0
        if tok.kind == "ident":
            return tok.text in defined
        raise CSyntaxError(f"cannot evaluate condition {condition!r}", tok.line)

    result = disjunction()
    if pos != len(tokens):
        raise CSyntaxError(f"trailing tokens in condition {condition!r}", 0)
    return result


def parse_initializer(tokens: Sequence[Token], start: int) -> tuple[Group, int]:
    """Parse the `{ ... }` starting at `tokens[start]`; return it and the index after it."""
    if start >= len(tokens) or tokens[start].text != "{":
        line = tokens[start].line if start < len(tokens) else 0
        raise CSyntaxError("expected '{'", line)
    group = Group(line_start=tokens[start].line)
    current: list[Token | Group] = []
    parens = 0  # commas inside parentheses, as in Min(a, b), do not separate fields
    i = start + 1
    while i < len(tokens):
        tok = tokens[i]
        if tok.text == "(":
            parens += 1
        elif tok.text == ")":
            parens -= 1
        if tok.text == "{":
            inner, i = parse_initializer(tokens, i)
            current.append(inner)
            continue
        if tok.text == "}":
            if current:
                group.fields.append(current)
            group.line_end = tok.line
            return group, i + 1
        if tok.text == "," and parens == 0:
            group.fields.append(current)
            current = []
        else:
            current.append(tok)
        i += 1
    raise CSyntaxError("unterminated '{'", group.line_start)


def render(items: Sequence[Token | Group]) -> str:
    """Canonical source text of a field: adjacent string literals merged, single spaces."""
    parts: list[str] = []
    pending: list[str] = []
    glue = False  # previous token was a unary sign: attach the next token to it
    prev: Token | None = None
    for item in items:
        if isinstance(item, Group):
            raise CSyntaxError("a nested initializer is not an expression", item.line_start)
        if item.kind == "str":
            pending.append(item.text)
            prev = item
            continue
        if pending:
            parts.append(_quote("".join(pending)))
            pending = []
        if glue:
            parts[-1] += item.text
        else:
            parts.append(item.text)
        unary = item.text in "-+" and (prev is None or (prev.kind == "op" and prev.text != ")"))
        glue = item.kind == "op" and unary
        prev = item
    if pending:
        parts.append(_quote("".join(pending)))
    return " ".join(parts)


def _quote(value: str) -> str:
    return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
