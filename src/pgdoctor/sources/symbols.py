"""Values of the C symbols that GUC defaults are written in.

A default in the GUC tables is often a name: a macro (`DEFAULT_CPU_TUPLE_COST`,
defined in `optimizer/cost.h`) or an enum constant (`WAL_LEVEL_REPLICA`), which
`pg_settings` shows as the option label `replica`. This module reads the two
kinds of definition from the tree at a release and substitutes them into a
default, so that the value can be compared with what a server reports.

- Object-like `#define NAME body` lines, with the preprocessor branch each sits
  in; a macro defined differently in different branches gets one alternative
  per branch, as in `guc.py`. Include guards are not conditions.
- `config_enum_entry name[] = { {"label", SYMBOL, hidden}, ... }` tables. An
  enum default resolves to the first visible label of its symbol.

Only files in `SYMBOL_PATHS` are read. The list was made by searching the
trees of 9.6.0, 13.0 and 19.0 for the definitions of every symbol the GUC
tables use as a default; the build reports the symbols that stay unresolved.
Some cannot be resolved from the tree at all: `configure` or meson generates
them (`BLCKSZ`, `DEF_PGPORT`, `PG_VERSION`) or a system header defines them
(`LOG_LOCAL0`).
"""

from __future__ import annotations

import itertools
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from pgdoctor.core.provenance import Provenance
from pgdoctor.sources.c_syntax import enclosing_conditions, tokenize
from pgdoctor.sources.guc import GUC_C_PATHS, Expr, GucParameter, GucType

__all__ = [
    "SYMBOL_PATHS",
    "Definition",
    "EnumOption",
    "Resolution",
    "SymbolTable",
    "enum_options",
    "parse_symbols",
    "resolve_default",
]

SYMBOL_PATHS = (
    *GUC_C_PATHS,
    "src/include/pg_config_manual.h",
    "src/include/access/tableam.h",
    "src/include/access/toast_compression.h",
    "src/include/access/xlog_internal.h",
    "src/include/access/xlogdefs.h",
    "src/include/common/scram-common.h",
    "src/include/datatype/timestamp.h",
    "src/include/libpq/libpq.h",
    "src/include/optimizer/cost.h",
    "src/include/optimizer/geqo.h",
    "src/include/optimizer/planmain.h",
    "src/include/pgstat.h",
    "src/include/postmaster/walwriter.h",
    "src/include/storage/aio.h",
    "src/include/storage/bufmgr.h",
    "src/include/storage/dsm_impl.h",
    "src/include/storage/fd.h",
    "src/include/storage/pg_shmem.h",
    "src/include/utils/guc.h",
    "src/include/utils/inval.h",
    "src/include/utils/ps_status.h",
    # Enum option tables kept outside the GUC files.
    "src/backend/access/rmgrdesc/xlogdesc.c",
    "src/backend/access/transam/xlog.c",
    "src/backend/access/transam/xlogrecovery.c",
    "src/backend/storage/aio/aio.c",
    "src/backend/storage/ipc/dsm_impl.c",
)

# Substitution depth: macros defined in terms of macros
# (DEFAULT_WAL_SYNC_METHOD -> WAL_SYNC_METHOD_FDATASYNC -> option label).
_MAX_DEPTH = 4

_DEFINE = re.compile(r"^\s*#\s*define\s+([A-Za-z_]\w*)\b(?!\()\s*(.*)$")
_TABLE = re.compile(r"config_enum_entry\s+(\w+)\s*\[\]\s*=")
_ENTRY = re.compile(r'\{\s*"((?:[^"\\]|\\.)*)"\s*,\s*([A-Za-z_]\w*|-?\d+)\s*,\s*(true|false)\s*\}')
_IDENT = re.compile(r"[A-Za-z_]\w*")


@dataclass(frozen=True, slots=True)
class Definition:
    """A macro body under a preprocessor condition (None: unconditional)."""

    name: str
    condition: str | None
    body: str
    provenance: Provenance


@dataclass(frozen=True, slots=True)
class EnumOption:
    label: str
    symbol: str
    hidden: bool
    provenance: Provenance


