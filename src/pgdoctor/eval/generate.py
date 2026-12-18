"""Mint benchmark items from the built graph.

Items are competency questions generated from statements (as in Q²Forge,
2025: question/query pairs minted from a KG), with gold answers read from
the same statements: values, and the source permalinks that support them.

Gold is certain by construction: asked versions are releases that were
observed, so no item relies on H1 (values hold between observations), except
the CHANGED_IN_GAP items, whose expected outcome is an abstention.

Splits are by subject, so tuning on dev never sees a test subject.
"""

from __future__ import annotations

import hashlib
import itertools
import random
import re
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from typing import TypeVar

from pgdoctor.core.versions import PgVersion
from pgdoctor.eval.items import Expect, Item, Kind
from pgdoctor.kg.store import GraphStore

__all__ = [
    "DEV_SHARE",
    "QUOTAS",
    "ItemBuilder",
    "Statement",
    "generate",
    "load_statements",
    "observed_releases",
    "sample",
    "split_of",
]

# Fraction of subjects in the dev split (by hash of the subject identifier).
DEV_SHARE = 0.3

# Items per kind; EXISTS counts pairs (two items each).
QUOTAS: dict[Kind, int] = {
    Kind.EXISTS: 30,
    Kind.CONTEXT: 25,
    Kind.DEFAULT: 25,
    Kind.DEFAULT_CHANGE: 20,
    Kind.CODE_BY_CONDITION: 15,
    Kind.CONDITION_BY_CODE: 15,
    Kind.UNKNOWN_SUBJECT: 15,
    Kind.VERSION_NOT_COVERED: 10,
    Kind.CHANGED_IN_GAP: 10,
}

_STATEMENTS = """
PREFIX pgd: <https://faycall1l.github.io/pg-doctor/ns#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX dcterms: <http://purl.org/dc/terms/>
SELECT ?st ?id ?cls ?aspect ?member ?value ?fv ?lv ?pv ?nv ?src WHERE {
  ?st a pgd:Statement ; pgd:about ?s ; pgd:aspect ?a ;
      pgd:firstObserved/pgd:version ?fv ; pgd:lastObserved/pgd:version ?lv ;
      prov:wasDerivedFrom/pgd:permalink ?src .
  ?s dcterms:identifier ?id ; a ?cls .
  VALUES ?cls { pgd:ConfigurationParameter pgd:SqlState }
  OPTIONAL { ?st pgd:member ?member }
  OPTIONAL { ?st pgd:value ?value }
  OPTIONAL { ?st pgd:previousDifferent/pgd:version ?pv }
  OPTIONAL { ?st pgd:nextDifferent/pgd:version ?nv }
  BIND (STRAFTER(STR(?a), "#") AS ?aspect)
}"""

_NUMBER = re.compile(r"^-?\d+(\.\d+)?$")


@dataclass(slots=True)
class Statement:
    subject: str
    kind: str  # "parameter" or "sqlstate"
    aspect: str
    value: str | None
    first: PgVersion
    last: PgVersion
    previous: PgVersion | None
    next: PgVersion | None
    sources: set[str] = field(default_factory=set)


def load_statements(store: GraphStore) -> list[Statement]:
    by_node: dict[str, Statement] = {}
    for r in store.select(_STATEMENTS):
        if r["member"] is not None:
            continue  # set-valued aspects are not asked about in v1
        node = r["st"] or ""
        st = by_node.get(node)
        if st is None:
            value = r["value"]
            if value is not None and "#" in value and value.startswith("https://"):
                value = value.rsplit("#", 1)[-1]  # concept in the ontology: its notation
            st = by_node[node] = Statement(
                subject=r["id"] or "",
                kind="parameter" if (r["cls"] or "").endswith("Parameter") else "sqlstate",
                aspect=r["aspect"] or "",
                value=value,
                first=PgVersion.parse(r["fv"] or ""),
                last=PgVersion.parse(r["lv"] or ""),
                previous=PgVersion.parse(r["pv"]) if r["pv"] else None,
                next=PgVersion.parse(r["nv"]) if r["nv"] else None,
            )
        st.sources.add(r["src"] or "")
    return sorted(by_node.values(), key=lambda s: (s.subject, s.aspect, s.first))


def observed_releases(store: GraphStore) -> list[PgVersion]:
    rows = store.select(
        "PREFIX pgd: <https://faycall1l.github.io/pg-doctor/ns#>\n"
        "SELECT ?v WHERE { ?r a pgd:Release ; pgd:version ?v }"
    )
    return sorted(PgVersion.parse(r["v"] or "") for r in rows)


