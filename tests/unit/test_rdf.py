from collections.abc import Callable

import pytest
from rdflib import RDF, Graph, Literal, URIRef
from rdflib.namespace import PROV
from support import built, small, small_store

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.rdf import RdfExportError, add_histories, new_graph
from pgdoctor.kg.snapshots import (
    Entity,
    Snapshot,
    build_histories,
)
from pgdoctor.kg.store import GraphStore, QueryKindError
from pgdoctor.kg.validate import validate
from pgdoctor.kg.vocab import PARAMETER, PGD


def copy() -> Graph:
    g = Graph()
    for t in small():
        g.add(t)
    return g


def a_statement(g: Graph) -> URIRef:
    node = next(g.subjects(RDF.type, PGD.Statement))
    assert isinstance(node, URIRef)
    return node


def test_built_graph_conforms() -> None:
    report = validate(built())
    assert report.conforms, report.text


def test_small_graph_conforms_and_covers_alternatives() -> None:
    g = small()
    assert (None, RDF.type, PGD.ConditionalValue) in g
    assert validate(g).conforms


def test_export_is_deterministic() -> None:
    built.cache_clear()
    first = set(small())
    built.cache_clear()
    assert set(small()) == first


def drop_provenance(g: Graph) -> None:
    g.remove((a_statement(g), PROV.wasDerivedFrom, None))


def invert_run(g: Graph) -> None:
    node = a_statement(g)
    g.set((node, PGD.firstOrdinal, Literal(9_999_999)))


def second_value(g: Graph) -> None:
    node = next(s for s in g.subjects(RDF.type, PGD.Statement) if (s, PGD.value, None) in g)
    g.add((node, PGD.value, Literal("another")))


def half_span(g: Graph) -> None:
    span = next(s for s in g.subjects(RDF.type, PGD.SourceSpan) if (s, PGD.lineEnd, None) in g)
    g.remove((span, PGD.lineEnd, None))


def bad_commit(g: Graph) -> None:
    node = next(g.subjects(RDF.type, PGD.Release))
    g.set((node, PGD.commit, Literal("not-a-hash")))


@pytest.mark.parametrize(
    "corrupt", [drop_provenance, invert_run, second_value, half_span, bad_commit]
)
def test_shapes_catch_corruption(corrupt: Callable[[Graph], None]) -> None:
    g = copy()
    corrupt(g)
    assert not validate(g).conforms


def test_unknown_release_is_an_export_error() -> None:
    ev = Provenance.lines("f", "REL_12_0", 1)
    snap = Snapshot(PgVersion.parse("12.0"), Provenance("f", "REL_12_0"), {})
    snap_with = Snapshot(
        PgVersion.parse("13.0"),
        Provenance("f", "REL_13_0"),
        {"x": Entity({"type": "int"}, ev)},
    )
    with pytest.raises(RdfExportError, match="not a known release"):
        add_histories(new_graph(), PARAMETER, build_histories([snap, snap_with]), [])


def test_unknown_attribute_is_rejected() -> None:
    with pytest.raises(KeyError, match="no aspect"):
        PARAMETER.spec("colour")
    with pytest.raises(KeyError, match="no aspect"):
        PARAMETER.spec("type:int")


QUERY = """
PREFIX pgd: <https://faycall1l.github.io/pg-doctor/ns#>
PREFIX dcterms: <http://purl.org/dc/terms/>
SELECT ?value WHERE {
  ?p dcterms:identifier "wal_keep_segments" .
  ?st pgd:about ?p ; pgd:aspect pgd:exists ; pgd:value ?value ;
      pgd:firstOrdinal ?f ; pgd:lastOrdinal ?l .
  FILTER (?f <= %d && %d <= ?l)
}"""


def store() -> GraphStore:
    return small_store()


def test_store_answers_version_scoped_questions() -> None:
    s = store()
    old = PgVersion.parse("9.6.24").ordinal
    assert s.select(QUERY % (old, old)) == [{"value": "true"}]
    new = PgVersion.parse("19.0").ordinal
    assert s.select(QUERY % (new, new)) == [{"value": "false"}]


def test_store_serves_the_ontology() -> None:
    assert store().ask(
        "ASK { <https://faycall1l.github.io/pg-doctor/ns#PGC_POSTMASTER> "
        "<http://www.w3.org/2004/02/skos/core#definition> ?d }"
    )


def test_store_checks_query_kind() -> None:
    s = store()
    with pytest.raises(QueryKindError):
        s.select("ASK { ?s ?p ?o }")
    with pytest.raises(QueryKindError):
        s.ask("SELECT * WHERE { ?s ?p ?o } LIMIT 1")


def test_resolved_defaults_add_no_presence_statements() -> None:
    g = small()
    exists = set(g.subjects(PGD.aspect, PGD.exists))
    defaults = set(g.subjects(PGD.aspect, PGD.defaultValue))
    assert defaults
    subjects = {g.value(st, PGD.about) for st in defaults}
    for subject in subjects:
        assert {st for st in exists if g.value(st, PGD.about) == subject}
    # standard_conforming_strings is the literal true: no substitution needed.
    scs = PARAMETER.subject_iri("standard_conforming_strings")
    values = {g.value(st, PGD.value) for st in defaults if g.value(st, PGD.about) == scs}
    assert values == {Literal("true")}
