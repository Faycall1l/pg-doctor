"""Parser for `src/backend/utils/errcodes.txt`, the source of every SQLSTATE code.

Format, as documented in the file's header: one code per line,
`sqlstate  E|W|S  ERRCODE_MACRO  [spec_name]`; `Section: Class XX - Title`
lines group codes; `#` lines and blank lines are comments. Several macros can
share one SQLSTATE (aliases); only one of them carries the spec name.

A section is not always the code's SQLSTATE class: undefined-object codes such
as 34000 and 3D000 are listed under "Class 42" (see the comment in the file).
`SqlState.sqlstate_class` gives the class from the code itself.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum

from pgdoctor.core.provenance import Provenance

__all__ = [
    "ERRCODES_PATH",
    "ErrcodesSyntaxError",
    "Section",
    "Severity",
    "SqlState",
    "parse_errcodes",
]

ERRCODES_PATH = "src/backend/utils/errcodes.txt"

_SECTION_RE = re.compile(r"^Section:\s+Class\s+(?P<cls>[0-9A-Z]{2})\s+-\s+(?P<title>.+?)\s*$")
_SQLSTATE_RE = re.compile(r"^[0-9A-Z]{5}$")
_MACRO_RE = re.compile(r"^ERRCODE_[A-Z0-9_]+$")
_SPEC_RE = re.compile(r"^[a-z][a-z0-9_]*$")


class ErrcodesSyntaxError(ValueError):
    """A line does not follow the documented errcodes.txt format."""

    def __init__(self, message: str, line_no: int) -> None:
        super().__init__(f"line {line_no}: {message}")
        self.line_no = line_no


class Severity(Enum):
    ERROR = "E"
    WARNING = "W"
    SUCCESS = "S"


@dataclass(frozen=True, slots=True)
class Section:
    """A `Section:` line of the file: the class it names and its title."""

    code: str
    title: str
    provenance: Provenance


@dataclass(frozen=True, slots=True)
class SqlState:
    """One errcodes.txt entry. `condition` is None for alias macros."""

    code: str
    severity: Severity
    macro: str
    condition: str | None
    section: Section
    provenance: Provenance

    @property
    def sqlstate_class(self) -> str:
        """The class per the SQL standard: the first two characters of the code."""
        return self.code[:2]


def parse_errcodes(text: str, ref: str, path: str = ERRCODES_PATH) -> Iterator[SqlState]:
    """Yield entries in file order. Raises ErrcodesSyntaxError on malformed lines."""
    current: Section | None = None
    for line_no, raw in enumerate(text.splitlines(), start=1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        here = Provenance(path, ref, line_no, line_no)
        if line.startswith("Section:"):
            m = _SECTION_RE.match(line)
            if m is None:
                raise ErrcodesSyntaxError(f"malformed section line {line!r}", line_no)
            current = Section(m["cls"], m["title"], here)
            continue
        yield _parse_entry(line.split(), current, here, line_no)


def _parse_entry(
    fields: list[str], current: Section | None, here: Provenance, line_no: int
) -> SqlState:
    if len(fields) not in (3, 4):
        raise ErrcodesSyntaxError(f"expected 3 or 4 fields, got {len(fields)}", line_no)
    if current is None:
        raise ErrcodesSyntaxError("entry before any Section line", line_no)
    code, sev, macro = fields[:3]
    condition = fields[3] if len(fields) == 4 else None
    if not _SQLSTATE_RE.match(code):
        raise ErrcodesSyntaxError(f"invalid SQLSTATE {code!r}", line_no)
    try:
        severity = Severity(sev)
    except ValueError:
        raise ErrcodesSyntaxError(f"invalid severity {sev!r}", line_no) from None
    if not _MACRO_RE.match(macro):
        raise ErrcodesSyntaxError(f"invalid macro name {macro!r}", line_no)
    if condition is not None and not _SPEC_RE.match(condition):
        raise ErrcodesSyntaxError(f"invalid condition name {condition!r}", line_no)
    return SqlState(code, severity, macro, condition, current, here)
