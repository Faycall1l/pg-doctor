from pathlib import Path

import pytest

from pgdoctor.sources.errcodes import (
    ErrcodesSyntaxError,
    Severity,
    SqlState,
    parse_errcodes,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"


def load(ref: str) -> list[SqlState]:
    text = (FIXTURES / f"errcodes.{ref}.txt").read_text()
    return list(parse_errcodes(text, ref))


@pytest.mark.parametrize("ref", ["REL9_6_24", "REL_17_2"])
def test_real_files_parse_completely(ref: str) -> None:
    text = (FIXTURES / f"errcodes.{ref}.txt").read_text()
    entries = load(ref)
    data_lines = [
        ln for ln in text.splitlines() if ln.strip() and not ln.startswith(("#", "Section:"))
    ]
    assert len(entries) == len(data_lines)


def test_known_entry_with_provenance() -> None:
    by_macro = {e.macro: e for e in load("REL_17_2")}
    e = by_macro["ERRCODE_UNDEFINED_TABLE"]
    assert (e.code, e.severity, e.condition) == ("42P01", Severity.ERROR, "undefined_table")
    assert e.section.code == "42"
    assert e.section.title.startswith("Syntax Error or Access Rule Violation")
    assert e.provenance.ref == "REL_17_2"
    line = (
        (FIXTURES / "errcodes.REL_17_2.txt").read_text().splitlines()[e.provenance.line_start - 1]
    )
    assert "ERRCODE_UNDEFINED_TABLE" in line


def test_section_can_differ_from_sqlstate_class() -> None:
    e = next(e for e in load("REL_17_2") if e.macro == "ERRCODE_UNDEFINED_DATABASE")
    assert (e.code, e.section.code, e.sqlstate_class) == ("3D000", "42", "3D")


def test_alias_macros_share_a_code_and_have_no_condition() -> None:
    entries = [e for e in load("REL_17_2") if e.code == "2202E"]
    assert {e.condition for e in entries} == {None, "array_subscript_error"}


def test_codes_added_after_9_6_are_detected() -> None:
    old = {e.code for e in load("REL9_6_24")}
    new = {e.code for e in load("REL_17_2")}
    # 2203A: sql_json_member_not_found, SQL/JSON path errors added in 12.
    assert "2203A" in new - old


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("42P01 E ERRCODE_UNDEFINED_TABLE undefined_table", "before any Section"),
        ("Section: Class 42\n", "malformed section"),
        ("Section: Class 42 - X\n42P01 E", "3 or 4 fields"),
        ("Section: Class 42 - X\n42P0 E ERRCODE_X", "invalid SQLSTATE"),
        ("Section: Class 42 - X\n42P01 Q ERRCODE_X", "invalid severity"),
        ("Section: Class 42 - X\n42P01 E errcode_x", "invalid macro"),
        ("Section: Class 42 - X\n42P01 E ERRCODE_X Bad-Name", "invalid condition"),
    ],
)
def test_malformed_input(text: str, message: str) -> None:
    with pytest.raises(ErrcodesSyntaxError, match=message):
        list(parse_errcodes(text, "REL_17_2"))


def test_error_reports_line_number() -> None:
    with pytest.raises(ErrcodesSyntaxError) as info:
        list(parse_errcodes("# c\n\nSection: Class 42 - X\n42P01 Q ERRCODE_X", "REL_17_2"))
    assert info.value.line_no == 4
