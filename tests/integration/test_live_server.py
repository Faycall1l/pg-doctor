"""Against a real server: PGD_TEST_DSN=postgresql://... pytest -m live tests/integration"""

import os
from pathlib import Path

import pytest

from pgdoctor.diagnostics.agreement import agreement
from pgdoctor.diagnostics.connect import snapshot_from_dsn
from pgdoctor.kg.store import GraphStore

pytestmark = pytest.mark.live

GRAPH = Path(__file__).parents[2] / "data" / "build" / "pgdoctor.nt"


@pytest.fixture(scope="module")
def dsn() -> str:
    value = os.environ.get("PGD_TEST_DSN")
    if not value:
        pytest.skip("PGD_TEST_DSN is not set")
    return value


def test_snapshot_reads_settings(dsn: str) -> None:
    snap = snapshot_from_dsn(dsn)
    names = {s.name for s in snap.settings}
    assert {"work_mem", "shared_buffers", "max_connections"} <= names


def test_session_is_read_only(dsn: str) -> None:
    import psycopg

    from pgdoctor.diagnostics.connect import OPTIONS

    # A temporary table, so that nothing persists even if the setting failed.
    with (
        psycopg.connect(dsn, options=OPTIONS) as conn,
        pytest.raises(psycopg.errors.ReadOnlySqlTransaction),
    ):
        conn.execute("CREATE TEMP TABLE pgd_probe (x int)")


@pytest.mark.skipif(not GRAPH.exists(), reason="build the graph first")
def test_graph_agrees_with_the_server(dsn: str) -> None:
    a = agreement(GraphStore.from_ntriples([GRAPH]), snapshot_from_dsn(dsn))
    assert a.rate("context") == 1.0
    assert a.rate("exists") == 1.0
