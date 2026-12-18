"""Release notes, one entry per change, from `doc/src/sgml/release-<major>.sgml`.

Each branch carries the notes of its own major release: at the tag of its
latest minor release, the file holds every release of the series, one
`<sect1>` each ("Release 13.23" ... "Release 13"). Within a release, a change
is a top-level `<listitem>`, under a section path such as
"Migration to Version 13" or "Changes > Server > Server Configuration".

The files up to 10 are SGML with short closing tags (`</>`) and unclosed
`<xref ...>`; later ones are XML. Neither needs a full parser here: entries
are found by tag nesting, and their text is the markup with tags removed.

An entry records the names it may mention as configuration parameters: those
marked up as such (`<varname>`, links to `guc-*` anchors), and identifiers
with an underscore in its plain text. Notes name removed parameters without
markup ("Remove server variable old_snapshot_threshold"), since there is no
documentation left to link to. Names without an underscore (`port`, `jit`) are
taken from markup only: in prose they are ordinary words. `<varname>` is also
used for other names (columns, psql variables); the graph keeps a mention only
when it names a known parameter.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.versions import PgVersion

__all__ = [
    "ReleaseNoteEntry",
    "ReleaseNotesSyntaxError",
    "parse_release_notes",
    "release_notes_path",
]


class ReleaseNotesSyntaxError(ValueError):
    """The notes are not nested as described."""


@dataclass(frozen=True, slots=True)
class ReleaseNoteEntry:
    version: PgVersion
    released: str | None  # ISO date, from the release's "Release date" paragraph
    section: tuple[str, ...]  # titles below the release, outermost first
    text: str
    parameters: frozenset[str]  # candidate parameter names the entry marks up
    commits: tuple[str, ...]  # abbreviated commit hashes it cites
    provenance: Provenance

    @property
    def is_migration(self) -> bool:
        """Listed under "Migration to Version ...": may need action on upgrade."""
        return bool(self.section) and self.section[0].startswith("Migration to Version")


def release_notes_path(major: tuple[int, ...]) -> str:
    """`(13,)` -> doc/src/sgml/release-13.sgml; `(9, 6)` -> release-9.6.sgml."""
    return f"doc/src/sgml/release-{'.'.join(map(str, major))}.sgml"


_TAG = re.compile(r"<(/?)([A-Za-z][\w.-]*)?([^<>]*?)(/?)>|<!--.*?-->", re.S)
_TITLE = re.compile(r"<title>(.*?)</(?:title)?>", re.S)
_RELEASE_TITLE = re.compile(r"Release\s+(\d+(?:\.\d+)*)$")
_DATE = re.compile(r"Release date:.*?<para>\s*(\d{4}-\d{2}-\d{2})", re.S)
_VARNAME = re.compile(r"<varname>\s*([A-Za-z_][A-Za-z0-9_]*)\s*</(?:varname)?>")
_GUC_LINK = re.compile(r'linkend="guc-([a-z0-9-]+)"')
_UNDERSCORED = re.compile(r"(?<![\w.])([a-z][a-z0-9]*(?:_[a-z0-9]+)+)(?![\w(])")
_COMMIT = re.compile(r"&commit_baseurl;([0-9a-f]{7,40})|\[([0-9a-f]{7,40})\]")
_ENTITIES = {
    "&amp;": "&", "&lt;": "<", "&gt;": ">", "&mdash;": "\u2014", "&ndash;": "\u2013",
    "&nbsp;": " ", "&hellip;": "\u2026", "&quot;": '"', "&apos;": "'", "&sect;": "",
}  # fmt: skip
# Elements whose content is not part of the entry's prose.
_SKIPPED = re.compile(r"<ulink[^>]*>\s*&sect;\s*</(?:ulink)?>|<!--.*?-->", re.S)


def parse_release_notes(text: str, ref: str, path: str) -> list[ReleaseNoteEntry]:
    """Every entry of every release in one notes file."""
    entries: list[ReleaseNoteEntry] = []
    for start, end in _elements(text, "sect1"):
        body = text[start:end]
        title = _title(body)
        m = _RELEASE_TITLE.search(title)
        if m is None:
            continue  # e.g. acknowledgements
        version = PgVersion.parse(m[1])
        date = _DATE.search(body)
        entries += _entries(text, start, end, version, date[1] if date else None, ref, path)
    return entries


def _entries(
    text: str,
    start: int,
    end: int,
    version: PgVersion,
    released: str | None,
    ref: str,
    path: str,
) -> list[ReleaseNoteEntry]:
    out: list[ReleaseNoteEntry] = []
    for item_start, item_end, section in _items(text, start, end):
        raw = text[item_start:item_end]
        first = text.count("\n", 0, item_start) + 1
        last = first + raw.count("\n")
        prose = _plain(raw)
        params = set(_VARNAME.findall(raw))
        params |= {a.replace("-", "_") for a in _GUC_LINK.findall(raw)}
        params |= set(_UNDERSCORED.findall(prose))
        commits = tuple(dict.fromkeys(a or b for a, b in _COMMIT.findall(raw)))
        out.append(
            ReleaseNoteEntry(
                version=version,
                released=released,
                section=section,
                text=prose,
                parameters=frozenset(params),
                commits=commits,
                provenance=Provenance.lines(path, ref, first, last),
            )
        )
    return out


def _items(text: str, start: int, end: int) -> list[tuple[int, int, tuple[str, ...]]]:
    """Top-level list items between `start` and `end`, with their section path."""
    out: list[tuple[int, int, tuple[str, ...]]] = []
    sections: list[tuple[str, str]] = []  # (element, title) of open sect2..sect4
    depth = 0  # listitem nesting
    item_start = 0
    for m in _TAG.finditer(text, start, end):
        if m[0].startswith("<!--"):
            continue
        closing, name, self_closing = bool(m[1]), (m[2] or "").lower(), bool(m[4])
        if name in ("sect2", "sect3", "sect4"):
            if closing:
                if not sections or sections[-1][0] != name:
                    raise ReleaseNotesSyntaxError(f"unbalanced </{name}> near offset {m.start()}")
                sections.pop()
            elif not self_closing:
                sections.append((name, _title(text[m.end() : end])))
        elif name == "listitem" and not self_closing:
            if closing:
                depth -= 1
                if depth == 0:
                    out.append((item_start, m.end(), tuple(t for _, t in sections)))
            else:
                if depth == 0:
                    item_start = m.start()
                depth += 1
    return out


def _elements(text: str, name: str) -> list[tuple[int, int]]:
    """Spans of top-level `<name ...>...</name>` elements."""
    opens = [m.start() for m in re.finditer(rf"<{name}[\s>]", text)]
    closes = [m.end() for m in re.finditer(rf"</{name}>", text)]
    if len(opens) != len(closes):
        raise ReleaseNotesSyntaxError(f"{len(opens)} <{name}> but {len(closes)} </{name}>")
    return list(zip(opens, closes, strict=True))


def _title(fragment: str) -> str:
    m = _TITLE.search(fragment)
    return _plain(m[1]) if m else ""


_GUC_XREF = re.compile(r'<xref\s+linkend="guc-([a-z0-9-]+)"\s*/?>')


def _plain(markup: str) -> str:
    text = _SKIPPED.sub(" ", markup)
    # A cross-reference renders as its target's title: for a GUC, its name.
    text = _GUC_XREF.sub(lambda m: m[1].replace("-", "_"), text)
    text = _TAG.sub("", text)
    for entity, char in _ENTITIES.items():
        text = text.replace(entity, char)
    text = re.sub(r"&\w+;", "", text)
    return " ".join(text.split())
