from pathlib import Path

import pytest

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.history import Known, lookup
from pgdoctor.kg.snapshots import (
    Entity,
    Snapshot,
    SnapshotError,
    build_histories,
    guc_entities,
    sqlstate_entities,
)
from pgdoctor.sources.errcodes import ERRCODES_PATH, parse_errcodes
from pgdoctor.sources.guc import GUC_C_PATHS, GUC_DAT_PATH, parse_guc

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"


def v(s: str) -> PgVersion:
    return PgVersion.parse(s)


def errcodes(ref: str) -> Snapshot:
    text = (FIXTURES / f"errcodes.txt.{ref}").read_text()
    entities = sqlstate_entities(parse_errcodes(text, ref))
    return Snapshot(PgVersion.from_tag(ref), Provenance(ERRCODES_PATH, ref), entities)


def gucs(ref: str, path: str) -> Snapshot:
    text = (FIXTURES / f"{Path(path).name}.{ref}").read_text()
    entities = guc_entities(parse_guc(text, ref, path))
    return Snapshot(PgVersion.from_tag(ref), Provenance(path, ref), entities)


def test_sqlstate_aliases_merge_into_one_entity() -> None:
    e = errcodes("REL_17_2").entities["2202E"]
    assert e.attributes["condition"] == "array_subscript_error"
    assert e.attributes["section_title"] == "Data Exception"
    macros = {k for k in e.attributes if k.startswith("macro:")}
    assert macros == {"macro:ERRCODE_ARRAY_ELEMENT_ERROR", "macro:ERRCODE_ARRAY_SUBSCRIPT_ERROR"}
    assert (
        "ARRAY_SUBSCRIPT_ERROR"
        in (FIXTURES / "errcodes.txt.REL_17_2")
        .read_text()
        .splitlines()[e.evidence.line_start - 1]
        .upper()
    )


def test_sqlstate_histories_on_real_files() -> None:
    h = build_histories([errcodes("REL9_6_24"), errcodes("REL_17_2")])
    added = h["2203A"]
    assert [(r.value, str(r.first.version)) for r in added.presence] == [
        (False, "9.6.24"),
        (True, "17.2"),
    ]
    # Absence is evidenced by the whole file, presence by the entry's line.
    assert added.presence[0].first.evidence == Provenance(ERRCODES_PATH, "REL9_6_24")
    assert not added.presence[1].first.evidence.is_whole_file


def test_guc_histories_across_three_formats() -> None:
    h = build_histories(
        [
            gucs("REL9_6_24", GUC_C_PATHS[0]),
            gucs("REL_18_7", GUC_C_PATHS[1]),
            gucs("REL_19_0", GUC_DAT_PATH),
        ]
    )
    removed = h["wal_keep_segments"].presence
    assert [r.value for r in removed] == [True, False]
    assert removed[0].after == v("18.7")

    # Context of wal_receiver_timeout changed between 18.7 and 19.0.
    ctx = h["wal_receiver_timeout"].attributes["context"]
    assert [(r.value, str(r.first.version)) for r in ctx] == [
        ("PGC_SIGHUP", "9.6.24"),
        ("PGC_USERSET", "19.0"),
    ]
    at_18 = lookup(ctx, v("18.7"))
    assert isinstance(at_18, Known)
    assert at_18.value == "PGC_SIGHUP"
    assert at_18.run.last.evidence.ref == "REL_18_7"


def test_attribute_observed_only_where_present() -> None:
    ev = Provenance.lines("f", "r", 1)
    snaps = [
        Snapshot(v("12"), Provenance("f", "REL_12_0"), {"x": Entity({"a": 1}, ev)}),
        Snapshot(v("13"), Provenance("f", "REL_13_0"), {}),
        Snapshot(v("14"), Provenance("f", "REL_14_0"), {"x": Entity({"a": 1}, ev)}),
    ]
    h = build_histories(snaps)["x"]
    assert [r.value for r in h.presence] == [True, False, True]
    assert len(h.attributes["a"]) == 1  # the gap at 13 is not an observation


def test_duplicate_snapshot_versions_rejected() -> None:
    with pytest.raises(SnapshotError):
        build_histories(
            [
                Snapshot(v("12"), Provenance("f", "a"), {}),
                Snapshot(v("12.0"), Provenance("f", "b"), {}),
            ]
        )


def test_snapshot_source_must_be_a_whole_file() -> None:
    with pytest.raises(SnapshotError, match="whole file"):
        Snapshot(v("12"), Provenance.lines("f", "REL_12_0", 3), {})


def test_duplicate_guc_rejected() -> None:
    text = (FIXTURES / "guc_parameters.dat.REL_19_0").read_text()
    params = parse_guc(text, "REL_19_0", GUC_DAT_PATH)
    with pytest.raises(SnapshotError, match="defined twice"):
        guc_entities([params[0], params[0]])


def test_flag_members_have_their_own_history() -> None:
    h = build_histories([gucs("REL_18_7", GUC_C_PATHS[1]), gucs("REL_19_0", GUC_DAT_PATH)])
    flag = h["standard_conforming_strings"].attributes["flag:GUC_NOT_IN_SAMPLE"]
    assert [(r.value, str(r.first.version)) for r in flag] == [(None, "18.7"), (True, "19.0")]
