import pytest

from pgdoctor.core.versions import PgVersion, VersionRange, VersionSyntaxError


@pytest.mark.parametrize(
    ("text", "major", "minor"),
    [
        ("17", (17,), 0),
        ("17.2", (17,), 2),
        ("10.0", (10,), 0),
        ("9.6", (9, 6), 0),
        ("9.6.24", (9, 6), 24),
        (" 13.4 ", (13,), 4),
    ],
)
def test_parse(text: str, major: tuple[int, ...], minor: int) -> None:
    v = PgVersion.parse(text)
    assert (v.major, v.minor) == (major, minor)


@pytest.mark.parametrize("text", ["", "9", "17.2.1", "v17", "17.x", "-1"])
def test_parse_rejects(text: str) -> None:
    with pytest.raises(VersionSyntaxError):
        PgVersion.parse(text)


@pytest.mark.parametrize(
    ("tag", "expected"),
    [("REL_17_2", "17.2"), ("REL_10_0", "10.0"), ("REL9_6_24", "9.6.24"), ("REL_9_6_24", "9.6.24")],
)
def test_from_tag(tag: str, expected: str) -> None:
    assert str(PgVersion.from_tag(tag)) == expected


@pytest.mark.parametrize("tag", ["REL_17_STABLE", "REL9_6", "REL_17_2_1", "master", "REL_17_BETA1"])
def test_from_tag_rejects(tag: str) -> None:
    with pytest.raises(VersionSyntaxError):
        PgVersion.from_tag(tag)


@pytest.mark.parametrize("text", ["17.2", "10.0", "9.6.24"])
def test_tag_round_trip(text: str) -> None:
    v = PgVersion.parse(text)
    assert PgVersion.from_tag(v.tag) == v


def test_invalid_component_shapes() -> None:
    with pytest.raises(VersionSyntaxError):
        PgVersion((17, 1))
    with pytest.raises(VersionSyntaxError):
        PgVersion((9,))
    with pytest.raises(VersionSyntaxError):
        PgVersion(())


def test_ordering_crosses_the_numbering_change() -> None:
    ordered = ["9.5.25", "9.6.0", "9.6.24", "10.0", "10.23", "13.1", "17.0"]
    versions = [PgVersion.parse(s) for s in ordered]
    assert sorted(reversed(versions)) == versions


def test_major_version() -> None:
    assert PgVersion.parse("9.6.24").major_version == PgVersion.parse("9.6")
    assert PgVersion.parse("15.4").major_version == PgVersion.parse("15")


def test_range_membership_is_half_open() -> None:
    r = VersionRange(PgVersion.parse("10"), PgVersion.parse("13"))
    assert PgVersion.parse("10.0") in r
    assert PgVersion.parse("12.22") in r
    assert PgVersion.parse("13.0") not in r
    assert PgVersion.parse("9.6.24") not in r
    assert "12" not in r


def test_open_range() -> None:
    r = VersionRange(PgVersion.parse("13"))
    assert PgVersion.parse("17.2") in r
    assert str(r) == "[13.0, …)"


def test_empty_range_rejected() -> None:
    v = PgVersion.parse("13")
    with pytest.raises(ValueError, match="empty"):
        VersionRange(v, v)
