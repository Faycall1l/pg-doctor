"""Graph facts about parameters at one version, looked up by SPARQL.

A fact is `known` when the version lies inside an observed run, and `uncertain`
when it lies strictly between two runs with different values (ADR-0004): the
value changed at a release the graph did not read. Facts of parameters the
graph has no statements for are absent from the result.
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from enum import Enum

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.values import bind
from pgdoctor.kg.store import GraphStore
from pgdoctor.kg.vocab import PARAMETER, PGD

__all__ = [
    "ASPECTS",
    "Fact",
    "Note",
    "Status",
    "coverage",
    "enum_labels",
    "old_names",
    "parameter_facts",
    "release_notes",
]

# Aspects diagnostics compare with pg_settings (local names in the pgd namespace).
ASPECTS = ("exists", "defaultValue", "context")

_PREFIXES = """PREFIX pgd: <https://faycall1l.github.io/pg-doctor/ns#>
PREFIX prov: <http://www.w3.org/ns/prov#>
"""


class Status(Enum):
    KNOWN = "known"
    UNCERTAIN = "uncertain"


@dataclass(frozen=True, slots=True)
class Fact:
    """One aspect of one parameter at one version.

    `value` is None when the value depends on build options; `alternatives`
    then holds (condition, value) pairs. For an uncertain fact, `value` is the
    last observed value before the version and `after` the first one after it.
    """

    aspect: str
    status: Status
    value: str | None
    sources: tuple[str, ...]
    observed: tuple[str, str]  # first and last observed release of the run
    after: str | None = None
    alternatives: tuple[tuple[str, str], ...] = ()

    def bound(self, constants: Mapping[str, str]) -> Fact:
        """This fact with build constants replaced by a server's values."""
        return replace(
            self,
            value=bind(self.value, constants),
            alternatives=tuple((c, bind(v, constants) or v) for c, v in self.alternatives),
        )


@dataclass(frozen=True, slots=True)
class Note:
    """A release note entry naming a parameter."""

    version: str
    migration: bool
    text: str
    source: str


def coverage(store: GraphStore) -> tuple[PgVersion, PgVersion]:
    """First and last release the graph was built from."""
    rows = store.select(_PREFIXES + "SELECT ?v WHERE { ?r a pgd:Release ; pgd:version ?v }")
    versions = sorted(PgVersion.parse(r["v"] or "") for r in rows)
    if not versions:
        raise ValueError("the graph has no releases")
    return versions[0], versions[-1]


def parameter_facts(
    store: GraphStore, names: Iterable[str], version: PgVersion
) -> dict[str, dict[str, Fact]]:
    """Facts by parameter name and aspect at `version`."""
    subjects = " ".join(f"<{PARAMETER.subject_iri(n)}>" for n in sorted(set(names)))
    if not subjects:
        return {}
    aspects = " ".join(f"pgd:{a}" for a in ASPECTS)
    v = version.ordinal
    rows = store.select(
        _PREFIXES
        + f"""SELECT ?s ?a ?value ?cond ?alt ?f ?l ?po ?no ?from ?to ?source WHERE {{
            VALUES ?s {{ {subjects} }}
            VALUES ?a {{ {aspects} }}
            ?st pgd:about ?s ; pgd:aspect ?a ; pgd:firstOrdinal ?f ; pgd:lastOrdinal ?l ;
                pgd:firstObserved/pgd:version ?from ; pgd:lastObserved/pgd:version ?to ;
                prov:wasDerivedFrom/pgd:permalink ?source .
            OPTIONAL {{ ?st pgd:value ?value }}
            OPTIONAL {{ ?st pgd:alternative ?o . ?o pgd:condition ?cond ; pgd:value ?alt }}
            OPTIONAL {{ ?st pgd:previousOrdinal ?po }}
            OPTIONAL {{ ?st pgd:nextOrdinal ?no }}
            FILTER ((?f <= {v} && {v} <= ?l) || (?l < {v} && {v} < ?no) || (?po < {v} && {v} < ?f))
        }}"""
    )
    # Group rows by statement run: (subject, aspect, first ordinal).
    runs: dict[tuple[str, str, int], list[dict[str, str | None]]] = defaultdict(list)
    for r in rows:
        runs[(r["s"] or "", _local(r["a"]), int(r["f"] or 0))].append(r)
    facts: dict[str, dict[str, Fact]] = defaultdict(dict)
    by_key: dict[tuple[str, str], list[list[dict[str, str | None]]]] = defaultdict(list)
    for (s, a, _), run in sorted(runs.items()):
        by_key[(s, a)].append(run)
    for (s, a), found in by_key.items():
        name = _name(s)
        inside = [run for run in found if int(run[0]["f"] or 0) <= v <= int(run[0]["l"] or 0)]
        if inside:
            facts[name][a] = _fact(a, Status.KNOWN, inside[0])
            continue
        before = [run for run in found if int(run[0]["l"] or 0) < v]
        after = [run for run in found if int(run[0]["f"] or 0) > v]
        if before and after:
            facts[name][a] = replace(_fact(a, Status.UNCERTAIN, before[-1]), after=_value(after[0]))
    return dict(facts)


