"""PostgreSQL version model: the only place version strings are parsed (ADR-0002)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from functools import total_ordering

__all__ = ["PgVersion", "VersionSyntaxError"]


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

    @classmethod
    def from_server_version_num(cls, number: int) -> PgVersion:
        """The version a server reports as `server_version_num` (170002 -> 17.2,
        90624 -> 9.6.24): two digits per component, the major taking two from 10 on."""
        if number >= 100000:
            return cls((number // 10000,), number % 10000)
        if number >= 90000:
            return cls((number // 10000, number // 100 % 100), number % 100)
        raise VersionSyntaxError(f"server_version_num {number} is before 9.0")

    @property
    def major_version(self) -> PgVersion:
        """The first release of this major (minor 0)."""
        return PgVersion(self.major, 0)

    @property
    def ordinal(self) -> int:
        """An integer with the same order as versions, for range filters in SPARQL.

        Majors map to a*100+b before 10 (9.6 -> 906) and a*100 from 10 on
        (17 -> 1700); the minor is added below that: 9.6.24 -> 906024,
        17.2 -> 1700002. Minors and pre-10 second components stay below
        1000 and 100, which every release so far does.
        """
        if self.minor >= 1000 or (len(self.major) == 2 and self.major[1] >= 100):
            raise ValueError(f"version {self} does not fit the ordinal encoding")
        major = self.major[0] * 100 + (self.major[1] if len(self.major) == 2 else 0)
        return major * 1000 + self.minor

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
