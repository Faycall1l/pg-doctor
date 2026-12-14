"""Paired comparison of systems on the same items.

Exact McNemar test on value correctness (two-sided binomial test on the
discordant pairs), with Holm's step-down correction across comparisons.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

__all__ = ["Comparison", "compare", "holm", "mcnemar_exact"]


def mcnemar_exact(only_a: int, only_b: int) -> float:
    """Two-sided exact p-value for `only_a` vs `only_b` discordant pairs."""
    n = only_a + only_b
    if n == 0:
        return 1.0
    tail = sum(math.comb(n, i) for i in range(min(only_a, only_b) + 1)) / (1 << n)
    return min(1.0, 2 * tail)


def holm(p_values: Sequence[float]) -> list[float]:
    """Holm-adjusted p-values, in the input order."""
    order = sorted(range(len(p_values)), key=lambda i: p_values[i])
    adjusted = [0.0] * len(p_values)
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (len(p_values) - rank) * p_values[i]))
        adjusted[i] = running
    return adjusted


@dataclass(frozen=True, slots=True)
class Comparison:
    other: str
    only_reference: int
    only_other: int
    p: float
    p_holm: float


def compare(
    reference: Mapping[str, bool], others: Mapping[str, Mapping[str, bool]]
) -> list[Comparison]:
    """Compare `reference` with each other system on the items they share."""
    raw = []
    for name, other in others.items():
        shared = reference.keys() & other.keys()
        a = sum(reference[k] and not other[k] for k in shared)
        b = sum(other[k] and not reference[k] for k in shared)
        raw.append((name, a, b, mcnemar_exact(a, b)))
    adjusted = holm([p for *_, p in raw])
    return [Comparison(n, a, b, p, q) for (n, a, b, p), q in zip(raw, adjusted, strict=True)]
