import hashlib
from collections.abc import Callable
from functools import cache
from pathlib import Path

import pytest
from rdflib import RDF, Graph, Literal, URIRef
from rdflib.namespace import PROV

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.release import Release
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.rdf import RdfExportError, add_histories, add_releases, new_graph
from pgdoctor.kg.snapshots import (
    Entity,
    Snapshot,
    build_histories,
    guc_entities,
    sqlstate_entities,
)
from pgdoctor.kg.store import GraphStore, QueryKindError
from pgdoctor.kg.validate import validate
from pgdoctor.kg.vocab import PARAMETER, PGD, SQLSTATE
from pgdoctor.sources.errcodes import ERRCODES_PATH, parse_errcodes
from pgdoctor.sources.guc import GUC_C_PATHS, GUC_DAT_PATH, parse_guc

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"
GUC_FILES = {"REL9_6_24": GUC_C_PATHS[0], "REL_18_7": GUC_C_PATHS[1], "REL_19_0": GUC_DAT_PATH}
ERRCODE_REFS = ("REL9_6_24", "REL_17_2")


def release(tag: str) -> Release:
    return Release(PgVersion.from_tag(tag), tag, hashlib.sha1(tag.encode()).hexdigest())


RELEASES = [release(t) for t in sorted({*GUC_FILES, *ERRCODE_REFS}, key=PgVersion.from_tag)]


# A few entities covering every value kind: removal, build-dependent default,
# build-guarded parameter, flag gained, aliases, a code added after 9.6.
SMALL = {
    "wal_keep_segments",
    "wal_keep_size",
    "update_process_title",
    "trace_locks",
    "standard_conforming_strings",
    "2202E",
    "2203A",
    "42P01",
}


def _only(snapshot: Snapshot, keys: set[str] | None) -> Snapshot:
    if keys is None:
        return snapshot
    kept = {k: e for k, e in snapshot.entities.items() if k in keys}
    return Snapshot(snapshot.version, snapshot.source, kept)


@cache
def built(keys: frozenset[str] | None = None) -> Graph:
    selected = set(keys) if keys is not None else None
    params = []
    for tag, path in GUC_FILES.items():
        text = (FIXTURES / f"{Path(path).name}.{tag}").read_text()
        params.append(
            Snapshot(
                PgVersion.from_tag(tag),
                Provenance(path, tag),
                guc_entities(parse_guc(text, tag, path)),
            )
        )
    codes = []
    for tag in ERRCODE_REFS:
        text = (FIXTURES / f"errcodes.txt.{tag}").read_text()
        codes.append(
            Snapshot(
                PgVersion.from_tag(tag),
                Provenance(ERRCODES_PATH, tag),
                sqlstate_entities(parse_errcodes(text, tag)),
            )
        )
    params = [_only(s, selected) for s in params]
    codes = [_only(s, selected) for s in codes]
    g = new_graph()
    add_releases(g, RELEASES)
    add_histories(g, PARAMETER, build_histories(params), RELEASES)
    add_histories(g, SQLSTATE, build_histories(codes), RELEASES)
    return g


def small() -> Graph:
    return built(frozenset(SMALL))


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
    return GraphStore.from_ntriples([small().serialize(format="nt", encoding="utf-8")])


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
