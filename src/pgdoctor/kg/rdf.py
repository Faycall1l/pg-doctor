"""Export releases and fact histories to RDF under the pgd ontology (ADR-0005)."""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping

from rdflib import RDF, RDFS, XSD, Graph, Literal, URIRef
from rdflib.namespace import DCTERMS, PROV, SKOS

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.release import Release
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.history import Run
from pgdoctor.kg.snapshots import EntityHistory
from pgdoctor.kg.vocab import (
    EXISTS,
    PGD,
    AspectSpec,
    SubjectKind,
    ValueKind,
    alternative_iri,
    concept_iri,
    release_iri,
    span_iri,
    statement_iri,
)
from pgdoctor.sources.guc import Expr

__all__ = ["RdfExportError", "add_histories", "add_releases", "add_span", "new_graph"]


class RdfExportError(ValueError):
    """A history cannot be expressed under the ontology."""


def new_graph() -> Graph:
    g = Graph()
    g.bind("pgd", PGD)
    g.bind("prov", PROV)
    g.bind("dcterms", DCTERMS)
    g.bind("skos", SKOS)
    return g


def add_releases(g: Graph, releases: Iterable[Release]) -> None:
    for r in releases:
        node = release_iri(r.tag)
        major = ".".join(map(str, r.version.major))
        g.add((node, RDF.type, PGD.Release))
        g.add((node, RDFS.label, Literal(f"PostgreSQL {r.version}")))
        g.add((node, PGD.version, Literal(str(r.version))))
        g.add((node, PGD.majorVersion, Literal(major)))
        g.add((node, PGD.versionOrdinal, Literal(r.version.ordinal, datatype=XSD.integer)))
        g.add((node, PGD.tag, Literal(r.tag)))
        g.add((node, PGD.commit, Literal(r.commit)))


def add_histories(
    g: Graph,
    kind: SubjectKind,
    histories: Mapping[str, EntityHistory],
    releases: Iterable[Release],
    *,
    presence: bool = True,
) -> None:
    """Add subjects and their statements.

    Every release a run refers to must be in `releases`, so a statement never
    points at a release node without data. With `presence` false, only the
    attribute statements are added: for histories derived from another
    source's entities, whose presence that source already states.
    """
    by_version = {r.version: r for r in releases}
    for key, history in histories.items():
        subject = kind.subject_iri(key)
        g.add((subject, RDF.type, kind.cls))
        g.add((subject, DCTERMS.identifier, Literal(key)))
        g.add((subject, RDFS.label, Literal(key)))
        for seen in history.presence if presence else ():
            _add_statement(g, subject, EXISTS, None, seen, by_version)
        for attribute, runs in history.attributes.items():
            spec, member = kind.spec(attribute)
            for run in runs:
                _add_statement(g, subject, spec, member, run, by_version)


def _add_statement(
    g: Graph,
    subject: URIRef,
    spec: AspectSpec,
    member: str | None,
    run: Run[Hashable],
    by_version: Mapping[PgVersion, Release],
) -> None:
    def link(version: PgVersion, to_release: URIRef, ordinal: URIRef) -> None:
        r = by_version.get(version)
        if r is None:
            raise RdfExportError(f"run refers to {version}, which is not a known release")
        g.add((node, to_release, release_iri(r.tag)))
        g.add((node, ordinal, Literal(version.ordinal, datatype=XSD.integer)))

    node = statement_iri(subject, spec.aspect, member, run.first.version.ordinal)
    g.add((node, RDF.type, PGD.Statement))
    g.add((node, PGD.about, subject))
    g.add((node, PGD.aspect, spec.aspect))
    if member is not None:
        g.add((node, PGD.member, Literal(member)))
    _add_value(g, node, spec, run.value)
    link(run.first.version, PGD.firstObserved, PGD.firstOrdinal)
    link(run.last.version, PGD.lastObserved, PGD.lastOrdinal)
    if run.before is not None:
        link(run.before, PGD.previousDifferent, PGD.previousOrdinal)
    if run.after is not None:
        link(run.after, PGD.nextDifferent, PGD.nextOrdinal)
    for evidence in {run.first.evidence, run.last.evidence}:
        g.add((node, PROV.wasDerivedFrom, add_span(g, evidence)))


def _add_value(g: Graph, node: URIRef, spec: AspectSpec, value: Hashable) -> None:
    if value is None:
        g.add((node, PGD.unset, Literal(True)))
    elif spec.kind in (ValueKind.BOOLEAN, ValueKind.MEMBER) and isinstance(value, bool):
        g.add((node, PGD.value, Literal(value)))
    elif spec.kind is ValueKind.CONCEPT and isinstance(value, str):
        assert spec.scheme is not None
        concept = concept_iri(spec.scheme, value)
        g.add((concept, RDF.type, SKOS.Concept))
        g.add((concept, SKOS.inScheme, spec.scheme))
        g.add((concept, SKOS.notation, Literal(value)))
        g.add((node, PGD.value, concept))
    elif spec.kind is ValueKind.EXPR and isinstance(value, Expr):
        if value.text is not None:
            g.add((node, PGD.value, Literal(value.text)))
            return
        for alt in value.alternatives:
            if alt.condition is None:
                raise RdfExportError(f"{spec.aspect}: unconditional alternative among several")
            option = alternative_iri(node, alt.condition)
            g.add((option, RDF.type, PGD.ConditionalValue))
            g.add((option, PGD.condition, Literal(alt.condition)))
            g.add((option, PGD.value, Literal(alt.text)))
            g.add((node, PGD.alternative, option))
    elif spec.kind is ValueKind.TEXT and isinstance(value, str):
        g.add((node, PGD.value, Literal(value)))
    else:
        raise RdfExportError(f"{spec.aspect}: cannot express {value!r} as {spec.kind.value}")


def add_span(g: Graph, p: Provenance) -> URIRef:
    """The source span node of `p`, added once."""
    node = span_iri(p)
    g.add((node, RDF.type, PGD.SourceSpan))
    g.add((node, PGD.path, Literal(p.path)))
    g.add((node, PGD.inRelease, release_iri(p.ref)))
    g.add((node, PGD.permalink, Literal(p.url, datatype=XSD.anyURI)))
    if p.line_start is not None and p.line_end is not None:
        g.add((node, PGD.lineStart, Literal(p.line_start, datatype=XSD.positiveInteger)))
        g.add((node, PGD.lineEnd, Literal(p.line_end, datatype=XSD.positiveInteger)))
    return node
