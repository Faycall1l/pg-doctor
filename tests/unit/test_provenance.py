import pytest

from pgdoctor.core.provenance import Provenance


def test_single_line() -> None:
    p = Provenance("src/a.txt", "REL_17_2", 7, 7)
    assert str(p) == "src/a.txt@REL_17_2:7"
    assert p.url == "https://github.com/postgres/postgres/blob/REL_17_2/src/a.txt#L7"


def test_span() -> None:
    p = Provenance("src/a.txt", "REL_17_2", 7, 9)
    assert str(p) == "src/a.txt@REL_17_2:7-9"
    assert p.url.endswith("#L7-L9")


@pytest.mark.parametrize(
    ("path", "ref", "start", "end", "message"),
    [
        ("", "REL_17_2", 1, 1, "path and a ref"),
        ("a", "", 1, 1, "path and a ref"),
        ("a", "r", 0, 1, "invalid line span"),
        ("a", "r", 5, 4, "invalid line span"),
        ("a", "r", 5, None, "both ends"),
    ],
)
def test_invalid(path: str, ref: str, start: int, end: int | None, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Provenance(path, ref, start, end)


def test_whole_file() -> None:
    p = Provenance("src/a.txt", "REL_17_2")
    assert p.is_whole_file
    assert str(p) == "src/a.txt@REL_17_2"
    assert p.url == "https://github.com/postgres/postgres/blob/REL_17_2/src/a.txt"


def test_lines_constructor() -> None:
    assert Provenance.lines("a", "r", 3) == Provenance("a", "r", 3, 3)
