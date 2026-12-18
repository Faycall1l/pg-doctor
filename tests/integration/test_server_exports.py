"""The built graph against pg_settings exported from stock postgres images.

The exports live in bench/servers (see its README). These tests need the built
graph, which is not in the repository, and skip without it.
"""

from pathlib import Path

import pytest

from pgdoctor.diagnostics.agreement import agreement
from pgdoctor.diagnostics.settings import ServerSnapshot, read_csv
from pgdoctor.diagnostics.upgrade import Kind, upgrade_report
from pgdoctor.kg.store import GraphStore

ROOT = Path(__file__).parents[2]
GRAPH = ROOT / "data" / "build" / "pgdoctor.nt"
EXPORTS = sorted((ROOT / "bench" / "servers").glob("settings-*.csv"))

# Debian's packages patch this parameter in; it is not in the PostgreSQL tree.
DISTRIBUTION_PATCHES = {"extension_destdir"}
# The images rewrite DEFAULT_PGSOCKET_DIR in pg_config_manual.h before building
# (docker-library/postgres Dockerfiles, "matching Debian").
PATCHED_DEFAULTS = {("unix_socket_directories", "default")}

pytestmark = pytest.mark.skipif(not GRAPH.exists(), reason="build the graph first")


@pytest.fixture(scope="module")
def store() -> GraphStore:
    return GraphStore.from_ntriples([GRAPH])


def _load(tag: str) -> ServerSnapshot:
    return read_csv(ROOT / "bench" / "servers" / f"settings-{tag}.csv")


@pytest.mark.parametrize("path", EXPORTS, ids=lambda p: p.stem)
def test_graph_agrees_with_stock_servers(store: GraphStore, path: Path) -> None:
    result = agreement(store, read_csv(path))
    assert {(d.parameter, d.aspect) for d in result.disagreements} <= PATCHED_DEFAULTS
    assert set(result.not_in_graph) <= DISTRIBUTION_PATCHES


def test_removed_parameters_match_the_newer_server(store: GraphStore) -> None:
    old, new = _load("12"), _load("18")
    report = upgrade_report(store, old, new.version)
    removed = {f.parameter for f in report.findings if f.kind is Kind.REMOVED}
    renamed = {f.parameter for f in report.findings if f.kind is Kind.RENAMED}
    actual = {s.name for s in old.settings} - {s.name for s in new.settings}
    assert removed | renamed == actual - DISTRIBUTION_PATCHES
    # 18 still accepts the old name and maps it to ssl_groups.
    assert renamed == {"ssl_ecdh_curve"}


def test_default_changes_match_the_newer_server(store: GraphStore) -> None:
    old, new = _load("12"), _load("18")
    report = upgrade_report(store, old, new.version)
    predicted = {f.parameter for f in report.findings if f.kind is Kind.DEFAULT_CHANGED}
    after = {s.name: s.boot_val for s in new.settings}
    actual = {
        s.name
        for s in old.settings
        if s.is_default and s.name in after and s.boot_val != after[s.name]
    } - {"server_version", "server_version_num"}  # the release itself
    assert predicted == actual
