"""Check the graph against what a server reports about itself.

A server's pg_settings lists every parameter it knows, with its context and
compiled-in default (`boot_val`). At the server's version the graph should say
the same; each server is therefore a test of the graph at one release
(ADR-0006). Results are counted per aspect as agree, disagree or not
comparable (uncertain facts, values naming C symbols), and every disagreement
is listed with the graph's evidence.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field

from pgdoctor.diagnostics.facts import Fact, Status, parameter_facts
from pgdoctor.diagnostics.settings import ServerSnapshot
from pgdoctor.diagnostics.values import CONTEXTS, same_value
from pgdoctor.kg.store import GraphStore

__all__ = ["Agreement", "Disagreement", "agreement"]


@dataclass(frozen=True, slots=True)
class Disagreement:
    parameter: str
    aspect: str
    graph: str | None
    server: str | None
    sources: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class Agreement:
    # Counts by aspect and outcome ("agree", "disagree", "not_comparable").
    counts: dict[str, Counter[str]]
    disagreements: tuple[Disagreement, ...]
    not_in_graph: tuple[str, ...] = field(default_factory=tuple)

    def rate(self, aspect: str) -> float | None:
        """Share of comparable facts that agree."""
        c = self.counts.get(aspect, Counter())
        n = c["agree"] + c["disagree"]
        return c["agree"] / n if n else None


def agreement(store: GraphStore, snapshot: ServerSnapshot) -> Agreement:
    settings = [s for s in snapshot.settings if not s.is_custom]
    facts = parameter_facts(store, (s.name for s in settings), snapshot.version)
    counts: dict[str, Counter[str]] = {a: Counter() for a in ("exists", "context", "bootValue")}
    disagreements: list[Disagreement] = []
    missing: list[str] = []

    def record(
        name: str, aspect: str, fact: Fact | None, server: str | None, same: bool | None
    ) -> None:
        if fact is None or fact.status is Status.UNCERTAIN or same is None:
            counts[aspect]["not_comparable"] += 1
        elif same:
            counts[aspect]["agree"] += 1
        else:
            counts[aspect]["disagree"] += 1
            disagreements.append(Disagreement(name, aspect, fact.value, server, fact.sources))

    for s in settings:
        f = facts.get(s.name)
        if f is None:
            missing.append(s.name)
            continue
        exists = f.get("exists")
        record(s.name, "exists", exists, "true", None if exists is None else exists.value == "true")
        context = f.get("context")
        graph_context = CONTEXTS.get(context.value or "") if context else None
        record(s.name, "context", context, s.context,
               None if graph_context is None else graph_context == s.context)  # fmt: skip
        default = f.get("bootValue")
        record(s.name, "bootValue", default, s.boot_val,
               None if default is None else same_value(default.value, s.boot_val))  # fmt: skip
    return Agreement(counts, tuple(disagreements), tuple(missing))
