"""Command line for diagnostics.

    python -m pgdoctor.diagnostics upgrade --target 18.0 (--csv settings.csv | --dsn DSN) [--json]
    python -m pgdoctor.diagnostics agreement (--csv settings.csv | --dsn DSN)
    python -m pgdoctor.diagnostics sql        # the query to export with psql

Export without installing anything on the server side:

    psql -XAt -c "COPY ($(python -m pgdoctor.diagnostics sql)) TO STDOUT WITH CSV HEADER" \\
        > settings.csv
"""

from __future__ import annotations

import argparse
import sys
from dataclasses import replace
from pathlib import Path

from pgdoctor.core.versions import PgVersion, VersionSyntaxError
from pgdoctor.diagnostics.agreement import agreement
from pgdoctor.diagnostics.render import agreement_markdown, upgrade_json, upgrade_markdown
from pgdoctor.diagnostics.settings import (
    FILE_SETTINGS_SQL,
    SNAPSHOT_SQL,
    ServerSnapshot,
    read_csv,
    read_file_settings_csv,
)
from pgdoctor.diagnostics.upgrade import Severity, upgrade_report
from pgdoctor.kg.store import GraphStore

DEFAULT_GRAPH = Path("data/build/pgdoctor.nt")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pgdoctor.diagnostics")
    sub = parser.add_subparsers(dest="command", required=True)
    q = sub.add_parser("sql", help="print the snapshot query")
    q.add_argument("--file-settings", action="store_true", help="the pg_file_settings query")
    for name in ("upgrade", "agreement"):
        p = sub.add_parser(name)
        source = p.add_mutually_exclusive_group(required=True)
        source.add_argument("--csv", type=Path, help="psql CSV export of the snapshot query")
        source.add_argument("--dsn", help="libpq connection string (needs the 'live' extra)")
        p.add_argument("--graph", type=Path, default=DEFAULT_GRAPH)
        if name == "upgrade":
            p.add_argument(
                "--file-settings",
                type=Path,
                help="psql CSV export of the pg_file_settings query (checks written values)",
            )
            p.add_argument("--target", required=True, help="version to upgrade to, e.g. 18.0")
            p.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    if args.command == "sql":
        print(FILE_SETTINGS_SQL if args.file_settings else SNAPSHOT_SQL)
        return 0
    try:
        snapshot = _snapshot(args.csv, args.dsn)
        if getattr(args, "file_settings", None) is not None:
            snapshot = replace(snapshot, file_settings=read_file_settings_csv(args.file_settings))
        store = GraphStore.from_ntriples([args.graph])
        if args.command == "agreement":
            sys.stdout.write(agreement_markdown(agreement(store, snapshot), str(snapshot.version)))
            return 0
        report = upgrade_report(store, snapshot, PgVersion.parse(args.target))
    except (OSError, ValueError, VersionSyntaxError, RuntimeError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    sys.stdout.write(upgrade_json(report) if args.json else upgrade_markdown(report))
    # Non-zero when something blocks the upgrade, for use in scripts.
    return 1 if any(f.severity is Severity.BLOCKING for f in report.findings) else 0


def _snapshot(csv: Path | None, dsn: str | None) -> ServerSnapshot:
    if csv is not None:
        return read_csv(csv)
    from pgdoctor.diagnostics.connect import snapshot_from_dsn

    return snapshot_from_dsn(dsn or "")


if __name__ == "__main__":
    sys.exit(main())
