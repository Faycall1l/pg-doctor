import pytest

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.history import Known, NotCovered, Observation, Uncertain, lookup, runs


def v(s: str) -> PgVersion:
    return PgVersion.parse(s)


def obs(*pairs: tuple[str, bool]) -> list[Observation[bool]]:
    return [Observation(v(ver), val, Provenance("f", v(ver).tag)) for ver, val in pairs]


# 22P07 as observed: back-patched into 14, 15 and 16 in minor releases.
BACKPATCHED = obs(
    ("13.23", False),
    ("14.0", False),
    ("14.25", True),
    ("15.0", False),
    ("15.20", True),
    ("16.0", False),
    ("16.16", True),
    ("17.0", True),
)


def test_runs_group_consecutive_equal_values() -> None:
    h = runs(BACKPATCHED)
    assert [(r.value, str(r.first.version), str(r.last.version)) for r in h] == [
        (False, "13.23", "14.0"),
        (True, "14.25", "14.25"),
        (False, "15.0", "15.0"),
        (True, "15.20", "15.20"),
        (False, "16.0", "16.0"),
        (True, "16.16", "17.0"),
    ]
    assert (h[1].before, h[1].after) == (v("14.0"), v("15.0"))
    assert h[0].before is None
    assert h[-1].after is None


def test_runs_sort_their_input() -> None:
    assert runs(reversed(BACKPATCHED)) == runs(BACKPATCHED)


def test_runs_reject_duplicate_versions() -> None:
    with pytest.raises(ValueError, match="same version"):
        runs(obs(("14.0", True), ("14.0", False)))


def test_lookup_known_inside_a_run() -> None:
    h = runs(BACKPATCHED)
    result = lookup(h, v("16.20"))
    assert isinstance(result, Known)
    assert result.value is True


def test_lookup_uncertain_in_a_gap_between_different_values() -> None:
    result = lookup(runs(BACKPATCHED), v("14.10"))
    assert isinstance(result, Uncertain)
    assert (result.earlier.value, result.later.value) == (False, True)


def test_lookup_outside_coverage() -> None:
    h = runs(BACKPATCHED)
    assert lookup(h, v("12.0")) == NotCovered(v("13.23"), v("17.0"))
    assert isinstance(lookup(h, v("17.1")), NotCovered)


def test_lookup_on_observed_boundaries() -> None:
    h = runs(BACKPATCHED)
    for version, expected in [("14.0", False), ("14.25", True), ("15.0", False)]:
        result = lookup(h, v(version))
        assert isinstance(result, Known)
        assert result.value is expected


def test_lookup_empty_history() -> None:
    with pytest.raises(ValueError, match="empty"):
        lookup([], v("17"))
