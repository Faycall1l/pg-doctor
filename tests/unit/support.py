"""Graphs built from the parser fixtures, shared by the kg and agent tests."""

import hashlib
from functools import cache
from pathlib import Path

from rdflib import Graph

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.release import Release
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.rdf import add_histories, add_releases, new_graph
from pgdoctor.kg.snapshots import (
    Snapshot,
    build_histories,
    default_entities,
    enum_label_entities,
    guc_entities,
    old_name_entities,
    sqlstate_entities,
)
from pgdoctor.kg.store import GraphStore
from pgdoctor.kg.vocab import PARAMETER, SQLSTATE
from pgdoctor.sources.errcodes import ERRCODES_PATH, parse_errcodes
from pgdoctor.sources.guc import GUC_C_PATHS, GUC_DAT_PATH, parse_guc, parse_old_names
from pgdoctor.sources.symbols import SymbolTable, parse_symbols

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"
GUC_FILES = {"REL9_6_24": GUC_C_PATHS[0], "REL_18_7": GUC_C_PATHS[1], "REL_19_0": GUC_DAT_PATH}
ERRCODE_REFS = ("REL9_6_24", "REL_17_2")


def release(tag: str) -> Release:
    return Release(PgVersion.from_tag(tag), tag, hashlib.sha1(tag.encode()).hexdigest())


RELEASES = [release(t) for t in sorted({*GUC_FILES, *ERRCODE_REFS}, key=PgVersion.from_tag)]


# A few entities covering every value kind: removal, build-dependent default,
# build-guarded parameter, flag gained, aliases, codes added after 9.6.
SMALL = {
    "wal_keep_segments",
    "wal_keep_size",
    "update_process_title",
    "trace_locks",
    "standard_conforming_strings",
    "2202E",
    "2203A",
    "22P07",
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
    params, defaults, old_names, labels = [], [], [], []
    for tag, path in GUC_FILES.items():
        text = (FIXTURES / f"{Path(path).name}.{tag}").read_text()
        records = parse_guc(text, tag, path)
        version, source = PgVersion.from_tag(tag), Provenance(path, tag)
        params.append(Snapshot(version, source, guc_entities(records)))
        # Only the GUC file itself is a fixture: macros from headers stay unresolved.
        symbols = SymbolTable()
        if path in GUC_C_PATHS:
            symbols.add(*parse_symbols(text, tag, path))
        defaults.append(Snapshot(version, source, default_entities(records, symbols)[0]))
        labels.append(Snapshot(version, source, enum_label_entities(records, symbols)))
        if path == GUC_C_PATHS[0]:  # only the 9.6.24 fixture is a guc.c
            names = old_name_entities(parse_old_names(text, tag))
            old_names.append(Snapshot(version, Provenance(path, tag), names))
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
    defaults = [_only(s, selected) for s in defaults]
    old_names = [_only(s, selected) for s in old_names]
    labels = [_only(s, selected) for s in labels]
    codes = [_only(s, selected) for s in codes]
    g = new_graph()
    add_releases(g, RELEASES)
    add_histories(g, PARAMETER, build_histories(params), RELEASES)
    add_histories(g, PARAMETER, build_histories(defaults), RELEASES, presence=False)
    add_histories(g, PARAMETER, build_histories(old_names), RELEASES, presence=False)
    add_histories(g, PARAMETER, build_histories(labels), RELEASES, presence=False)
    add_histories(g, SQLSTATE, build_histories(codes), RELEASES)
    return g


def small() -> Graph:
    return built(frozenset(SMALL))


def small_store() -> GraphStore:
    return GraphStore.from_ntriples([small().serialize(format="nt", encoding="utf-8")])
