"""Deterministic grounding around the model: what the graph covers, which
subjects a question names, where values changed near the asked version, and a
compact description of the schema.

Subject binding is lexical (KB-Binder, ACL 2023: bind surface forms to KB
items, here without a draft step): identifiers, SQLSTATE codes and PL/pgSQL
condition names found in the question are looked up exactly, case-insensitively.
Everything here is computed from the store, so the model never has to guess
identifiers or version boundaries.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass

from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.store import GraphStore

__all__ = [
    "BoundSubject",
    "Coverage",
    "Gap",
    "Lexicon",
    "aspect_notes",
    "aspects_of",
    "coverage",
    "definitions",
    "gaps",
    "note_count",
    "schema_summary",
]

_P = "PREFIX pgd: <https://faycall1l.github.io/pg-doctor/ns#>\n"
_P += "PREFIX dcterms: <http://purl.org/dc/terms/>\n"
_P += "PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>\n"
_P += "PREFIX skos: <http://www.w3.org/2004/02/skos/core#>\n"


@dataclass(frozen=True, slots=True)
class Coverage:
    first: PgVersion
    last: PgVersion

    def covers(self, version: PgVersion) -> bool:
        return self.first <= version <= self.last


def coverage(store: GraphStore) -> Coverage:
    rows = store.select(_P + "SELECT ?v WHERE { ?r a pgd:Release ; pgd:version ?v }")
    versions = sorted(PgVersion.parse(r["v"] or "") for r in rows)
    if not versions:
        raise ValueError("the graph has no releases")
    return Coverage(versions[0], versions[-1])


@dataclass(frozen=True, slots=True)
class BoundSubject:
    identifier: str
    kind: str  # "parameter" or "sqlstate"
    iri: str
    via: str  # the text in the question that matched


_TOKEN_RE = re.compile(r"[A-Za-z0-9_]+")


class Lexicon:
    """Exact lookup of subject identifiers, condition names and old parameter names.

    An old name (`sort_mem`, mapped to work_mem by guc.c) binds to the parameter
    it maps to in some release, in addition to any subject of that name
    (`ssl_ecdh_curve` is a parameter up to 17 and an old name of ssl_groups
    from 18).
    """

    def __init__(self, store: GraphStore) -> None:
        self._entries: dict[str, BoundSubject] = {}
        self._old_names: dict[str, list[BoundSubject]] = {}
        rows = store.select(
            _P
            + """SELECT ?s ?id ?cls WHERE {
                ?s dcterms:identifier ?id ; a ?cls .
                VALUES ?cls { pgd:ConfigurationParameter pgd:SqlState } }"""
        )
        for r in rows:
            kind = (
                "parameter" if (r["cls"] or "").endswith("ConfigurationParameter") else "sqlstate"
            )
            ident = r["id"] or ""
            self._entries[ident.lower()] = BoundSubject(ident, kind, r["s"] or "", ident)
        names = store.select(
            _P
            + """SELECT DISTINCT ?s ?id ?name WHERE {
                ?st pgd:aspect pgd:conditionName ; pgd:about ?s ; pgd:value ?name .
                ?s dcterms:identifier ?id }"""
        )
        for r in names:
            name = (r["name"] or "").lower()
            if name and name not in self._entries:
                self._entries[name] = BoundSubject(r["id"] or "", "sqlstate", r["s"] or "", name)
        old = store.select(
            _P
            + """SELECT DISTINCT ?s ?id ?old WHERE {
                ?st pgd:aspect pgd:oldName ; pgd:about ?s ; pgd:member ?old ; pgd:value true .
                ?s dcterms:identifier ?id }"""
        )
        for r in old:
            name = (r["old"] or "").lower()
            subject = BoundSubject(r["id"] or "", "parameter", r["s"] or "", f"{name}, an old name")
            self._old_names.setdefault(name, []).append(subject)

    def __len__(self) -> int:
        return len(self._entries.keys() | self._old_names.keys())

    def bind(self, question: str) -> list[BoundSubject]:
        found: dict[str, BoundSubject] = {}
        for token in _TOKEN_RE.findall(question):
            entry = self._entries.get(token.lower())
            if entry is not None and entry.iri not in found:
                found[entry.iri] = BoundSubject(entry.identifier, entry.kind, entry.iri, token)
            for target in self._old_names.get(token.lower(), []):
                found.setdefault(target.iri, target)
        return list(found.values())

    def unknown_names(self, question: str) -> list[str]:
        """Names shaped like parameters (lowercase, with an underscore) that match nothing.

        Heuristic H6: such a token names something the graph does not hold, so
        no query can ground an answer about it.
        """
        known = self._entries.keys() | self._old_names.keys()
        return sorted({t for t in _TOKEN_RE.findall(question) if _NAME_RE.match(t)} - known)


_NAME_RE = re.compile(r"^[a-z][a-z0-9]*(_[a-z0-9]+)+$")


def aspects_of(store: GraphStore, subject: BoundSubject) -> list[str]:
    """The aspects the graph has statements for, as `pgd:` names (set-valued ones once)."""
    rows = store.select(
        _P + f"SELECT DISTINCT ?a WHERE {{ ?st pgd:about <{subject.iri}> ; pgd:aspect ?a }}"
    )
    return sorted(f"pgd:{_local(r['a'])}" for r in rows)


def note_count(store: GraphStore, subject: BoundSubject) -> int:
    """How many release note entries mention the subject."""
    rows = store.select(
        _P + f"SELECT (COUNT(?e) AS ?n) WHERE {{ ?e pgd:mentions <{subject.iri}> }}"
    )
    return int(rows[0]["n"] or 0) if rows else 0


@dataclass(frozen=True, slots=True)
class Gap:
    """An aspect of a subject that changed at an unobserved release around a version."""

    identifier: str
    aspect: str
    last_seen: str
    next_seen: str


def gaps(store: GraphStore, subjects: list[BoundSubject], version: PgVersion) -> list[Gap]:
    """Statements whose run ends before `version` while the next differing one starts after it."""
    if not subjects:
        return []
    values = " ".join(f"<{s.iri}>" for s in subjects)
    v = version.ordinal
    rows = store.select(
        _P
        + f"""SELECT ?id ?aspect ?last ?next WHERE {{
            VALUES ?s {{ {values} }}
            ?st pgd:about ?s ; pgd:aspect ?a ; pgd:lastOrdinal ?lo ; pgd:nextOrdinal ?no ;
                pgd:lastObserved/pgd:version ?last ; pgd:nextDifferent/pgd:version ?next .
            ?s dcterms:identifier ?id .
            ?a rdfs:label ?aspect .
            FILTER (?lo < {v} && {v} < ?no)
        }} ORDER BY ?id ?aspect"""
    )
    return [Gap(r["id"] or "", r["aspect"] or "", r["last"] or "", r["next"] or "") for r in rows]


def definitions(store: GraphStore, values: Iterable[str]) -> list[tuple[str, str]]:
    """Ontology definitions of concepts named in `values` (by IRI or notation)."""
    rows = store.select(
        _P + "SELECT ?c ?n ?def WHERE { ?c skos:notation ?n ; skos:definition ?def }"
    )
    by_key: dict[str, tuple[str, str]] = {}
    for r in rows:
        entry = (r["n"] or "", r["def"] or "")
        by_key[r["c"] or ""] = entry
        by_key[r["n"] or ""] = entry
    return sorted({by_key[v] for v in values if v in by_key})


_ASPECT_IN_QUERY = re.compile(r"pgd:([A-Za-z]+)")


def aspect_notes(store: GraphStore, query: str) -> list[tuple[str, str]]:
    """The ontology's description of each aspect a query uses, e.g. pgd:exists."""
    used = set(_ASPECT_IN_QUERY.findall(query))
    rows = store.select(_P + "SELECT ?a ?c WHERE { ?a a pgd:Aspect ; rdfs:comment ?c }")
    return sorted(
        (f"pgd:{_local(r['a'])}", _one_line(r["c"])) for r in rows if _local(r["a"]) in used
    )


