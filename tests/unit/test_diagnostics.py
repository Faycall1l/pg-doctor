from pathlib import Path

import pytest

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.settings import ServerSnapshot, read_csv

FIXTURES = Path(__file__).parents[1] / "fixtures" / "diagnostics"


def snapshot() -> ServerSnapshot:
    return read_csv(FIXTURES / "settings-12.csv")


def test_read_csv() -> None:
    s = snapshot()
    assert s.version == PgVersion.parse("12.22")
    by_name = {x.name: x for x in s.settings}
    assert by_name["shared_buffers"].unit == "8kB"
    assert by_name["checkpoint_completion_target"].unit is None  # empty CSV field is NULL
    assert by_name["max_connections"].pending_restart
    assert by_name["wal_level"].is_default
    assert not by_name["wal_keep_segments"].is_default
    assert by_name["pg_stat_statements.max"].is_custom


def test_rows_must_agree_on_the_version() -> None:
    row = {
        "server_version_num": "120022", "name": "a", "setting": "1", "unit": "",
        "boot_val": "1", "source": "default", "context": "user", "vartype": "integer",
        "pending_restart": "f",
    }  # fmt: skip
    with pytest.raises(ValueError, match="disagree"):
        ServerSnapshot.from_rows([row, {**row, "server_version_num": "170002"}])
    with pytest.raises(ValueError, match="no settings"):
        ServerSnapshot.from_rows([])


def test_missing_columns_are_reported(tmp_path: Path) -> None:
    path = tmp_path / "s.csv"
    path.write_text("name,setting\nwork_mem,4096\n")
    with pytest.raises(ValueError, match="missing columns"):
        read_csv(path)
