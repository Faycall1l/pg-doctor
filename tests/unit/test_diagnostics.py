from pathlib import Path

import pytest
from support import small_store

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.agreement import agreement
from pgdoctor.diagnostics.facts import Fact, Status, coverage, parameter_facts
from pgdoctor.diagnostics.settings import ServerSnapshot, read_csv
from pgdoctor.diagnostics.upgrade import Kind, Severity, UpgradeReport, upgrade_report
from pgdoctor.diagnostics.values import CONTEXTS, same_value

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


# --- value comparison -----------------------------------------------------------


@pytest.mark.parametrize(
    ("graph", "server", "expected"),
    [
        ("0.9", "0.9", True),
        ("0.5", "0.9", False),
        ("1024", "1024", True),
        ("64 * 1024", "65536", True),
        ("-1", "-1", True),
        ("true", "on", True),
        ("false", "on", False),
        ('"pg_catalog.simple"', "pg_catalog.simple", True),
        ('"%m [%p] "', "%m [%p] ", True),
        ('""', None, True),  # psql writes NULL and '' alike
        ("NULL", None, True),  # a NULL pointer boot value
        ("NULL", "/tmp", False),
        ("0700", "448", True),  # C octal literal
        ("0", "0", True),
        ("0.005", "0.005", True),
        ("WAL_LEVEL_REPLICA", "replica", None),
        ("DEFAULT_PGSOCKET_DIR", "/tmp", None),
        ("1024", "abc", None),
    ],
)
def test_same_value(graph: str, server: str | None, expected: bool | None) -> None:
    assert same_value(graph, server) is expected


def test_contexts_cover_every_guc_context() -> None:
    assert set(CONTEXTS.values()) == {
        "internal", "postmaster", "sighup", "superuser-backend", "backend", "superuser", "user",
    }  # fmt: skip


# --- upgrade report -----------------------------------------------------------------


def setting(name: str, source: str = "default", **kw: object) -> dict[str, object]:
    row: dict[str, object] = {
        "server_version_num": "90624", "name": name, "setting": "x", "unit": "",
        "boot_val": "x", "source": source, "context": "sighup", "vartype": "integer",
        "pending_restart": "f",
    }  # fmt: skip
    return {**row, **kw}


def report_for(*rows: dict[str, object], target: str = "18.7") -> UpgradeReport:
    snap = ServerSnapshot.from_rows(rows)
    return upgrade_report(small_store(), snap, PgVersion.parse(target))


def test_removed_parameter_set_in_a_file_blocks_startup() -> None:
    r = report_for(setting("wal_keep_segments", "configuration file"))
    (f,) = r.findings
    assert (f.kind, f.severity) == (Kind.REMOVED, Severity.BLOCKING)
    assert "will not start" in f.detail
    assert f.sources


def test_removed_parameter_left_at_default_is_information() -> None:
    (f,) = report_for(setting("wal_keep_segments")).findings
    assert (f.kind, f.severity) == (Kind.REMOVED, Severity.INFO)


def test_changes_at_unread_releases_are_uncertain() -> None:
    (f,) = report_for(setting("wal_keep_segments"), target="12.0").findings
    assert f.kind is Kind.UNCERTAIN
    assert "9.6.24" in f.detail


def test_symbolic_default_changes_are_not_claimed_as_changes() -> None:
    # update_process_title: platform-dependent at 9.6.24 (no single value),
    # a macro at 18.7; nothing comparable, so no finding.
    assert report_for(setting("update_process_title")).findings == ()


def test_custom_and_unknown_settings_are_counted_not_checked() -> None:
    r = report_for(setting("wal_keep_size"), setting("pg_stat_statements.max"), setting("nope_x"))
    assert r.custom == ("pg_stat_statements.max",)
    assert r.not_in_graph == ("nope_x",)


def test_pending_restart_is_reported() -> None:
    r = report_for(setting("trace_locks", "configuration file", pending_restart="t"))
    assert [f.kind for f in r.findings] == [Kind.PENDING_RESTART]


def test_versions_must_be_covered_and_ordered() -> None:
    with pytest.raises(ValueError, match="outside the graph"):
        report_for(setting("wal_keep_size"), target="20.0")
    with pytest.raises(ValueError, match="not after"):
        report_for(setting("wal_keep_size"), target="9.6.24")


# --- agreement with the server ------------------------------------------------------


def test_agreement_counts_and_lists_disagreements() -> None:
    rows = [
        setting("wal_keep_size", server_version_num="180007", boot_val="0", context="sighup"),
        setting("trace_locks", server_version_num="180007", boot_val="on", context="superuser"),
    ]
    a = agreement(small_store(), ServerSnapshot.from_rows(rows))
    assert a.rate("exists") == 1.0
    found = {(d.parameter, d.aspect) for d in a.disagreements}
    # trace_locks defaults to false in the source; this server row claims on.
    assert ("trace_locks", "bootValue") in found
    assert ("wal_keep_size", "bootValue") not in found
    assert all(d.sources for d in a.disagreements)


def test_uncertain_facts_are_not_comparable() -> None:
    rows = [setting("wal_keep_segments", server_version_num="120000")]
    a = agreement(small_store(), ServerSnapshot.from_rows(rows))
    assert a.counts["exists"]["not_comparable"] == 1
    assert a.rate("exists") is None


# --- command line ------------------------------------------------------------------


def test_cli_upgrade_json_and_exit_code(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    import json

    from support import small

    from pgdoctor.diagnostics.__main__ import main

    graph = tmp_path / "g.nt"
    small().serialize(graph, format="nt", encoding="utf-8")
    csv = tmp_path / "s.csv"
    csv.write_text(
        "server_version_num,name,setting,unit,boot_val,source,context,vartype,pending_restart\n"
        "90624,wal_keep_segments,64,,0,configuration file,sighup,integer,f\n"
    )
    args = ["upgrade", "--csv", str(csv), "--graph", str(graph), "--target", "18.7", "--json"]
    assert main(args) == 1  # blocking finding
    data = json.loads(capsys.readouterr().out)
    assert [(f["kind"], f["severity"]) for f in data["findings"]] == [("removed", "blocking")]
    assert main(["upgrade", "--csv", str(csv), "--graph", str(graph), "--target", "25.0"]) == 2
