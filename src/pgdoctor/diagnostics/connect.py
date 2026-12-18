"""Take a snapshot over a connection (optional dependency `psycopg`).

The session is opened read-only (`default_transaction_read_only=on`) with a
statement timeout, runs SNAPSHOT_SQL and, if the role may read it,
FILE_SETTINGS_SQL, and closes. Without psycopg, export the same queries with
psql and use `settings.read_csv` (ADR-0006).
"""

from __future__ import annotations

from dataclasses import replace

from pgdoctor.diagnostics.settings import (
    FILE_SETTINGS_SQL,
    SNAPSHOT_SQL,
    FileSetting,
    ServerSnapshot,
)

__all__ = ["OPTIONS", "snapshot_from_dsn"]

# libpq `options`: server settings for this session only.
OPTIONS = "-c default_transaction_read_only=on -c statement_timeout=10000"


def snapshot_from_dsn(dsn: str, connect_timeout: int = 10) -> ServerSnapshot:
    try:
        import psycopg
        from psycopg.rows import dict_row
    except ImportError as e:  # pragma: no cover - depends on the environment
        raise RuntimeError(
            "connecting needs psycopg (pip install 'pg-doctor[live]'); "
            "or export settings with psql and pass the CSV"
        ) from e
    with psycopg.connect(
        dsn,
        row_factory=dict_row,
        options=OPTIONS,
        connect_timeout=connect_timeout,
        application_name="pg-doctor",
    ) as conn:
        rows = conn.execute(SNAPSHOT_SQL).fetchall()
        conn.rollback()
        try:
            written = conn.execute(FILE_SETTINGS_SQL).fetchall()
        except psycopg.errors.InsufficientPrivilege:
            written = []  # values are then not checked
        conn.rollback()
    snapshot = ServerSnapshot.from_rows(rows)
    return replace(snapshot, file_settings=tuple(FileSetting.from_row(r) for r in written))