@dataclass(slots=True)
class SymbolTable:
    """The definitions read from the symbol files of one release.

    A macro defined in two files keeps the definitions of the first file in
    `SYMBOL_PATHS` order that defines it.
    """

    macros: dict[str, list[Definition]] = field(default_factory=dict)
    options: dict[str, list[EnumOption]] = field(default_factory=dict)

    def add(
        self, definitions: Iterable[Definition], options: Mapping[str, list[EnumOption]]
    ) -> None:
        by_name: dict[str, list[Definition]] = {}
        for d in definitions:
            by_name.setdefault(d.name, []).append(d)
        for name, found in by_name.items():
            self.macros.setdefault(name, found)
        for name, entries in options.items():
            self.options.setdefault(name, entries)


@dataclass(frozen=True, slots=True)
class Resolution:
    """A default with the tree's symbols substituted.

    `evidence` is the definition behind the value: the option entry for an
    enum label, otherwise the first macro substituted. `unresolved` names the
    symbols left in place.
    """

    value: Expr
    evidence: Provenance | None
    unresolved: frozenset[str]


def parse_symbols(
    text: str, ref: str, path: str
) -> tuple[list[Definition], dict[str, list[EnumOption]]]:
    """Object-like macro definitions and enum option tables of one file."""
    lines = text.splitlines()
    stacks = enclosing_conditions(lines)
    guard = _include_guard(lines)
    definitions: list[Definition] = []
    i = 0
    while i < len(lines):
        start = i
        logical = lines[i]
        while logical.rstrip().endswith("\\") and i + 1 < len(lines):
            i += 1
            logical = logical.rstrip()[:-1] + " " + lines[i]
        m = _DEFINE.match(logical)
        if m is not None and m[1] != guard:
            body = _strip_comments(m[2])
            if body:
                conds = [c for c in stacks[start] if c != f"!defined({guard})"]
                definitions.append(
                    Definition(
                        m[1],
                        " && ".join(conds) or None,
                        body,
                        Provenance.lines(path, ref, start + 1, i + 1),
                    )
                )
        i += 1
    return definitions, _option_tables(lines, ref, path)


def resolve_default(param: GucParameter, table: SymbolTable) -> Resolution:
    """The boot value of `param` with macros and, for enums, option labels substituted."""
    variants: list[tuple[str | None, str]] = []
    evidence: list[Provenance] = []
    unresolved: set[str] = set()
    # Option symbols are labels to look up, not macros to expand
    # (DSM_IMPL_POSIX is #define'd to 1; pg_settings shows "posix").
    keep = frozenset(e.symbol for e in enum_options(param, table))
    for alt in param.boot_val.alternatives:
        for condition, text in _expand(alt.text, table, keep, evidence, unresolved, _MAX_DEPTH):
            if param.type is GucType.ENUM:
                text = _label(text, enum_options(param, table), evidence, unresolved)
            variants.append((_join(alt.condition, condition), text))
    value = Expr.from_variants(variants)
    return Resolution(value, evidence[-1] if evidence else None, frozenset(unresolved))


def _expand(
    text: str,
    table: SymbolTable,
    keep: frozenset[str],
    evidence: list[Provenance],
    unresolved: set[str],
    depth: int,
) -> list[tuple[str | None, str]]:
    """Every (condition, text) the macros in `text` can expand to."""
    names = [n for n in dict.fromkeys(_identifiers(text)) if n in table.macros and n not in keep]
    unresolved.update(n for n in _identifiers(text) if n not in names and not _is_keyword(n))
    if not names or depth == 0:
        return [(None, text)]
    choices = []
    for name in names:
        defs = table.macros[name]
        if not evidence:
            evidence.append(defs[0].provenance)
        options = [(d.condition, _wrap(d.body)) for d in defs]
        if any(f"!defined({name})" in (d.condition or "") for d in defs):
            # A fallback (`#ifndef PG_KRB_SRVTAB`): when the build defines the
            # name elsewhere (configure, a platform header), it stays as it is.
            otherwise = " || ".join(f"({d.condition})" for d in defs)
            options.append((f"!({otherwise})", name))
        choices.append(options)
    out: list[tuple[str | None, str]] = []
    for combo in itertools.product(*choices):
        substituted = text
        kept = set(keep)
        for name, (_, body) in zip(names, combo, strict=True):
            if body == name:
                kept.add(name)
                unresolved.add(name)
            else:
                substituted = re.sub(rf"\b{re.escape(name)}\b", body, substituted)
        condition = _join(*(c for c, _ in combo))
        inner_keep = frozenset(kept)
        for inner, expanded in _expand(
            substituted, table, inner_keep, evidence, unresolved, depth - 1
        ):
            out.append((_join(condition, inner), expanded))
    return out


