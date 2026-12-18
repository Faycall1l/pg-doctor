"""Item set v3: questions that resolved defaults, old names and release notes
make answerable (ADR-0007, ADR-0008).

Gold comes from the graph, as in v1 (`generate.py`), and every gold value is a
whole cell the right query returns:

- RESOLVED_DEFAULT: a parameter whose default the source writes as a symbol
  (`DEFAULT_CPU_TUPLE_COST`, `WAL_LEVEL_REPLICA`) at an observed release, and
  whose resolved default there is one literal. Gold: that literal.
- OLD_NAME: a former name the release still maps to a parameter. Gold: the
  parameter.
- CHANGE_REASON: a parameter removed, or whose default or context changed
  once, at a release whose migration notes name it. Gold: the release; one of
  those notes must be cited.
- MINOR_ADDED: a parameter first observed at a minor release whose previous
  release, by the notes' own list, was observed without it. Gold: that minor
  release.

Splits are by subject, as in v1 (DEV_SHARE).
"""

from __future__ import annotations

import random
import re
from collections import Counter, defaultdict

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.values import normalize
from pgdoctor.eval.generate import (
    ItemBuilder,
    Statement,
    load_statements,
    observed_releases,
    sample,
)
from pgdoctor.eval.items import Item, Kind
from pgdoctor.kg.store import GraphStore

__all__ = ["FEATURE_QUOTAS", "generate_features"]

FEATURE_QUOTAS: dict[Kind, int] = {
    Kind.RESOLVED_DEFAULT: 40,
    Kind.OLD_NAME: 10,
    Kind.CHANGE_REASON: 40,
    Kind.MINOR_ADDED: 30,
}

_P = """PREFIX pgd: <https://faycall1l.github.io/pg-doctor/ns#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX dcterms: <http://purl.org/dc/terms/>
"""

_OLD_NAMES = (
    _P
    + """SELECT ?id ?old ?fv ?lv ?src WHERE {
  ?st pgd:aspect pgd:oldName ; pgd:about ?s ; pgd:member ?old ; pgd:value true ;
      pgd:firstObserved/pgd:version ?fv ; pgd:lastObserved/pgd:version ?lv ;
      prov:wasDerivedFrom/pgd:permalink ?src .
  ?s dcterms:identifier ?id .
}"""
)

_MIGRATION_NOTES = (
    _P
    + """SELECT ?id ?version ?src WHERE {
  ?e a pgd:ReleaseNoteEntry ; pgd:migration true ; pgd:mentions ?s ; pgd:noteVersion ?version ;
     prov:wasDerivedFrom/pgd:permalink ?src .
  ?s dcterms:identifier ?id .
}"""
)

_PUBLISHED = _P + "SELECT DISTINCT ?version WHERE { ?e pgd:noteVersion ?version }"

# A boot value that names something: an identifier with an upper-case letter.
_SYMBOL = re.compile(r"\b[A-Z][A-Z0-9_]*[A-Z0-9]\b")
_LITERAL = re.compile(r'^(-?\d+(\.\d+)?|"[^"]*"|true|false)$')


def generate_features(
    store: GraphStore, seed: int = 3, exclude: frozenset[str] = frozenset()
) -> list[Item]:
    """Items on parameters not in `exclude`, so a later set stays disjoint from an
    earlier one. OLD_NAME items are the exception: guc.c maps only three names,
    so they cannot be kept apart."""
    rng = random.Random(seed)
    statements = [
        s for s in load_statements(store) if s.kind == "parameter" and s.subject not in exclude
    ]
    releases = observed_releases(store)
    latest = releases[-1]
    b = ItemBuilder(rng)

    _resolved_defaults(b, rng, statements, releases)
    _old_names(b, rng, store, releases)
    _change_reasons(b, rng, store, statements, latest)
    _minor_additions(b, rng, store, statements, releases)
    return b.items


def _resolved_defaults(
    b: ItemBuilder, rng: random.Random, statements: list[Statement], releases: list[PgVersion]
) -> None:
    boot = defaultdict(list)
    for s in statements:
        if s.aspect == "bootValue" and s.value is not None:
            boot[s.subject].append(s)
    pool: list[tuple[Statement, PgVersion]] = []
    for s in statements:
        if s.aspect != "defaultValue" or s.value is None or not _LITERAL.match(s.value):
            continue
        if normalize(s.value) is None:
            continue
        # Observed releases where the source writes this default as a symbol.
        symbolic = [
            v
            for v in releases
            if s.first <= v <= s.last
            for bs in boot[s.subject]
            if bs.first <= v <= bs.last and _SYMBOL.search(bs.value or "")
        ]
        if symbolic:
            pool.append((s, rng.choice(symbolic)))
    by_subject = {s.subject: (s, v) for s, v in pool}  # one item per parameter
    chosen = sample(rng, sorted(by_subject.values(), key=lambda p: p[0].subject), 10**6)
    for s, v in chosen[: FEATURE_QUOTAS[Kind.RESOLVED_DEFAULT]]:
        b.add(
            Kind.RESOLVED_DEFAULT,
            (
                "What is the default value of {x} in PostgreSQL {v}?",
                "If I do not set {x}, what value does a PostgreSQL {v} server use?",
            ),
            v,
            s.subject,
            gold_values=[(s.value or "").strip('"')],
            gold_sources=s.sources,
            x=s.subject,
        )


