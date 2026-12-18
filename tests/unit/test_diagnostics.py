from pathlib import Path

import pytest
from support import small_store

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.facts import Fact, Status, coverage, parameter_facts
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


# --- graph facts ----------------------------------------------------------------


def facts_at(version: str, *names: str) -> dict[str, dict[str, Fact]]:
    return parameter_facts(small_store(), names, PgVersion.parse(version))


def test_known_facts_carry_values_and_sources() -> None:
    f = facts_at("9.6.24", "wal_keep_segments")["wal_keep_segments"]
    assert {a: (x.status, x.value) for a, x in f.items()} == {
        "exists": (Status.KNOWN, "true"),
        "bootValue": (Status.KNOWN, "0"),
        "context": (Status.KNOWN, "PGC_SIGHUP"),
    }
    assert all(
        s.startswith("https://github.com/postgres/postgres/blob/") for s in f["exists"].sources
    )


def test_facts_between_runs_are_uncertain() -> None:
    # The small graph reads 9.6.24 and 18.7: wal_keep_segments is gone at 18.7,
    # so at 12.0 its presence changed at a release the graph did not read.
    exists = facts_at("12.0", "wal_keep_segments")["wal_keep_segments"]["exists"]
    assert (exists.status, exists.value, exists.after) == (Status.UNCERTAIN, "true", "false")


def test_build_dependent_defaults_have_no_single_value() -> None:
    # At 9.6.24 the default depends on the platform (#ifdef alternatives).
    f = facts_at("9.6.24", "update_process_title")["update_process_title"]
    assert f["bootValue"].value is None
    later = facts_at("18.7", "update_process_title")["update_process_title"]
    assert later["bootValue"].value == "DEFAULT_UPDATE_PROCESS_TITLE"


def test_unknown_parameters_are_absent() -> None:
    assert facts_at("18.7", "no_such_parameter") == {}
    assert coverage(small_store()) == (PgVersion.parse("9.6.24"), PgVersion.parse("19.0"))
