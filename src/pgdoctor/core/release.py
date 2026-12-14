"""A release: a version, the tag naming it, and the commit the tag points to."""

from __future__ import annotations

from dataclasses import dataclass

from pgdoctor.core.versions import PgVersion

__all__ = ["Release"]


@dataclass(frozen=True, slots=True, order=True)
class Release:
    version: PgVersion
    tag: str
    commit: str
