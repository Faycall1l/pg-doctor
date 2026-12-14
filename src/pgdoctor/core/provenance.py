"""Where a record came from: a line span of a file at a git ref (ADR-0001)."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["Provenance"]


@dataclass(frozen=True, slots=True)
class Provenance:
    """`path` in the postgres repository at `ref`, optionally narrowed to a line span.

    With a span (1-based, inclusive), it points at the text a record was read
    from. Without one, it refers to the whole file: the evidence for an
    absence ("the file at this release was read and has no such entry").
    """

    path: str
    ref: str
    line_start: int | None = None
    line_end: int | None = None

    def __post_init__(self) -> None:
        if not self.path or not self.ref:
            raise ValueError("provenance needs a path and a ref")
        if (self.line_start is None) != (self.line_end is None):
            raise ValueError("give both ends of the line span or neither")
        if (
            self.line_start is not None
            and self.line_end is not None
            and (self.line_start < 1 or self.line_end < self.line_start)
        ):
            raise ValueError(f"invalid line span {self.line_start}-{self.line_end}")

    @classmethod
    def lines(cls, path: str, ref: str, start: int, end: int | None = None) -> Provenance:
        return cls(path, ref, start, start if end is None else end)

    @property
    def is_whole_file(self) -> bool:
        return self.line_start is None

    @property
    def url(self) -> str:
        """A permalink to the file or span on GitHub's mirror of the repository."""
        base = f"https://github.com/postgres/postgres/blob/{self.ref}/{self.path}"
        if self.line_start is None:
            return base
        anchor = f"L{self.line_start}"
        if self.line_end != self.line_start:
            anchor += f"-L{self.line_end}"
        return f"{base}#{anchor}"

    def __str__(self) -> str:
        where = f"{self.path}@{self.ref}"
        if self.line_start is None:
            return where
        span = str(self.line_start)
        if self.line_end != self.line_start:
            span += f"-{self.line_end}"
        return f"{where}:{span}"
