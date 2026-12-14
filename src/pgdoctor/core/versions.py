"""PostgreSQL version model: the only place version strings are parsed (ADR-0002)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

__all__ = ["PgVersion", "VersionRange", "VersionSyntaxError"]


class VersionSyntaxError(ValueError):
    """Raised when a string or git ref is not a PostgreSQL release version."""


# Before 10, a major version has two components (9.6); from 10 on, one (17).
_FIRST_SINGLE_COMPONENT_MAJOR = 10

_VERSION_RE = re.compile(r"^(?P<a>\d+)(?:\.(?P<b>\d+))?(?:\.(?P<c>\d+))?$")
# Release tags: REL_17_2, REL_10_0 (single-component majors), REL9_6_24 (older).
_TAG_RE = re.compile(r"^REL_?(?P<a>\d+)_(?P<b>\d+)(?:_(?P<c>\d+))?$")


@total_ordering
@dataclass(frozen=True, slots=True)
class PgVersion:
    """A PostgreSQL release: a major version plus a minor (bug-fix) number.

    `major` is `(9, 6)` for pre-10 releases and `(17,)` from 10 on.
    """

    major: tuple[int, ...]
    minor: int = 0

    def __post_init__(self) -> None:
        if not self.major or any(c < 0 for c in self.major) or self.minor < 0:
            raise VersionSyntaxError(f"invalid version components: {self.major}, {self.minor}")
        single = self.major[0] >= _FIRST_SINGLE_COMPONENT_MAJOR
        if single and len(self.major) != 1:
            raise VersionSyntaxError(f"major {self.major} must have one component from 10 on")
        if not single and len(self.major) != 2:
            raise VersionSyntaxError(f"major {self.major} must have two components before 10")

    @classmethod
    def parse(cls, text: str) -> PgVersion:
        """Parse `17`, `17.2`, `9.6` or `9.6.24`.

        A pre-10 string with two components (`9.6`) is a major with minor 0.
        """
        m = _VERSION_RE.match(text.strip())
        if m is None:
            raise VersionSyntaxError(f"not a PostgreSQL version: {text!r}")
        a, b, c = (int(g) if g is not None else None for g in m.group("a", "b", "c"))
        assert a is not None
        if a >= _FIRST_SINGLE_COMPONENT_MAJOR:
            if c is not None:
                raise VersionSyntaxError(f"too many components for a {a}.x release: {text!r}")
            return cls((a,), b or 0)
        if b is None:
            raise VersionSyntaxError(f"pre-10 versions need a two-component major: {text!r}")
        return cls((a, b), c or 0)

    @classmethod
    def from_tag(cls, tag: str) -> PgVersion:
        """Parse a release tag of the postgres/postgres repository."""
        m = _TAG_RE.match(tag)
        if m is None:
            raise VersionSyntaxError(f"not a release tag: {tag!r}")
        a, b = int(m.group("a")), int(m.group("b"))
        c = m.group("c")
        if a >= _FIRST_SINGLE_COMPONENT_MAJOR:
            if c is not None:
                raise VersionSyntaxError(f"too many components for a {a}.x tag: {tag!r}")
            return cls((a,), b)
        if c is None:
            raise VersionSyntaxError(f"pre-10 tags need three components: {tag!r}")
        return cls((a, b), int(c))

    @property
    def major_version(self) -> PgVersion:
        """The first release of this major (minor 0)."""
        return PgVersion(self.major, 0)

    @property
    def tag(self) -> str:
        """The release tag naming this version in the postgres/postgres repository."""
        if len(self.major) == 1:
            return f"REL_{self.major[0]}_{self.minor}"
        return f"REL{self.major[0]}_{self.major[1]}_{self.minor}"

    def __lt__(self, other: object) -> bool:
        if not isinstance(other, PgVersion):
            return NotImplemented
        return (self.major, self.minor) < (other.major, other.minor)

    def __str__(self) -> str:
        return ".".join(map(str, (*self.major, self.minor)))


@dataclass(frozen=True, slots=True)
class VersionRange:
    """Half-open range `[start, end)`; `end=None` means valid through the newest ingested tag."""

    start: PgVersion
    end: PgVersion | None = None

    def __post_init__(self) -> None:
        if self.end is not None and not self.start < self.end:
            raise ValueError(f"empty version range: [{self.start}, {self.end})")

    def __contains__(self, version: object) -> bool:
        if not isinstance(version, PgVersion):
            return False
        return self.start <= version and (self.end is None or version < self.end)

    def __str__(self) -> str:
        return f"[{self.start}, {self.end if self.end is not None else '…'})"
