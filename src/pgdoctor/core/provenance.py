"""Where a record came from: a line span of a file at a git ref (ADR-0001)."""

from __future__ import annotations

from dataclasses import dataclass

__all__ = ["Provenance"]


@dataclass(frozen=True, slots=True)
class Provenance:
    """A 1-based, inclusive line span of `path` in the postgres repository at `ref`."""

    path: str
    ref: str
    line_start: int
    line_end: int

    def __post_init__(self) -> None:
        if not self.path or not self.ref:
            raise ValueError("provenance needs a path and a ref")
        if self.line_start < 1 or self.line_end < self.line_start:
            raise ValueError(f"invalid line span {self.line_start}-{self.line_end}")

    @property
    def url(self) -> str:
        """A permalink to the span on GitHub's mirror of the repository."""
        anchor = f"L{self.line_start}"
        if self.line_end != self.line_start:
            anchor += f"-L{self.line_end}"
        return f"https://github.com/postgres/postgres/blob/{self.ref}/{self.path}#{anchor}"

    def __str__(self) -> str:
        span = str(self.line_start)
        if self.line_end != self.line_start:
            span += f"-{self.line_end}"
        return f"{self.path}@{self.ref}:{span}"
