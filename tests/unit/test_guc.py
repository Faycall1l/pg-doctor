from functools import cache
from pathlib import Path

import pytest

from pgdoctor.sources.guc import (
    GUC_C_PATHS,
    GUC_DAT_PATH,
    Alternative,
    Expr,
    GucParameter,
    GucSyntaxError,
    GucType,
    parse_guc,
    parse_guc_dat,
    parse_old_names,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"
FILES = {
    "REL9_6_24": GUC_C_PATHS[0],
    "REL_18_7": GUC_C_PATHS[1],
    "REL_19_0": GUC_DAT_PATH,
}


@cache
def load(ref: str) -> dict[str, GucParameter]:
    path = FILES[ref]
    text = (FIXTURES / f"{Path(path).name}.{ref}").read_text()
    params = parse_guc(text, ref, path)
    by_name = {p.name: p for p in params}
    assert len(by_name) == len(params), "duplicate parameter names"
    return by_name


@pytest.mark.parametrize(
    ("ref", "count"), [("REL9_6_24", 277), ("REL_18_7", 419), ("REL_19_0", 439)]
)
def test_parameter_counts(ref: str, count: int) -> None:
    assert len(load(ref)) == count


def test_wal_keep_example() -> None:
    old = load("REL9_6_24")["wal_keep_segments"]
    assert (old.type, old.context, old.group) == (GucType.INT, "PGC_SIGHUP", "REPLICATION_SENDING")
    assert (old.boot_val.text, old.min, old.max) == ("0", Expr.of("0"), Expr.of("INT_MAX"))
    new = load("REL_18_7")["wal_keep_size"]
    assert new.flags == {"GUC_UNIT_MB"}
    assert "wal_keep_segments" not in load("REL_18_7")


def test_provenance_points_at_the_entry() -> None:
    p = load("REL_18_7")["wal_keep_size"]
    lines = (FIXTURES / "guc_tables.c.REL_18_7").read_text().splitlines()
    span = lines[p.provenance.line_start - 1 : p.provenance.line_end]
    assert span[0].strip() == "{"
    assert '"wal_keep_size"' in span[1]
    assert span[-1].strip() == "},"


def test_entry_level_build_condition() -> None:
    p = load("REL9_6_24")["trace_locks"]
    assert p.build_condition == "defined(LOCK_DEBUG)"
    assert load("REL9_6_24")["work_mem"].build_condition is None


def test_value_level_alternatives() -> None:
    boot = load("REL9_6_24")["update_process_title"].boot_val
    assert boot.text is None
    assert set(boot.alternatives) == {
        Alternative("defined(WIN32)", "false"),
        Alternative("!defined(WIN32)", "true"),
    }


def test_function_call_bound_with_commas() -> None:
    p = load("REL_18_7")["min_dynamic_shared_memory"]
    assert p.max is not None
    assert p.max.text == "( int ) Min ( ( size_t ) INT_MAX , SIZE_MAX / ( 1024 * 1024 ) )"


def test_enum_and_string_fields() -> None:
    e = load("REL_18_7")["client_min_messages"]
    assert (e.type, e.boot_val.text, e.enum_options) == (
        GucType.ENUM,
        "NOTICE",
        "client_message_level_options",
    )
    s = load("REL_19_0")["search_path"]
    assert s.boot_val.text == '"\\"$user\\", public"'


def test_c_and_dat_readers_agree() -> None:
    """Parameters unchanged between 18.7 and 19.0 must parse identically.

    The listed differences are real upstream changes in 19, checked by hand
    against the two files.
    """
    known_changes = {
        "log_min_messages",  # became a list-valued string
        "wal_receiver_timeout",  # context PGC_SIGHUP -> PGC_USERSET
        "standard_conforming_strings",  # gained GUC_NOT_IN_SAMPLE
        "huge_page_size",  # max INT_MAX -> MAX_KILOBYTES
        "max_sync_workers_per_subscription",  # description reworded
        "log_autovacuum_min_duration",  # description reworded
        "idle_replication_slot_timeout",  # long_desc added
        "io_max_concurrency",  # long_desc added
        "wal_sender_timeout",  # long_desc added
    }
    a, b = load("REL_18_7"), load("REL_19_0")
    fields = ("type", "context", "group", "short_desc", "long_desc", "flags", "enum_options")
    mismatched = {
        n for n in a.keys() & b.keys() if any(getattr(a[n], f) != getattr(b[n], f) for f in fields)
    }
    assert mismatched <= known_changes, mismatched - known_changes


def test_dat_descriptions_are_c_string_bodies() -> None:
    assert (
        load("REL_19_0")["backslash_quote"].short_desc
        == load("REL_18_7")["backslash_quote"].short_desc
    )


def test_dat_ifdef() -> None:
    conditioned = {p.name for p in load("REL_19_0").values() if p.build_condition}
    assert "trace_locks" in conditioned


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("[ { name => 'x' } ]", "missing"),
        ("[ { name => 'x', type => 'blob', context => 'c', group => 'g', "
         "short_desc => 's', boot_val => '0' } ]", "unknown type"),
        ("[ { name => x } ]", "quoted"),
        ("[ { name => 'x', name => 'y' } ]", "duplicate"),
        ("[ { name 'x' } ]", "expected '=>'"),
    ],
)  # fmt: skip
def test_dat_malformed(text: str, message: str) -> None:
    with pytest.raises(GucSyntaxError, match=message):
        parse_guc_dat(text, "REL_19_0")


def test_unknown_path() -> None:
    with pytest.raises(ValueError, match="not a GUC definition file"):
        parse_guc("", "REL_17_2", "src/other.c")


def test_old_names_of_guc_c() -> None:
    text = (FIXTURES / "guc.c.REL9_6_24").read_text()
    pairs = parse_old_names(text, "REL9_6_24")
    assert [(p.old, p.current) for p in pairs] == [
        ("sort_mem", "work_mem"),
        ("vacuum_mem", "maintenance_work_mem"),
    ]
    assert pairs[0].provenance.url.endswith("guc.c#L3836")
    assert parse_old_names("int x;", "REL9_6_24") == []
