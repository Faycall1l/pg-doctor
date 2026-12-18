"""The build pipeline, from a pinned manifest to a validated RDF graph."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from rdflib import Graph

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.release import Release
from pgdoctor.fetch.cache import ArtifactCache
from pgdoctor.kg.notes import add_release_notes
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
from pgdoctor.kg.vocab import PARAMETER, SQLSTATE
from pgdoctor.sources.errcodes import ERRCODES_PATH, parse_errcodes
from pgdoctor.sources.guc import GUC_C_PATHS, GUC_PATHS_BY_PRECEDENCE, parse_guc, parse_old_names
from pgdoctor.sources.release_notes import (
    ReleaseNoteEntry,
    parse_release_notes,
    release_notes_path,
)
from pgdoctor.sources.symbols import SYMBOL_PATHS, SymbolTable, parse_symbols

__all__ = ["BuildError", "BuildResult", "Snapshots", "build_graph", "snapshots"]


class BuildError(RuntimeError):
    """A pinned release lacks a file the build needs."""


@dataclass(frozen=True, slots=True)
class BuildResult:
    graph: Graph
    parameters: int
    sqlstates: int
    # Symbols left in some resolved default, with the releases they occur in.
    unresolved: dict[str, list[str]]
    release_notes: int = 0  # entries kept (those naming a known parameter)


@dataclass(frozen=True, slots=True)
class Snapshots:
    """One snapshot of each kind per release."""

    parameters: list[Snapshot]
    defaults: list[Snapshot]
    old_names: list[Snapshot]
    enum_labels: list[Snapshot]
    sqlstates: list[Snapshot]
    unresolved: dict[str, list[str]]


def snapshots(cache: ArtifactCache, releases: Sequence[Release]) -> Snapshots:
    """Parameter, resolved-default and SQLSTATE snapshots of every release."""
    params, defaults, old_names, labels, codes = [], [], [], [], []
    unresolved: dict[str, list[str]] = {}
    for r in releases:
        guc = next(
            ((p, a) for p in GUC_PATHS_BY_PRECEDENCE if (a := cache.get(r.commit, p)) is not None),
            None,
        )
        if guc is None:
            raise BuildError(f"{r.tag}: no GUC definition file")
        path, artifact = guc
        records = parse_guc(artifact.text, r.tag, path)
        params.append(Snapshot(r.version, Provenance(path, r.tag), guc_entities(records)))
        symbols = _symbols(cache, r)
        entities, missing = default_entities(records, symbols)
        defaults.append(Snapshot(r.version, Provenance(path, r.tag), entities))
        labels.append(
            Snapshot(r.version, Provenance(path, r.tag), enum_label_entities(records, symbols))
        )
        for name in missing:
            unresolved.setdefault(name, []).append(r.tag)
        guc_c = cache.get(r.commit, GUC_C_PATHS[0])
        if guc_c is None:
            raise BuildError(f"{r.tag}: no {GUC_C_PATHS[0]}")
        old_names.append(
            Snapshot(
                r.version,
                Provenance(GUC_C_PATHS[0], r.tag),
                old_name_entities(parse_old_names(guc_c.text, r.tag)),
            )
        )
        errcodes = cache.get(r.commit, ERRCODES_PATH)
        if errcodes is None:
            raise BuildError(f"{r.tag}: no {ERRCODES_PATH}")
        codes.append(
            Snapshot(
                r.version,
                Provenance(ERRCODES_PATH, r.tag),
                sqlstate_entities(parse_errcodes(errcodes.text, r.tag)),
            )
        )
    return Snapshots(params, defaults, old_names, labels, codes, unresolved)


def _symbols(cache: ArtifactCache, release: Release) -> SymbolTable:
    """Definitions from the release's symbol files; files it lacks are skipped."""
    table = SymbolTable()
    for path in SYMBOL_PATHS:
        artifact = cache.get(release.commit, path)
        if artifact is not None:
            table.add(*parse_symbols(artifact.text, release.tag, path))
    return table


def release_notes(cache: ArtifactCache, releases: Sequence[Release]) -> list[ReleaseNoteEntry]:
    """Entries of every major's notes, read at its latest release in `releases`.

    A branch's notes file lists every release of its series up to the tag.
    """
    latest: dict[tuple[int, ...], Release] = {}
    for r in sorted(releases):
        latest[r.version.major] = r
    entries: list[ReleaseNoteEntry] = []
    for major, r in sorted(latest.items()):
        path = release_notes_path(major)
        artifact = cache.get(r.commit, path)
        if artifact is None:
            raise BuildError(f"{r.tag}: no {path}")
        entries += parse_release_notes(artifact.text, r.tag, path)
    return entries


def build_graph(cache: ArtifactCache, releases: Sequence[Release]) -> BuildResult:
    snaps = snapshots(cache, releases)
    param_histories = build_histories(snaps.parameters)
    code_histories = build_histories(snaps.sqlstates)
    g = new_graph()
    add_releases(g, releases)
    add_histories(g, PARAMETER, param_histories, releases)
    # Presence of parameters is stated by the GUC tables, not by the defaults.
    add_histories(g, PARAMETER, build_histories(snaps.defaults), releases, presence=False)
    add_histories(g, PARAMETER, build_histories(snaps.old_names), releases, presence=False)
    add_histories(g, PARAMETER, build_histories(snaps.enum_labels), releases, presence=False)
    add_histories(g, SQLSTATE, code_histories, releases)
    notes = add_release_notes(g, release_notes(cache, releases), set(param_histories))
    return BuildResult(g, len(param_histories), len(code_histories), snaps.unresolved, notes)