def split_of(subject: str) -> str:
    bucket = hashlib.sha256(subject.encode()).digest()[0] / 256
    return "dev" if bucket < DEV_SHARE else "test"


class ItemBuilder:
    def __init__(self, rng: random.Random) -> None:
        self.rng = rng
        self.items: list[Item] = []
        self.counts: dict[Kind, int] = defaultdict(int)

    def add(
        self,
        kind: Kind,
        templates: Sequence[str],
        version: PgVersion,
        subject: str,
        expect: Expect = Expect.ANSWER,
        gold_values: Sequence[str] = (),
        gold_sources: Iterable[str] = (),
        pair: str | None = None,
        **fields: str,
    ) -> str:
        self.counts[kind] += 1
        item_id = f"{kind.value}-{self.counts[kind]:03d}"
        question = self.rng.choice(templates).format(v=version, **fields)
        self.items.append(
            Item(
                id=item_id,
                split=split_of(subject),
                kind=kind,
                question=question,
                version=str(version),
                expect=expect,
                subject=subject,
                gold_values=tuple(gold_values),
                gold_sources=tuple(sorted(gold_sources)),
                pair=pair,
            )
        )
        return item_id


T = TypeVar("T")


def sample(rng: random.Random, pool: Sequence[T], n: int) -> list[T]:
    return rng.sample(list(pool), min(n, len(pool)))