def old_names(
    store: GraphStore, names: Iterable[str], version: PgVersion
) -> dict[str, tuple[str, tuple[str, ...]]]:
    """For names the server at `version` accepts as old names: the parameter
    each maps to, and the sources."""
    values = " ".join(f'"{n}"' for n in sorted(set(names)) if n.replace("_", "").isalnum())
    if not values:
        return {}
    v = version.ordinal
    rows = store.select(
        _PREFIXES
        + f"""SELECT ?old ?s ?source WHERE {{
            VALUES ?old {{ {values} }}
            ?st pgd:about ?s ; pgd:aspect pgd:oldName ; pgd:member ?old ; pgd:value true ;
                pgd:firstOrdinal ?f ; pgd:lastOrdinal ?l ;
                prov:wasDerivedFrom/pgd:permalink ?source .
            FILTER (?f <= {v} && {v} <= ?l)
        }}"""
    )
    found: dict[str, tuple[str, set[str]]] = {}
    for r in rows:
        _, sources = found.setdefault(r["old"] or "", (_name(r["s"] or ""), set()))
        sources.add(r["source"] or "")
    return {old: (current, tuple(sorted(src))) for old, (current, src) in found.items()}


def enum_labels(
    store: GraphStore, names: Iterable[str], version: PgVersion
) -> dict[str, tuple[frozenset[str], tuple[str, ...]]]:
    """For enum parameters among `names`: the values accepted at `version`, and
    the sources. Parameters whose labels the graph has not observed there are
    absent."""
    subjects = " ".join(f"<{PARAMETER.subject_iri(n)}>" for n in sorted(set(names)))
    if not subjects:
        return {}
    v = version.ordinal
    rows = store.select(
        _PREFIXES
        + f"""SELECT ?s ?label ?source WHERE {{
            VALUES ?s {{ {subjects} }}
            ?st pgd:about ?s ; pgd:aspect pgd:enumLabel ; pgd:member ?label ; pgd:value true ;
                pgd:firstOrdinal ?f ; pgd:lastOrdinal ?l ;
                prov:wasDerivedFrom/pgd:permalink ?source .
            FILTER (?f <= {v} && {v} <= ?l)
        }}"""
    )
    labels: dict[str, set[str]] = defaultdict(set)
    sources: dict[str, set[str]] = defaultdict(set)
    for r in rows:
        name = _name(r["s"] or "")
        labels[name].add(r["label"] or "")
        sources[name].add(r["source"] or "")
    return {n: (frozenset(labels[n]), tuple(sorted(sources[n]))) for n in labels}


def release_notes(
    store: GraphStore, names: Iterable[str], after: PgVersion, upto: PgVersion
) -> dict[str, list[Note]]:
    """Entries of releases in (after, upto] naming each parameter, migration
    entries first, then by release."""
    subjects = " ".join(f"<{PARAMETER.subject_iri(n)}>" for n in sorted(set(names)))
    if not subjects:
        return {}
    rows = store.select(
        _PREFIXES
        + f"""SELECT ?s ?version ?ordinal ?migration ?text ?source WHERE {{
            VALUES ?s {{ {subjects} }}
            ?e pgd:mentions ?s ; pgd:noteVersion ?version ; pgd:noteOrdinal ?ordinal ;
               pgd:migration ?migration ; pgd:text ?text ;
               prov:wasDerivedFrom/pgd:permalink ?source .
            FILTER ({after.ordinal} < ?ordinal && ?ordinal <= {upto.ordinal})
        }}"""
    )
    found: dict[str, list[tuple[bool, int, Note]]] = defaultdict(list)
    for r in rows:
        migration = (r["migration"] or "").lower() == "true"
        note = Note(r["version"] or "", migration, r["text"] or "", r["source"] or "")
        found[_name(r["s"] or "")].append((not migration, int(r["ordinal"] or 0), note))
    return {n: [note for *_, note in sorted(v, key=lambda t: t[:2])] for n, v in found.items()}


def _fact(aspect: str, status: Status, run: list[dict[str, str | None]]) -> Fact:
    sources = tuple(sorted({r["source"] or "" for r in run}))
    first = run[0]
    alternatives = tuple(
        sorted({(r["cond"] or "", r["alt"] or "") for r in run if r["alt"] is not None})
    )
    observed = (first["from"] or "", first["to"] or "")
    return Fact(aspect, status, _value(run), sources, observed, alternatives=alternatives)


def _value(run: list[dict[str, str | None]]) -> str | None:
    values = {_local(r["value"]) for r in run if r["value"] is not None}
    return values.pop() if len(values) == 1 else None


def _local(term: str | None) -> str:
    """Local name of a pgd IRI (PGC_POSTMASTER, bootValue); literals unchanged."""
    if term is None:
        return ""
    return term.removeprefix(str(PGD))


def _name(subject: str) -> str:
    prefix = str(PARAMETER.subject_iri(""))
    return subject.removeprefix(prefix)
