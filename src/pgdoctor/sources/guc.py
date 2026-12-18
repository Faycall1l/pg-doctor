"""Configuration parameters (GUCs) from their definition tables.

Three source formats over the supported range:

- `src/backend/utils/misc/guc.c` (up to 15) and `guc_tables.c` (16-18): C arrays
  `ConfigureNamesBool[]`, `...Int[]`, `...Real[]`, `...String[]`, `...Enum[]`.
- `src/backend/utils/misc/guc_parameters.dat` (19 on): a list of Perl hashes.

Both are mapped to `GucParameter`. Defaults and bounds are kept as normalized
C expressions (`MAX_KILOBYTES`, `NOTICE`), not evaluated: their values depend
on compile-time constants, and the live values come from `pg_settings`.

Definitions that depend on the build are kept, not dropped. A whole entry under
`#ifdef LOCK_DEBUG` gets `build_condition`. A value that differs between
branches (`#ifdef WIN32 false #else true #endif`) becomes an `Expr` with one
alternative per branch, found by evaluating the entry under every assignment of
the macros its branches test.
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Sequence
from dataclasses import dataclass
from enum import Enum

from pgdoctor.core.provenance import Provenance
from pgdoctor.sources.c_syntax import (
    CSyntaxError,
    Group,
    Token,
    conditions_by_line,
    evaluate_condition,
    macros_in,
    parse_initializer,
    render,
    tokenize,
    unescape,
)

__all__ = [
    "GUC_C_PATHS",
    "GUC_DAT_PATH",
    "GUC_PATHS_BY_PRECEDENCE",
    "Alternative",
    "Expr",
    "GucParameter",
    "GucSyntaxError",
    "GucType",
    "OldName",
    "parse_guc",
    "parse_guc_c",
    "parse_guc_dat",
    "parse_old_names",
]

GUC_C_PATHS = (
    "src/backend/utils/misc/guc.c",
    "src/backend/utils/misc/guc_tables.c",
)
GUC_DAT_PATH = "src/backend/utils/misc/guc_parameters.dat"
# Where a release defines its GUCs: the first of these present in its tree.
# guc.c exists in every release but holds the tables only up to 15.
GUC_PATHS_BY_PRECEDENCE = (GUC_DAT_PATH, GUC_C_PATHS[1], GUC_C_PATHS[0])


class GucSyntaxError(ValueError):
    """A GUC table could not be read as documented."""


class GucType(Enum):
    BOOL = "bool"
    INT = "int"
    REAL = "real"
    STRING = "string"
    ENUM = "enum"


@dataclass(frozen=True, slots=True)
class Alternative:
    """A value under a build condition (C preprocessor syntax); None means always."""

    condition: str | None
    text: str


@dataclass(frozen=True, slots=True)
class Expr:
    alternatives: tuple[Alternative, ...]

    @classmethod
    def of(cls, text: str) -> Expr:
        return cls((Alternative(None, text),))

    @classmethod
    def from_variants(cls, texts: Sequence[tuple[str | None, str]]) -> Expr:
        """Merge (condition, text) variants: one alternative per distinct text.

        Conditions of variants with the same text are joined with `||`; a
        single distinct text is unconditional.
        """
        distinct = list(dict.fromkeys(text for _, text in texts))
        if len(distinct) == 1:
            return cls.of(distinct[0])
        alternatives = []
        for value in distinct:
            labels = [label for label, text in texts if text == value]
            condition = " || ".join(f"({lb})" for lb in labels) if len(labels) > 1 else labels[0]
            alternatives.append(Alternative(condition, value))
        return cls(tuple(alternatives))

    @property
    def text(self) -> str | None:
        """The value if it does not depend on the build, else None."""
        if len(self.alternatives) == 1 and self.alternatives[0].condition is None:
            return self.alternatives[0].text
        return None


@dataclass(frozen=True, slots=True)
class GucParameter:
    name: str
    type: GucType
    context: str
    group: str
    short_desc: str
    long_desc: str | None
    flags: frozenset[str]
    boot_val: Expr
    min: Expr | None
    max: Expr | None
    enum_options: str | None
    build_condition: str | None
    provenance: Provenance


def parse_guc(text: str, ref: str, path: str) -> list[GucParameter]:
    """Parse whichever GUC definition format `path` names."""
    if path == GUC_DAT_PATH:
        return parse_guc_dat(text, ref, path)
    if path in GUC_C_PATHS:
        return parse_guc_c(text, ref, path)
    raise ValueError(f"not a GUC definition file: {path}")


# --- C tables ---------------------------------------------------------------

_C_ARRAYS = {
    "ConfigureNamesBool": GucType.BOOL,
    "ConfigureNamesInt": GucType.INT,
    "ConfigureNamesReal": GucType.REAL,
    "ConfigureNamesString": GucType.STRING,
    "ConfigureNamesEnum": GucType.ENUM,
}

# Outer fields after the generic part and the variable pointer:
# (field count, index of boot, min, max, enum options).
_C_LAYOUT: dict[GucType, tuple[int, int, int | None, int | None, int | None]] = {
    GucType.BOOL: (6, 2, None, None, None),
    GucType.INT: (8, 2, 3, 4, None),
    GucType.REAL: (8, 2, 3, 4, None),
    GucType.STRING: (6, 2, None, None, None),
    GucType.ENUM: (7, 2, None, None, 3),
}


def parse_guc_c(text: str, ref: str, path: str) -> list[GucParameter]:
    lines = text.splitlines()
    conds = conditions_by_line(lines)
    params: list[GucParameter] = []
    for array, gtype in _C_ARRAYS.items():
        first, last = _array_lines(lines, array)
        code = "\n".join("" if conds[i] is None else lines[i] for i in range(first - 1, last))
        tokens = tokenize(code, first_line=first)
        table, _ = parse_initializer(tokens, _array_start(tokens, array))
        for item in table.fields:
            if len(item) != 1 or not isinstance(item[0], Group):
                raise GucSyntaxError(f"{array}: expected an entry near line {table.line_start}")
            param = _c_entry(item[0], gtype, tokens, conds, ref, path)
            if param is not None:
                params.append(param)
    return params


def _array_lines(lines: Sequence[str], name: str) -> tuple[int, int]:
    """1-based line span from the array's declaration to its closing `};`.

    Only this span is tokenized: the rest of guc.c is ordinary C that this
    reader is not meant to handle.
    """
    decl = re.compile(rf"\b{name}\s*\[\]\s*=")
    for i, line in enumerate(lines):
        if decl.search(line):
            for j in range(i + 1, len(lines)):
                if lines[j].startswith("};"):
                    return i + 1, j + 1
            raise GucSyntaxError(f"array {name} is not closed")
    raise GucSyntaxError(f"array {name} not found")


def _array_start(tokens: Sequence[Token], name: str) -> int:
    for i, tok in enumerate(tokens):
        if tok.text == name and [t.text for t in tokens[i + 1 : i + 5]] == ["[", "]", "=", "{"]:
            return i + 4
    raise GucSyntaxError(f"array {name} not found")


def _c_entry(
    entry: Group,
    gtype: GucType,
    tokens: Sequence[Token],
    conds: Sequence[tuple[str, ...] | None],
    ref: str,
    path: str,
) -> GucParameter | None:
    start, end = entry.line_start, entry.line_end
    base = conds[start - 1] or ()
    inner_conds = {
        cond
        for stack in conds[start:end]
        if stack is not None and len(stack) > len(base)
        for cond in stack[len(base) :]
    }
    macros = sorted(macros_in(inner_conds))
    span = [t for t in tokens if start <= t.line <= end]

    variants: list[tuple[str | None, Group]] = []
    for values in itertools.product((True, False), repeat=len(macros)):
        defined = {m for m, on in zip(macros, values, strict=True) if on}
        kept = [t for t in span if _active(conds[t.line - 1], len(base), defined)]
        group, _ = parse_initializer(kept, 0)
        label = " && ".join(
            f"defined({m})" if on else f"!defined({m})"
            for m, on in zip(macros, values, strict=True)
        )
        variants.append((label or None, group))

    first = variants[0][1]
    generic = first.fields[0]
    if len(generic) != 1 or not isinstance(generic[0], Group):
        raise GucSyntaxError(f"{path}:{start}: entry does not start with a generic part")
    g = generic[0].fields
    if _is_null(g[0]):
        return None  # sentinel at the end of the array
    name = _string(g[0], start)
    count, boot_i, min_i, max_i, opt_i = _C_LAYOUT[gtype]
    for _, v in variants:
        if len(v.fields) != count:
            raise GucSyntaxError(
                f"{path}:{start}: {name} has {len(v.fields)} fields, expected {count}"
            )
        if _render_generic(v) != _render_generic(first):
            raise GucSyntaxError(f"{path}:{start}: {name} has build-dependent metadata")

    def expr(i: int | None) -> Expr | None:
        if i is None:
            return None
        texts = [(label, render(v.fields[i])) for label, v in variants]
        return Expr.from_variants(texts)

    boot = expr(boot_i)
    assert boot is not None
    options = expr(opt_i)
    return GucParameter(
        name=name,
        type=gtype,
        context=render(g[1]),
        group=render(g[2]),
        short_desc=_string(g[3], start),
        long_desc=None if len(g) < 5 or _is_null(g[4]) else _string(g[4], start),
        flags=_flags(render(g[5])) if len(g) > 5 else frozenset(),
        boot_val=boot,
        min=expr(min_i),
        max=expr(max_i),
        enum_options=options.text if options is not None else None,
        build_condition=" && ".join(base) or None,
        provenance=Provenance(path, ref, start, end),
    )


def _active(stack: tuple[str, ...] | None, depth: int, defined: set[str]) -> bool:
    assert stack is not None, "directive lines carry no tokens"
    return all(evaluate_condition(c, defined) for c in stack[depth:])


def _render_generic(entry: Group) -> list[str]:
    inner = entry.fields[0][0]
    assert isinstance(inner, Group)
    return [" ".join(str(t) for t in f) for f in inner.fields]


def _is_null(items: Sequence[Token | Group]) -> bool:
    return len(items) == 1 and isinstance(items[0], Token) and items[0].text == "NULL"


def _string(items: Sequence[Token | Group], line: int) -> str:
    """The text of a string field, possibly wrapped in gettext_noop()."""
    parts = [t.text for t in items if isinstance(t, Token) and t.kind == "str"]
    if not parts:
        raise GucSyntaxError(f"line {line}: expected a string, got {render(items)!r}")
    return "".join(parts)


def _flags(text: str) -> frozenset[str]:
    if text in ("", "0"):
        return frozenset()
    return frozenset(f.strip() for f in text.split("|"))


# --- guc_parameters.dat -----------------------------------------------------

_DAT_TOKEN_RE = re.compile(
    r"(?P<ws>\s+)|(?P<comment>#[^\n]*|/\*.*?\*/)|(?P<str>'(?:\\.|[^'\\])*')"
    r"|(?P<arrow>=>)|(?P<punct>[{}\[\],])|(?P<word>\w+)",
    re.DOTALL,
)

_DAT_TYPES = {t.value: t for t in GucType}
_DAT_REQUIRED = frozenset({"name", "type", "context", "group", "short_desc", "boot_val"})


def parse_guc_dat(text: str, ref: str, path: str = GUC_DAT_PATH) -> list[GucParameter]:
    entries = _dat_entries(text)
    return [_dat_param(fields, ref, path, start, end) for fields, start, end in entries]


def _dat_entries(text: str) -> list[tuple[dict[str, str], int, int]]:
    tokens: list[tuple[str, str, int]] = []
    pos, line = 0, 1
    while pos < len(text):
        m = _DAT_TOKEN_RE.match(text, pos)
        if m is None:
            raise GucSyntaxError(f"line {line}: unexpected character {text[pos]!r}")
        kind = m.lastgroup
        assert kind is not None
        chunk = m.group()
        if kind == "str":
            # Perl single quotes: only \\ and \' are escapes.
            tokens.append(("str", re.sub(r"\\([\\'])", r"\1", chunk[1:-1]), line))
        elif kind not in ("ws", "comment"):
            tokens.append((kind, chunk, line))
        line += chunk.count("\n")
        pos = m.end()

    def expect(i: int, text: str) -> int:
        if i >= len(tokens) or tokens[i][1] != text:
            got = tokens[i][1] if i < len(tokens) else "end of file"
            raise GucSyntaxError(
                f"line {tokens[min(i, len(tokens) - 1)][2]}: expected {text!r}, got {got!r}"
            )
        return i + 1

    entries = []
    i = expect(0, "[")
    while tokens[i][1] != "]":
        start = tokens[i][2]
        i = expect(i, "{")
        fields: dict[str, str] = {}
        while tokens[i][1] != "}":
            kind, key, kline = tokens[i]
            if kind != "word":
                raise GucSyntaxError(f"line {kline}: expected a key, got {key!r}")
            i = expect(i + 1, "=>")
            if tokens[i][0] != "str":
                raise GucSyntaxError(f"line {tokens[i][2]}: value of {key} must be quoted")
            if key in fields:
                raise GucSyntaxError(f"line {kline}: duplicate key {key}")
            fields[key] = tokens[i][1]
            i += 1
            if tokens[i][1] == ",":
                i += 1
        end = tokens[i][2]
        i = expect(i, "}")
        if tokens[i][1] == ",":
            i += 1
        entries.append((fields, start, end))
    return entries


def _dat_param(f: dict[str, str], ref: str, path: str, start: int, end: int) -> GucParameter:
    missing = _DAT_REQUIRED - f.keys()
    if missing:
        raise GucSyntaxError(f"{path}:{start}: missing {sorted(missing)}")
    if f["type"] not in _DAT_TYPES:
        raise GucSyntaxError(f"{path}:{start}: unknown type {f['type']!r}")

    def expr(key: str) -> Expr | None:
        return Expr.of(_c_expr(f[key], start)) if key in f else None

    boot_expr = expr("boot_val")
    assert boot_expr is not None
    return GucParameter(
        name=f["name"],
        type=_DAT_TYPES[f["type"]],
        context=f["context"],
        group=f["group"],
        # gen_guc_tables.pl pastes descriptions into C literals escaping only
        # '"', so the stored text is a C string body.
        short_desc=unescape(f["short_desc"]),
        long_desc=unescape(f["long_desc"]) if "long_desc" in f else None,
        flags=_flags(f.get("flags", "")),
        boot_val=boot_expr,
        min=expr("min"),
        max=expr("max"),
        enum_options=f.get("options"),
        build_condition=f"defined({f['ifdef']})" if "ifdef" in f else None,
        provenance=Provenance(path, ref, start, end),
    )


def _c_expr(source: str, line: int) -> str:
    """Normalize a C expression written as text, the same way C table fields are."""
    try:
        return render(tokenize(source))
    except CSyntaxError as e:
        raise GucSyntaxError(f"line {line}: {e}") from None


# --- old names ----------------------------------------------------------------

_OLD_NAMES = re.compile(r"map_old_guc_names\[\]\s*=\s*\{(.*?)\};", re.S)


@dataclass(frozen=True, slots=True)
class OldName:
    """A name the server still accepts for a parameter (`sort_mem` for `work_mem`)."""

    old: str
    current: str
    provenance: Provenance


def parse_old_names(text: str, ref: str, path: str = GUC_C_PATHS[0]) -> list[OldName]:
    """The pairs of guc.c's `map_old_guc_names`; empty if the file has none."""
    m = _OLD_NAMES.search(text)
    if m is None:
        return []
    first_line = text.count("\n", 0, m.start(1)) + 1
    out: list[OldName] = []
    for offset, line in enumerate(m[1].splitlines()):
        names = re.findall(r'"(\w+)"', line)
        if len(names) == 2:
            no = first_line + offset
            out.append(OldName(names[0], names[1], Provenance.lines(path, ref, no)))
        elif names:
            raise GucSyntaxError(f"{path}:{first_line + offset}: expected one pair per line")
    return out
