"""Minor releases worth reading, chosen by the release notes.

The manifest pins each major's .0 and latest minor, so a change inside a
branch (a parameter added in a minor release, as security fixes do) is only
known to lie somewhere between them. When an entry of a minor release V in
that interval names the parameter, V and the release before it are printed:
pinning both (the release before V by the notes' own list, since minor
numbers can skip) lets the graph observe the change from the source, instead of
trusting the note's prose.

    uv run python -m pgdoctor.fetch add $(uv run python scripts/note_guided_releases.py)

Run again after rebuilding until it prints nothing.
"""

from __future__ import annotations

import sys
from collections import defaultdict
from pathlib import Path

from notes_coverage import changes

from pgdoctor.build.pipeline import release_notes
from pgdoctor.core.versions import PgVersion
from pgdoctor.fetch.cache import ArtifactCache
from pgdoctor.fetch.github import GitHubRawFetcher
from pgdoctor.fetch.manifest import load_manifest

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    releases = load_manifest(ROOT / "data" / "releases.json")
    cache = ArtifactCache(ROOT / "data" / "cache", GitHubRawFetcher())
    named: dict[str, set[PgVersion]] = defaultdict(set)
    published: set[PgVersion] = set()  # every release the notes list
    for entry in release_notes(cache, releases):
        published.add(entry.version)
        for p in entry.parameters:
            named[p].add(entry.version)
    pinned = {r.version for r in releases}
    wanted: set[PgVersion] = set()
    for c in changes(cache, releases):
        if c.after.major != c.upto.major or c.kind == "backport gap":
            continue
        for v in named.get(c.parameter, ()):
            if c.after < v <= c.upto:
                # The release before v; minor numbers can skip (no 18.5).
                previous = max(u for u in published if u < v)
                wanted |= {v, previous}
    print(" ".join(str(v) for v in sorted(wanted - pinned)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