def schema_summary(store: GraphStore) -> str:
    """Classes, aspects and parameter contexts as the ontology documents them."""
    lines = ["Classes:"]
    for r in store.select(
        _P
        + """SELECT ?c ?label ?comment WHERE {
            ?c a <http://www.w3.org/2002/07/owl#Class> ; rdfs:label ?label .
            OPTIONAL { ?c rdfs:comment ?comment }
            FILTER STRSTARTS(STR(?c), "https://faycall1l.github.io/pg-doctor/ns#") }
            ORDER BY ?c"""
    ):
        lines.append(f"- {_local(r['c'])}: {_one_line(r['comment'] or r['label'] or '')}")
    lines.append("Aspects (values of pgd:aspect):")
    for r in store.select(
        _P
        + """SELECT ?a ?comment WHERE { ?a a pgd:Aspect .
            OPTIONAL { ?a rdfs:comment ?comment } } ORDER BY ?a"""
    ):
        lines.append(
            f"- pgd:{_local(r['a'])}" + (f": {_one_line(r['comment'])}" if r["comment"] else "")
        )
    lines.append("Parameter contexts (concepts; values of pgd:context statements):")
    for r in store.select(
        _P
        + """SELECT ?c ?def WHERE { ?c skos:inScheme pgd:ParameterContexts ;
            skos:definition ?def } ORDER BY ?c"""
    ):
        lines.append(f"- pgd:{_local(r['c'])}: {r['def']}")
    return "\n".join(lines)


def _local(iri: str | None) -> str:
    return (iri or "").rsplit("#", 1)[-1].rsplit("/", 1)[-1]


def _one_line(text: str | None) -> str:
    return " ".join((text or "").split())
