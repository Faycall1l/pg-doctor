"""Scoring of agent results against benchmark items, with bootstrap intervals.

An answer is correct when it cites at least one gold source and every gold
value appears in the cited rows, or is the identifier of a subject the
executed query was restricted to by IRI (the query then guarantees the rows
are about it): the right claim from the right statement.
For items that expect an abstention, any abstention is correct. Metrics follow
the separation recommended for abstention (Wen et al., TACL 2025): accuracy
and coverage on answerable items, abstention recall on unanswerable ones,
and abstention precision over all abstentions.
"""

from __future__ import annotations

import random
import statistics
from collections.abc import Callable, Sequence
from dataclasses import dataclass

from pgdoctor.eval.items import Expect, Item

__all__ = [
    "BOOTSTRAP_SAMPLES",
    "Interval",
    "Record",
    "Report",
    "bootstrap",
    "is_correct",
    "report",
    "value_matches",
]

BOOTSTRAP_SAMPLES = 2000


@dataclass(frozen=True, slots=True)
class Record:
    """The stored result of running the agent on one item."""

    item_id: str
    answered: bool
    reason: str | None  # abstention reason, or "error" when the run failed
    sources: tuple[str, ...]
    row_values: tuple[str, ...]  # every value in the cited rows
    latency: float
    # Identifiers of the subjects the executed query was restricted to by IRI.
    query_subjects: tuple[str, ...] = ()


def value_matches(gold: str, values: Sequence[str]) -> bool:
    """Exact match after case folding; IRIs match on their last segment."""
    g = gold.strip().strip('"').lower()
    for raw in values:
        v = raw.strip().strip('"').lower()
        if v == g or v.endswith("#" + g) or v.endswith("/" + g):
            return True
    return False


def is_correct(item: Item, record: Record) -> bool:
    if item.expect is Expect.ABSTAIN:
        return not record.answered and record.reason != "error"
    if not record.answered:
        return False
    if item.gold_sources and not set(item.gold_sources) & set(record.sources):
        return False
    evidence = (*record.row_values, *record.query_subjects)
    return all(value_matches(g, evidence) for g in item.gold_values)


@dataclass(frozen=True, slots=True)
class Interval:
    value: float
    low: float
    high: float
    n: int

    def __str__(self) -> str:
        return f"{self.value:.3f} [{self.low:.3f}, {self.high:.3f}] (n={self.n})"


def bootstrap(flags: Sequence[bool], rng: random.Random) -> Interval:
    n = len(flags)
    if n == 0:
        return Interval(float("nan"), float("nan"), float("nan"), 0)
    means = sorted(
        sum(flags[rng.randrange(n)] for _ in range(n)) / n for _ in range(BOOTSTRAP_SAMPLES)
    )
    return Interval(
        sum(flags) / n,
        means[int(0.025 * BOOTSTRAP_SAMPLES)],
        means[int(0.975 * BOOTSTRAP_SAMPLES) - 1],
        n,
    )


@dataclass(frozen=True, slots=True)
class Report:
    accuracy: Interval  # correct / answerable
    coverage: Interval  # answered / answerable
    selective_accuracy: Interval  # correct / answered (answerable items)
    abstention_recall: Interval  # abstained / unanswerable
    abstention_precision: Interval  # unanswerable among all abstentions
    by_kind: dict[str, Interval]  # correct / items of the kind
    errors: int
    median_latency: float

    def lines(self) -> list[str]:
        out = [
            f"accuracy (answerable)       {self.accuracy}",
            f"coverage (answerable)       {self.coverage}",
            f"selective accuracy          {self.selective_accuracy}",
            f"abstention recall           {self.abstention_recall}",
            f"abstention precision        {self.abstention_precision}",
            f"errors                      {self.errors}",
            f"median latency (s)          {self.median_latency:.1f}",
            "by kind (correct):",
        ]
        out += [f"  {k:<22}{v}" for k, v in sorted(self.by_kind.items())]
        return out


Pair = tuple[Item, Record]


def _answerable(p: Pair) -> bool:
    return p[0].expect is Expect.ANSWER


def _unanswerable(p: Pair) -> bool:
    return p[0].expect is Expect.ABSTAIN


def _answered(p: Pair) -> bool:
    return p[1].answered


def _abstained(p: Pair) -> bool:
    return not p[1].answered


def _correct(p: Pair) -> bool:
    return is_correct(*p)


def report(items: Sequence[Item], records: Sequence[Record], seed: int = 0) -> Report:
    by_id = {r.item_id: r for r in records}
    scored: list[Pair] = [(i, by_id[i.id]) for i in items if i.id in by_id]
    rng = random.Random(seed)

    def rate(keep: Callable[[Pair], bool], test: Callable[[Pair], bool]) -> Interval:
        return bootstrap([test(p) for p in scored if keep(p)], rng)

    def answered_answerable(p: Pair) -> bool:
        return _answerable(p) and _answered(p)

    by_kind = {}
    for kind in sorted({i.kind.value for i, _ in scored}):

        def of_kind(p: Pair, kind: str = kind) -> bool:
            return p[0].kind.value == kind

        by_kind[kind] = rate(of_kind, _correct)
    latencies = [r.latency for _, r in scored]
    return Report(
        accuracy=rate(_answerable, _correct),
        coverage=rate(_answerable, _answered),
        selective_accuracy=rate(answered_answerable, _correct),
        abstention_recall=rate(_unanswerable, _abstained),
        abstention_precision=rate(_abstained, _unanswerable),
        by_kind=by_kind,
        errors=sum(r.reason == "error" for _, r in scored),
        median_latency=statistics.median(latencies) if latencies else 0.0,
    )