def enum_options(param: GucParameter, table: SymbolTable) -> list[EnumOption]:
    """The option table of an enum parameter, hidden entries included; empty if
    the parameter is no enum or its table is not in the symbol files.

    `ssl_protocol_versions_info + 1` names the table `ssl_protocol_versions_info`:
    the parameter skips its first entry.
    """
    if param.type is not GucType.ENUM or param.enum_options is None:
        return []
    name, *rest = param.enum_options.split()
    entries = table.options.get(name, [])
    skip = rest[1] if len(rest) == 2 and rest[0] == "+" and rest[1].isdigit() else "0"
    return entries[int(skip) :]


def _label(
    text: str,
    entries: Sequence[EnumOption],
    evidence: list[Provenance],
    unresolved: set[str],
) -> str:
    """The option label of an enum default, or `text` if it has none."""
    symbol = text.strip("() ")
    if not _IDENT.fullmatch(symbol):
        return text
    matching = [e for e in entries if e.symbol == symbol]
    if not matching:
        return text
    chosen = next((e for e in matching if not e.hidden), matching[0])
    evidence.append(chosen.provenance)
    unresolved.discard(symbol)
    return '"' + chosen.label + '"'


def _option_tables(lines: Sequence[str], ref: str, path: str) -> dict[str, list[EnumOption]]:
    tables: dict[str, list[EnumOption]] = {}
    current: list[EnumOption] | None = None
    for no, line in enumerate(lines, start=1):
        m = _TABLE.search(line)
        if m is not None:
            current = tables.setdefault(m[1], [])
            continue
        if current is None:
            continue
        for e in _ENTRY.finditer(line):
            current.append(EnumOption(e[1], e[2], e[3] == "true", Provenance.lines(path, ref, no)))
        if line.startswith("};"):
            current = None
    return tables


def _include_guard(lines: Sequence[str]) -> str | None:
    """NAME of the `#ifndef NAME` / `#define NAME` pair opening a header."""
    directives = [ln.strip() for ln in lines if ln.lstrip().startswith("#")][:2]
    if len(directives) == 2:
        first = re.fullmatch(r"#\s*ifndef\s+(\w+)", directives[0])
        second = re.fullmatch(r"#\s*define\s+(\w+)", directives[1])
        if first and second and first[1] == second[1]:
            return first[1]
    return None


def _strip_comments(body: str) -> str:
    body = re.sub(r"/\*.*?\*/", " ", body)
    body = re.sub(r"/\*.*$", " ", body)  # a comment continued past the define
    body = re.sub(r"//.*$", " ", body)
    return " ".join(body.split())


def _identifiers(text: str) -> list[str]:
    return [t.text for t in tokenize(text) if t.kind == "ident"]


def _is_keyword(name: str) -> bool:
    return name in {"true", "false", "NULL", "sizeof"}


def _wrap(body: str) -> str:
    """Parenthesize a body that is more than one token, as the preprocessor's use does."""
    simple = len(tokenize(body)) == 1
    return body if simple or (body.startswith("(") and body.endswith(")")) else f"({body})"


def _join(*conditions: str | None) -> str | None:
    present = [c for c in conditions if c]
    if not present:
        return None
    if len(present) == 1:
        return present[0]
    return " && ".join(f"({c})" for c in present)
