"""What a server reports about its settings: a read of `pg_settings`, and
optionally of `pg_file_settings`.

SNAPSHOT_SQL is what diagnostics need from a server (ADR-0006). It can run
through `diagnostics.connect`, or offline with psql, which writes the CSV that
`read_csv` reads:

    psql -XAt -c "COPY (<SNAPSHOT_SQL>) TO STDOUT WITH CSV HEADER" > settings.csv

FILE_SETTINGS_SQL adds the values as written in the configuration files.
pg_settings shows a value after parsing (`password_encryption = on` reads as
md5 in 12), and only the written text tells whether a newer release still
accepts it. The view is readable by superusers and members of
pg_read_all_settings; without it, values are not checked.
"""

from __future__ import annotations

import csv
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path

from pgdoctor.core.versions import PgVersion

__all__ = [
    "BUILD_CONSTANTS",
    "COLUMNS",
    "FILE_COLUMNS",
    "FILE_SETTINGS_SQL",
    "SNAPSHOT_SQL",
    "FileSetting",
    "ServerSetting",
    "ServerSnapshot",
    "read_csv",
    "read_file_settings_csv",
]

COLUMNS = (
    "server_version_num",
    "name",
    "setting",
    "unit",
    "boot_val",
    "source",
    "context",
    "vartype",
    "pending_restart",
)

# pending_restart exists from 9.5; every version the graph covers has it.
SNAPSHOT_SQL = (
    "SELECT current_setting('server_version_num') AS server_version_num, "
    "name, setting, unit, boot_val, source, context, vartype, pending_restart "
    "FROM pg_settings ORDER BY name"
)


FILE_COLUMNS = ("sourcefile", "sourceline", "name", "setting", "applied", "error")
FILE_SETTINGS_SQL = (
    "SELECT sourcefile, sourceline, name, setting, applied, error "
    "FROM pg_file_settings ORDER BY seqno"
)


@dataclass(frozen=True, slots=True)
class FileSetting:
    """One line of a configuration file, as pg_file_settings reports it."""

    sourcefile: str | None
    sourceline: int | None
    name: str
    setting: str | None
    applied: bool
    error: str | None

    @classmethod
    def from_row(cls, r: Mapping[str, object]) -> FileSetting:
        line = _text(r["sourceline"])
        return cls(
            sourcefile=_text(r["sourcefile"]),
            sourceline=int(line) if line is not None else None,
            name=str(r["name"]).lower(),  # parameter names are case-insensitive
            setting=_text(r["setting"]),
            applied=_flag(r["applied"]),
            error=_text(r["error"]),
        )


@dataclass(frozen=True, slots=True)
class ServerSetting:
    """One row of pg_settings, as the server reports it."""

    name: str
    setting: str | None
    unit: str | None
    boot_val: str | None
    source: str
    context: str
    vartype: str
    pending_restart: bool

    @property
    def is_default(self) -> bool:
        """Whether the value comes from the compiled-in default."""
        return self.source == "default"

    @property
    def is_custom(self) -> bool:
        """Extension or user-defined settings (`pg_stat_statements.max`)."""
        return "." in self.name


# Compile-time constants of the source that read-only parameters report
# (guc_tables.c: block_size is BLCKSZ, wal_block_size is XLOG_BLCKSZ).
BUILD_CONSTANTS = {"BLCKSZ": "block_size", "XLOG_BLCKSZ": "wal_block_size"}


@dataclass(frozen=True, slots=True)
class ServerSnapshot:
    version: PgVersion
    settings: tuple[ServerSetting, ...]
    # Empty when pg_file_settings was not read.
    file_settings: tuple[FileSetting, ...] = ()

    def written(self) -> dict[str, FileSetting]:
        """The line that takes effect for each name set in a file: the last one."""
        return {f.name: f for f in self.file_settings}

    def build_constants(self) -> dict[str, str]:
        """Values of BUILD_CONSTANTS for this server's build."""
        by_name = {s.name: s.setting for s in self.settings}
        return {
            constant: value
            for constant, name in BUILD_CONSTANTS.items()
            if (value := by_name.get(name)) is not None
        }

    @classmethod
    def from_rows(cls, rows: Iterable[Mapping[str, object]]) -> ServerSnapshot:
        """Build a snapshot from rows of SNAPSHOT_SQL (CSV or driver rows)."""
        rows = list(rows)
        if not rows:
            raise ValueError("no settings rows")
        numbers = {int(str(r["server_version_num"])) for r in rows}
        if len(numbers) != 1:
            raise ValueError(f"rows disagree on server_version_num: {sorted(numbers)}")
        settings = tuple(
            ServerSetting(
                name=str(r["name"]),
                setting=_text(r["setting"]),
                unit=_text(r["unit"]),
                boot_val=_text(r["boot_val"]),
                source=str(r["source"]),
                context=str(r["context"]),
                vartype=str(r["vartype"]),
                pending_restart=_flag(r["pending_restart"]),
            )
            for r in rows
        )
        return cls(PgVersion.from_server_version_num(numbers.pop()), settings)


def read_csv(path: Path) -> ServerSnapshot:
    """Read the CSV written by psql for SNAPSHOT_SQL."""
    with path.open(newline="") as f:
        reader = csv.DictReader(f)
        missing = set(COLUMNS).difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        return ServerSnapshot.from_rows(reader)


def read_file_settings_csv(path: Path) -> tuple[FileSetting, ...]:
    """Read the CSV written by psql for FILE_SETTINGS_SQL."""
    with path.open(newline="") as f:
        reader = csv.DictReader(f)
        missing = set(FILE_COLUMNS).difference(reader.fieldnames or ())
        if missing:
            raise ValueError(f"{path}: missing columns {sorted(missing)}")
        return tuple(FileSetting.from_row(r) for r in reader)


def _text(value: object) -> str | None:
    # psql writes SQL NULL as an empty CSV field.
    return None if value is None or value == "" else str(value)


def _flag(value: object) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("t", "true", "on", "1")
