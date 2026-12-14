from pathlib import Path

import pytest

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.history import Known, lookup
from pgdoctor.kg.snapshots import (
    Entity,
    SnapshotError,
    build_histories,
    guc_entities,
    sqlstate_entities,
)
from pgdoctor.sources.errcodes import parse_errcodes
from pgdoctor.sources.guc import GUC_C_PATHS, GUC_DAT_PATH, parse_guc

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"


def v(s: str) -> PgVersion:
    return PgVersion.parse(s)


def errcodes(ref: str) -> dict[str, Entity]:
    return sqlstate_entities(parse_errcodes((FIXTURES / f"errcodes.txt.{ref}").read_text(), ref))


def gucs(ref: str, path: str) -> dict[str, Entity]:
    text = (FIXTURES / f"{Path(path).name}.{ref}").read_text()
    return guc_entities(parse_guc(text, ref, path))


def test_sqlstate_aliases_merge_into_one_entity() -> None:
    e = errcodes("REL_17_2")["2202E"]
    assert e.attributes["condition"] == "array_subscript_error"
    assert e.attributes["macros"] == {
        "ERRCODE_ARRAY_ELEMENT_ERROR",
        "ERRCODE_ARRAY_SUBSCRIPT_ERROR",
    }
    assert (
        "ARRAY_SUBSCRIPT_ERROR"
        in (FIXTURES / "errcodes.txt.REL_17_2")
        .read_text()
        .splitlines()[e.evidence.line_start - 1]
        .upper()
    )


def test_sqlstate_histories_on_real_files() -> None:
    h = build_histories([(v("9.6.24"), errcodes("REL9_6_24")), (v("17.2"), errcodes("REL_17_2"))])
    added = h["2203A"]
    assert [(r.value, str(r.first.version)) for r in added.presence] == [
        (False, "9.6.24"),
        (True, "17.2"),
    ]
    assert added.presence[0].first.evidence is None
    assert added.presence[1].first.evidence is not None


def test_guc_histories_across_three_formats() -> None:
    h = build_histories(
        [
            (v("9.6.24"), gucs("REL9_6_24", GUC_C_PATHS[0])),
            (v("18.7"), gucs("REL_18_7", GUC_C_PATHS[1])),
            (v("19.0"), gucs("REL_19_0", GUC_DAT_PATH)),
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
    assert at_18.run.last.evidence is not None
    assert at_18.run.last.evidence.ref == "REL_18_7"


def test_attribute_observed_only_where_present() -> None:
    ev = Provenance("f", "r", 1, 1)
    snaps = [
        (v("12"), {"x": Entity({"a": 1}, ev)}),
        (v("13"), {}),
        (v("14"), {"x": Entity({"a": 1}, ev)}),
    ]
    h = build_histories(snaps)["x"]
    assert [r.value for r in h.presence] == [True, False, True]
    assert len(h.attributes["a"]) == 1  # the gap at 13 is not an observation


def test_duplicate_snapshot_versions_rejected() -> None:
    with pytest.raises(SnapshotError):
        build_histories([(v("12"), {}), (v("12.0"), {})])


def test_duplicate_guc_rejected() -> None:
    text = (FIXTURES / "guc_parameters.dat.REL_19_0").read_text()
    params = parse_guc(text, "REL_19_0", GUC_DAT_PATH)
    with pytest.raises(SnapshotError, match="defined twice"):
        guc_entities([params[0], params[0]])
