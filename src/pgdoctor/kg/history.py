"""Fact histories over observed releases (ADR-0004).

Input: for each ingested release, in version order, the value a fact has there.
Output: runs, i.e. maximal sequences of consecutive observations with the same
value, each bounded by the neighbouring observations that differ.

A lookup at version `v` is:

- `Known` if `v` lies between the first and last observation of one run
  (inclusive). Unobserved versions inside a run are assumed to share its
  value: heuristic H1 in docs/research/HEURISTICS.md.
- `Uncertain` if `v` lies strictly between two observations with different
  values: the change happened somewhere in that gap.
- `NotCovered` if `v` is before the first or after the last observation.
"""

from __future__ import annotations

import itertools
from collections.abc import Hashable, Iterable, Sequence
from dataclasses import dataclass
from typing import Generic, TypeVar

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.versions import PgVersion

__all__ = [
    "Known",
    "Lookup",
    "NotCovered",
    "Observation",
    "Run",
    "Uncertain",
    "lookup",
    "runs",
]

V = TypeVar("V", bound=Hashable)
# Histories are read-only, so a Run[bool] is a Run[Hashable].
V_co = TypeVar("V_co", bound=Hashable, covariant=True)


@dataclass(frozen=True, slots=True)
class Observation(Generic[V_co]):
    """The value of a fact at one release, and the source it was read from."""

    version: PgVersion
    value: V_co
    evidence: Provenance


@dataclass(frozen=True, slots=True)
class Run(Generic[V_co]):
    """Consecutive observations sharing `value`.

    `before`/`after` are the nearest observations with a different value, or
    None at the edges of coverage. The value changed in (before, first] and
    changes again in (last, after].
    """

    value: V_co
    first: Observation[V_co]
    last: Observation[V_co]
    before: PgVersion | None
    after: PgVersion | None

    def covers(self, version: PgVersion) -> bool:
        return self.first.version <= version <= self.last.version


@dataclass(frozen=True, slots=True)
class Known(Generic[V_co]):
    value: V_co
    run: Run[V_co]


@dataclass(frozen=True, slots=True)
class Uncertain(Generic[V_co]):
    """`version` falls in the gap where the value changed from `earlier` to `later`."""

    earlier: Run[V_co]
    later: Run[V_co]


@dataclass(frozen=True, slots=True)
class NotCovered:
    """`version` is outside the observed releases."""

    first: PgVersion
    last: PgVersion


Lookup = Known[V] | Uncertain[V] | NotCovered


def runs(observations: Iterable[Observation[V]]) -> list[Run[V]]:
    """Group observations into runs. Observations must have distinct versions."""
    obs = sorted(observations, key=lambda o: o.version)
    if any(a.version == b.version for a, b in itertools.pairwise(obs)):
        raise ValueError("two observations of the same version")
    groups: list[list[Observation[V]]] = []
    for o in obs:
        if groups and groups[-1][-1].value == o.value:
            groups[-1].append(o)
        else:
            groups.append([o])
    result: list[Run[V]] = []
    for i, g in enumerate(groups):
        before = groups[i - 1][-1].version if i > 0 else None
        after = groups[i + 1][0].version if i + 1 < len(groups) else None
        result.append(Run(g[0].value, g[0], g[-1], before, after))
    return result


def lookup(history: Sequence[Run[V]], version: PgVersion) -> Lookup[V]:
    """The value at `version`, per the rules in the module docstring."""
    if not history:
        raise ValueError("empty history")
    first, last = history[0].first.version, history[-1].last.version
    if version < first or version > last:
        return NotCovered(first, last)
    for i, run in enumerate(history):
        if run.covers(version):
            return Known(run.value, run)
        if version < run.first.version:
            return Uncertain(history[i - 1], run)
    raise AssertionError("unreachable: version is within coverage")
