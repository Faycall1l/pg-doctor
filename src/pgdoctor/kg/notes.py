"""Release note entries in the graph, linked to the parameters they name.

Entries are events, not facts that hold over a run of releases, so they are
not statements: each is a `pgd:ReleaseNoteEntry` with its release, text,
section and source span, and a `pgd:mentions` link to every known parameter
it marks up (ADR-0008). Entries that name no known parameter are left out;
the graph is about parameters and SQLSTATE codes, and release notes are kept
as evidence for those.
"""

from __future__ import annotations

from collections.abc import Iterable, Set

from rdflib import RDF, Graph, Literal, URIRef
from rdflib.namespace import PROV, XSD

from pgdoctor.kg.rdf import add_span
from pgdoctor.kg.vocab import PARAMETER, PGD, note_iri
from pgdoctor.sources.release_notes import ReleaseNoteEntry

__all__ = ["COMMIT_URL", "add_release_notes"]

# The notes' &commit_baseurl; entity.
COMMIT_URL = "https://postgr.es/c/"


def add_release_notes(g: Graph, entries: Iterable[ReleaseNoteEntry], parameters: Set[str]) -> int:
    """Add the entries naming a parameter in `parameters`; return how many."""
    added = 0
    for e in entries:
        mentioned = sorted(e.parameters & parameters)
        if not mentioned:
            continue
        node = note_iri(e.provenance)
        g.add((node, RDF.type, PGD.ReleaseNoteEntry))
        g.add((node, PGD.noteVersion, Literal(str(e.version))))
        g.add((node, PGD.noteOrdinal, Literal(e.version.ordinal, datatype=XSD.integer)))
        if e.released is not None:
            g.add((node, PGD.releaseDate, Literal(e.released, datatype=XSD.date)))
        if e.section:
            g.add((node, PGD.section, Literal(" > ".join(e.section))))
        g.add((node, PGD.migration, Literal(e.is_migration)))
        g.add((node, PGD.text, Literal(e.text)))
        for name in mentioned:
            g.add((node, PGD.mentions, PARAMETER.subject_iri(name)))
        for commit in e.commits:
            g.add((node, PGD.citesCommit, URIRef(COMMIT_URL + commit)))
        g.add((node, PROV.wasDerivedFrom, add_span(g, e.provenance)))
        added += 1
    return added
