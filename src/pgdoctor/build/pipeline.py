"""The build pipeline, from a pinned manifest to a validated RDF graph."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from rdflib import Graph

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.release import Release
from pgdoctor.fetch.cache import ArtifactCache
from pgdoctor.kg.rdf import add_histories, add_releases, new_graph
from pgdoctor.kg.snapshots import Snapshot, build_histories, guc_entities, sqlstate_entities
from pgdoctor.kg.vocab import PARAMETER, SQLSTATE
from pgdoctor.sources.errcodes import ERRCODES_PATH, parse_errcodes
from pgdoctor.sources.guc import GUC_PATHS_BY_PRECEDENCE, parse_guc

__all__ = ["BuildError", "BuildResult", "build_graph", "snapshots"]


class BuildError(RuntimeError):
    """A pinned release lacks a file the build needs."""


@dataclass(frozen=True, slots=True)
class BuildResult:
    graph: Graph
    parameters: int
    sqlstates: int


def snapshots(
    cache: ArtifactCache, releases: Sequence[Release]
) -> tuple[list[Snapshot], list[Snapshot]]:
    """Parameter and SQLSTATE snapshots, one of each per release."""
    params, codes = [], []
    for r in releases:
        guc = next(
            ((p, a) for p in GUC_PATHS_BY_PRECEDENCE if (a := cache.get(r.commit, p)) is not None),
            None,
        )
        if guc is None:
            raise BuildError(f"{r.tag}: no GUC definition file")
        path, artifact = guc
        params.append(
            Snapshot(
                r.version,
                Provenance(path, r.tag),
                guc_entities(parse_guc(artifact.text, r.tag, path)),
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
    return params, codes


def build_graph(cache: ArtifactCache, releases: Sequence[Release]) -> BuildResult:
    params, codes = snapshots(cache, releases)
    param_histories = build_histories(params)
    code_histories = build_histories(codes)
    g = new_graph()
    add_releases(g, releases)
    add_histories(g, PARAMETER, param_histories, releases)
    add_histories(g, SQLSTATE, code_histories, releases)
    return BuildResult(g, len(param_histories), len(code_histories))
