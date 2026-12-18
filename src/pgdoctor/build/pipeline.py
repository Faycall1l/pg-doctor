"""The build pipeline, from a pinned manifest to a validated RDF graph."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from rdflib import Graph

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.release import Release
from pgdoctor.fetch.cache import ArtifactCache
from pgdoctor.kg.rdf import add_histories, add_releases, new_graph
from pgdoctor.kg.snapshots import (
    Snapshot,
    build_histories,
    default_entities,
    guc_entities,
    sqlstate_entities,
)
from pgdoctor.kg.vocab import PARAMETER, SQLSTATE
from pgdoctor.sources.errcodes import ERRCODES_PATH, parse_errcodes
from pgdoctor.sources.guc import GUC_PATHS_BY_PRECEDENCE, parse_guc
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


@dataclass(frozen=True, slots=True)
class Snapshots:
    """One snapshot of each kind per release."""

    parameters: list[Snapshot]
    defaults: list[Snapshot]
    sqlstates: list[Snapshot]
    unresolved: dict[str, list[str]]


def snapshots(cache: ArtifactCache, releases: Sequence[Release]) -> Snapshots:
    """Parameter, resolved-default and SQLSTATE snapshots of every release."""
    params, defaults, codes = [], [], []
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
        entities, missing = default_entities(records, _symbols(cache, r))
        defaults.append(Snapshot(r.version, Provenance(path, r.tag), entities))
        for name in missing:
            unresolved.setdefault(name, []).append(r.tag)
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
    return Snapshots(params, defaults, codes, unresolved)


def _symbols(cache: ArtifactCache, release: Release) -> SymbolTable:
    """Definitions from the release's symbol files; files it lacks are skipped."""
    table = SymbolTable()
    for path in SYMBOL_PATHS:
        artifact = cache.get(release.commit, path)
        if artifact is not None:
            table.add(*parse_symbols(artifact.text, release.tag, path))
    return table


def build_graph(cache: ArtifactCache, releases: Sequence[Release]) -> BuildResult:
    snaps = snapshots(cache, releases)
    param_histories = build_histories(snaps.parameters)
    code_histories = build_histories(snaps.sqlstates)
    g = new_graph()
    add_releases(g, releases)
    add_histories(g, PARAMETER, param_histories, releases)
    # Presence of parameters is stated by the GUC tables, not by the defaults.
    add_histories(g, PARAMETER, build_histories(snaps.defaults), releases, presence=False)
    add_histories(g, SQLSTATE, code_histories, releases)
    return BuildResult(g, len(param_histories), len(code_histories), snaps.unresolved)
