import re
from functools import cache
from pathlib import Path

import pytest

from pgdoctor.core.versions import PgVersion
from pgdoctor.sources.release_notes import (
    ReleaseNoteEntry,
    ReleaseNotesSyntaxError,
    parse_release_notes,
    release_notes_path,
)

FIXTURES = Path(__file__).parents[1] / "fixtures" / "postgres"


@cache
def notes(tag: str, major: tuple[int, ...]) -> list[ReleaseNoteEntry]:
    path = release_notes_path(major)
    text = (FIXTURES / f"{Path(path).name}.{tag}").read_text()
    return parse_release_notes(text, tag, path)


def test_paths() -> None:
    assert release_notes_path((13,)) == "doc/src/sgml/release-13.sgml"
    assert release_notes_path((9, 6)) == "doc/src/sgml/release-9.6.sgml"


@pytest.mark.parametrize(
    ("tag", "major", "releases"), [("REL9_6_24", (9, 6), 25), ("REL_13_23", (13,), 24)]
)
def test_every_release_of_the_series_is_read(
    tag: str, major: tuple[int, ...], releases: int
) -> None:
    entries = notes(tag, major)
    versions = {e.version for e in entries}
    assert len(versions) == releases
    assert min(versions) == PgVersion.parse(".".join(map(str, major)) + ".0")
    assert all(e.released and re.fullmatch(r"\d{4}-\d{2}-\d{2}", e.released) for e in entries)


def test_text_has_no_markup_in_either_format() -> None:
    for entries in (notes("REL9_6_24", (9, 6)), notes("REL_13_23", (13,))):
        assert all(e.text for e in entries)
        # DocBook elements and entities; "<table>" can be prose (from &lt;table&gt;).
        markup = r"</?(para|varname|link|xref|literal|command|ulink|listitem|acronym)\b|&\w+;"
        assert not any(re.search(markup, e.text) for e in entries)


def test_a_migration_entry_with_its_parameters_commit_and_span() -> None:
    (entry,) = [e for e in notes("REL_13_23", (13,)) if "wal_keep_segments" in e.parameters]
    assert entry.version == PgVersion.parse("13.0")
    assert entry.released == "2020-09-24"
    assert entry.is_migration
    assert entry.section == ("Migration to Version 13",)
    assert {"wal_keep_segments", "wal_keep_size"} <= entry.parameters  # varname and guc link
    assert entry.text.startswith(
        "Rename configuration parameter wal_keep_segments to wal_keep_size"
    )
    assert entry.commits == ("f5dff45962",)
    assert entry.provenance.path == "doc/src/sgml/release-13.sgml"
    assert entry.provenance.url.endswith("release-13.sgml#L25311-L25333")


def test_change_sections_keep_their_path() -> None:
    sections = {e.section for e in notes("REL_13_23", (13,)) if e.version.minor == 0}
    assert ("Changes", "Server", "Server Configuration") in sections


def test_minor_release_entries() -> None:
    minor = [e for e in notes("REL_13_23", (13,)) if e.version == PgVersion.parse("13.23")]
    assert minor
    assert all(e.released == "2025-11-13" for e in minor)


def test_unbalanced_sections_are_an_error() -> None:
    text = "<sect1><title>Release 13.1</title><sect2><title>A</title></sect3></sect1>"
    with pytest.raises(ReleaseNotesSyntaxError):
        parse_release_notes(text, "REL_13_1", "doc/src/sgml/release-13.sgml")


def test_plain_text_names_need_an_underscore() -> None:
    text = """<sect1 id="release-17"><title>Release 17</title>
<sect2><title>Migration to Version 17</title><itemizedlist>
<listitem><para>Remove server variable old_snapshot_threshold (Thomas Munro)
and the jit flag from port settings.</para></listitem>
</itemizedlist></sect2></sect1>"""
    (entry,) = parse_release_notes(text, "REL_17_0", "doc/src/sgml/release-17.sgml")
    assert entry.parameters == {"old_snapshot_threshold"}