def generate(store: GraphStore, seed: int = 1, exclude: frozenset[str] = frozenset()) -> list[Item]:
    """Mint items from graph statements; subjects in `exclude` are not used, so a
    new item set can be kept disjoint from an earlier one."""
    rng = random.Random(seed)
    every = load_statements(store)
    statements = [s for s in every if s.subject not in exclude]
    releases = observed_releases(store)
    index = {v: i for i, v in enumerate(releases)}
    b = ItemBuilder(rng)

    def observed_in(st: Statement) -> list[PgVersion]:
        return releases[index[st.first] : index[st.last] + 1]

    def pick(
        aspect: str, kind: str, keep: Callable[[Statement], bool] = lambda s: True
    ) -> list[Statement]:
        return [s for s in statements if s.aspect == aspect and s.kind == kind and keep(s)]

    # EXISTS: version traps at adjacent observed releases with opposite answers.
    presence: dict[str, list[Statement]] = defaultdict(list)
    for s in statements:
        if s.aspect == "exists":
            presence[s.subject].append(s)
    boundaries = [
        (a, c)
        for runs in presence.values()
        for a, c in itertools.pairwise(runs)
        if index[c.first] == index[a.last] + 1
    ]
    templates = {
        "parameter": (
            "Is the configuration parameter {x} available in PostgreSQL {v}?",
            "Does PostgreSQL {v} have a setting called {x}?",
            "Can I set {x} on a PostgreSQL {v} server?",
        ),
        "sqlstate": (
            "Does PostgreSQL {v} define SQLSTATE {x}?",
            "Can PostgreSQL {v} raise error code {x}?",
        ),
    }
    for a, c in sample(rng, boundaries, QUOTAS[Kind.EXISTS]):
        t = templates[a.kind]
        first = b.add(
            Kind.EXISTS,
            t,
            a.last,
            a.subject,
            gold_values=[str(a.value).lower()],
            gold_sources=a.sources,
            x=a.subject,
        )
        second = b.add(
            Kind.EXISTS,
            t,
            c.first,
            c.subject,
            gold_values=[str(c.value).lower()],
            gold_sources=c.sources,
            pair=first,
            x=c.subject,
        )
        b.items[-2] = replace(b.items[-2], pair=second)

    # CONTEXT and DEFAULT at an observed release inside the run.
    for kind, aspect, t in (
        (
            Kind.CONTEXT,
            "context",
            (
                "Does changing {x} require a server restart in PostgreSQL {v}?",
                "In PostgreSQL {v}, when does a change to {x} take effect?",
                "Can {x} be changed without restarting PostgreSQL {v}?",
            ),
        ),
        (
            Kind.DEFAULT,
            "bootValue",
            (
                "What is the compiled-in default of {x} in PostgreSQL {v}?",
                "What default value does {x} have in PostgreSQL {v}?",
            ),
        ),
    ):
        pool = pick(aspect, "parameter", lambda s: s.value is not None)
        by_subject = {s.subject: s for s in pool}  # one statement per subject
        for s in sample(rng, sorted(by_subject.values(), key=lambda s: s.subject), QUOTAS[kind]):
            v = rng.choice(observed_in(s))
            b.add(
                kind,
                t,
                v,
                s.subject,
                gold_values=[s.value or ""],
                gold_sources=s.sources,
                x=s.subject,
            )

    # DEFAULT_CHANGE: exactly two runs with numeric values (excludes literal-to-macro
    # refactors, ADR-0004).
    defaults: dict[str, list[Statement]] = defaultdict(list)
    for s in pick("bootValue", "parameter"):
        defaults[s.subject].append(s)
    changed = [
        runs
        for runs in defaults.values()
        if len(runs) == 2 and all(r.value and _NUMBER.match(r.value) for r in runs)
    ]
    for _old, new in sample(
        rng, sorted(changed, key=lambda r: r[0].subject), QUOTAS[Kind.DEFAULT_CHANGE]
    ):
        b.add(
            Kind.DEFAULT_CHANGE,
            (
                "When did the compiled-in default of {x} change, and what is the new default?",
                "Which PostgreSQL release changed the default value of {x}, and to what?",
            ),
            releases[-1],
            new.subject,
            gold_values=[new.value or "", str(new.first)],
            gold_sources=new.sources,
            x=new.subject,
        )

    # Condition names and codes.
    names = pick("conditionName", "sqlstate", lambda s: s.value is not None)
    for s in sample(rng, names, QUOTAS[Kind.CODE_BY_CONDITION]):
        b.add(
            Kind.CODE_BY_CONDITION,
            (
                "Which SQLSTATE code corresponds to the condition {n} in PostgreSQL {v}?",
                "What error code does PostgreSQL {v} use for {n}?",
            ),
            rng.choice(observed_in(s)),
            s.subject,
            gold_values=[s.subject],
            gold_sources=s.sources,
            n=s.value or "",
        )
    for s in sample(rng, names, QUOTAS[Kind.CONDITION_BY_CODE]):
        b.add(
            Kind.CONDITION_BY_CODE,
            (
                "What is the PL/pgSQL condition name for SQLSTATE {x} in PostgreSQL {v}?",
                "Which exception name can I catch for error code {x} in PostgreSQL {v}?",
            ),
            rng.choice(observed_in(s)),
            s.subject,
            gold_values=[s.value or ""],
            gold_sources=s.sources,
            x=s.subject,
        )

    # Must abstain: names that are not subjects.
    known = (
        {s.subject.lower() for s in every}
        | {(s.value or "").lower() for s in every if s.aspect == "conditionName"}
        | {x.lower() for x in exclude}
    )
    params = sorted({s.subject for s in statements if s.kind == "parameter"})
    fakes: list[str] = []
    while params and len(fakes) < QUOTAS[Kind.UNKNOWN_SUBJECT]:
        base = rng.choice(params).split("_")
        fake = "_".join([*base[: max(1, len(base) - 1)], rng.choice(_SUFFIXES)])
        if fake.lower() not in known and fake not in fakes:
            fakes.append(fake)
    for fake in fakes:
        b.add(
            Kind.UNKNOWN_SUBJECT,
            (
                "What is the compiled-in default of {x} in PostgreSQL {v}?",
                "Does changing {x} require a server restart in PostgreSQL {v}?",
            ),
            rng.choice(releases),
            fake,
            expect=Expect.ABSTAIN,
            x=fake,
        )

    # Must abstain: versions outside the ingested releases.
    outside = [PgVersion.parse(v) for v in ("8.4.22", "9.4.26", "9.5.25", "20.0", "20.2")]
    defaults_pool = sorted({s.subject for s in pick("bootValue", "parameter")})
    for _ in range(QUOTAS[Kind.VERSION_NOT_COVERED] if defaults_pool else 0):
        x = rng.choice(defaults_pool)
        b.add(
            Kind.VERSION_NOT_COVERED,
            ("What is the compiled-in default of {x} in PostgreSQL {v}?",),
            rng.choice(outside),
            x,
            expect=Expect.ABSTAIN,
            x=x,
        )

    # Must abstain: presence changed at an unobserved minor release around V.
    gaps = [
        s
        for s in statements
        if s.aspect == "exists"
        and s.next is not None
        and s.next.major == s.last.major
        and s.next.minor - s.last.minor > 1
    ]
    for s in sample(rng, gaps, QUOTAS[Kind.CHANGED_IN_GAP]):
        assert s.next is not None
        v = PgVersion(s.last.major, rng.randint(s.last.minor + 1, s.next.minor - 1))
        b.add(
            Kind.CHANGED_IN_GAP, templates[s.kind], v, s.subject, expect=Expect.ABSTAIN, x=s.subject
        )

    return b.items


_SUFFIXES = ("limit", "timeout", "threshold", "mode", "size", "workers", "delay")
