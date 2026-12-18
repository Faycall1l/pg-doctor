from pathlib import Path

from rdflib import Literal, URIRef
from rdflib.namespace import PROV
from support import release

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.facts import release_notes
from pgdoctor.kg.notes import COMMIT_URL, add_release_notes
from pgdoctor.kg.rdf import add_releases, new_graph
from pgdoctor.kg.store import GraphStore
from pgdoctor.kg.vocab import PARAMETER, PGD
from pgdoctor.sources.release_notes import (
    ReleaseNoteEntry,
    parse_release_notes,
    release_notes_path,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"


def entries() -> list[ReleaseNoteEntry]:
    path = release_notes_path((13,))
    text = (FIXTURES / "release-13.sgml.REL_13_23").read_text()
    return parse_release_notes(text, "REL_13_23", path)


def test_only_entries_naming_a_known_parameter_are_kept() -> None:
    g = new_graph()
    added = add_release_notes(g, entries(), {"wal_keep_size"})
    nodes = set(g.subjects(PGD.mentions, PARAMETER.subject_iri("wal_keep_size")))
    assert added == len(set(g.subjects(PGD.text, None))) == len(nodes)
    assert added >= 1


def test_entry_node_carries_release_text_links_and_span() -> None:
    g = new_graph()
    add_release_notes(g, entries(), {"wal_keep_segments", "wal_keep_size"})
    (node,) = set(g.subjects(PGD.mentions, PARAMETER.subject_iri("wal_keep_segments")))
    assert g.value(node, PGD.noteVersion) == Literal("13.0")
    assert g.value(node, PGD.migration) == Literal(True)
    assert str(g.value(node, PGD.releaseDate)) == "2020-09-24"
    assert set(g.objects(node, PGD.mentions)) == {
        PARAMETER.subject_iri("wal_keep_segments"),
        PARAMETER.subject_iri("wal_keep_size"),
    }
    assert URIRef(COMMIT_URL + "f5dff45962") in set(g.objects(node, PGD.citesCommit))
    span = g.value(node, PROV.wasDerivedFrom)
    assert str(g.value(span, PGD.permalink)).endswith("release-13.sgml#L25311-L25333")


def test_notes_between_two_versions_put_migration_entries_first() -> None:
    g = new_graph()
    add_releases(g, [release("REL_13_23")])
    add_release_notes(g, entries(), {"wal_keep_segments", "wal_keep_size"})
    store = GraphStore.from_ntriples([g.serialize(format="nt", encoding="utf-8")])
    found = release_notes(
        store,
        ["wal_keep_segments", "wal_keep_size"],
        PgVersion.parse("12.22"),
        PgVersion.parse("13.23"),
    )
    first = found["wal_keep_segments"][0]
    assert (first.version, first.migration) == ("13.0", True)
    assert first.source.endswith("release-13.sgml#L25311-L25333")
    # Nothing in (13.0, 13.23] names wal_keep_segments; 13.0 is outside (13.0, ...].
    later = release_notes(
        store, ["wal_keep_segments"], PgVersion.parse("13.0"), PgVersion.parse("13.23")
    )
    assert later == {}