def _old_names(
    b: ItemBuilder, rng: random.Random, store: GraphStore, releases: list[PgVersion]
) -> None:
    rows = store.select(_OLD_NAMES)
    runs: dict[tuple[str, str, str, str], set[str]] = defaultdict(set)
    for r in rows:
        runs[(r["old"] or "", r["id"] or "", r["fv"] or "", r["lv"] or "")].add(r["src"] or "")
    for (old, current, fv, lv), sources in sample(
        rng, sorted(runs.items()), FEATURE_QUOTAS[Kind.OLD_NAME]
    ):
        first, last = PgVersion.parse(fv), PgVersion.parse(lv)
        v = rng.choice([r for r in releases if first <= r <= last])
        b.add(
            Kind.OLD_NAME,
            (
                "Can I still write {o} in postgresql.conf for PostgreSQL {v}, "
                "and which setting does it change?",
                "My old configuration sets {o}. What does PostgreSQL {v} do with it?",
            ),
            v,
            current,
            gold_values=[current],
            gold_sources=sources,
            o=old,
        )


def _change_reasons(
    b: ItemBuilder,
    rng: random.Random,
    store: GraphStore,
    statements: list[Statement],
    latest: PgVersion,
) -> None:
    notes: dict[tuple[str, str], set[str]] = defaultdict(set)
    for r in store.select(_MIGRATION_NOTES):
        notes[(r["id"] or "", r["version"] or "")].add(r["src"] or "")
    templates = {
        "removed": (
            "Which PostgreSQL release removed the parameter {x}, and why?",
            "{x} is gone in recent PostgreSQL versions. When was it removed and what should "
            "I use instead?",
        ),
        "defaultValue": (
            "In which PostgreSQL release did the default of {x} change, and why?",
            "Why does {x} have a different default in newer PostgreSQL releases, and since when?",
        ),
        "context": (
            "In which PostgreSQL release did the way {x} can be changed (restart, reload) "
            "change, and why?",
        ),
    }
    by_end = {(s.subject, s.aspect, s.last): s for s in statements}
    changes: dict[tuple[str, str], str] = {}
    for s in statements:
        if s.previous is None:
            continue  # not a change: the first run
        before = by_end.get((s.subject, s.aspect, s.previous))
        if s.aspect == "exists" and s.value == "false":
            changes[(s.subject, str(s.first))] = "removed"
        elif s.aspect == "context" or (
            s.aspect == "defaultValue" and before is not None and _value_changed(before, s)
        ):
            changes.setdefault((s.subject, str(s.first)), s.aspect)
    # A parameter whose aspect changed more than once makes "when did it change"
    # ambiguous (password_encryption: 10.0 and 14.0); those are left out.
    times = Counter((subject, what) for (subject, _), what in changes.items())
    pool = sorted(
        (key, what) for key, what in changes.items() if key in notes and times[(key[0], what)] == 1
    )
    for (subject, version), what in sample(rng, pool, FEATURE_QUOTAS[Kind.CHANGE_REASON]):
        b.add(
            Kind.CHANGE_REASON,
            templates[what],
            latest,
            subject,
            gold_values=[version],
            gold_sources=notes[(subject, version)],
            x=subject,
        )


def _minor_additions(
    b: ItemBuilder,
    rng: random.Random,
    store: GraphStore,
    statements: list[Statement],
    releases: list[PgVersion],
) -> None:
    published = sorted(PgVersion.parse(r["version"] or "") for r in store.select(_PUBLISHED))
    pool = []
    for s in statements:
        if s.aspect != "exists" or s.value != "true" or s.previous is None or s.first.minor == 0:
            continue
        before = [v for v in published if v < s.first]
        # Dated exactly: the release before, by the notes' list, was observed without it.
        if before and before[-1] == s.previous and s.previous.major == s.first.major:
            pool.append(s)
    for s in sample(rng, sorted(pool, key=lambda s: (s.subject, s.first)), 10**6)[
        : FEATURE_QUOTAS[Kind.MINOR_ADDED]
    ]:
        branch = [r for r in releases if r.major == s.first.major]
        major = ".".join(map(str, s.first.major))
        b.add(
            Kind.MINOR_ADDED,
            (
                "Which PostgreSQL {m}.x minor release added the parameter {x}?",
                "From which {m}.x release on can I set {x}?",
            ),
            branch[-1],
            s.subject,
            gold_values=[str(s.first)],
            gold_sources=s.sources,
            x=s.subject,
            m=major,
        )


def _value_changed(before: Statement, after: Statement) -> bool:
    """A change of value, not of spelling (a macro replaced by its value)."""
    a, b = normalize(before.value), normalize(after.value)
    return a is not None and b is not None and a != b
