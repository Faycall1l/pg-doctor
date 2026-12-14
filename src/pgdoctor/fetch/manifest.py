"""The pinned list of releases a graph is built from.

The manifest is committed to the repository so a build is reproducible from it
alone: tag names can in principle be moved, commit hashes cannot. It also
bounds what the system may claim: a question about a version outside the
manifest's coverage is answered with an abstention (ADR-0002).
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path

from pgdoctor.core.versions import PgVersion
from pgdoctor.fetch.releases import Release

__all__ = ["ManifestError", "load_manifest", "save_manifest"]

_FORMAT = 1


class ManifestError(ValueError):
    """The manifest file is malformed or inconsistent."""


def save_manifest(path: Path, releases: Sequence[Release]) -> None:
    data = {
        "format": _FORMAT,
        "releases": [
            {"tag": r.tag, "version": str(r.version), "commit": r.commit} for r in sorted(releases)
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + "\n")


def load_manifest(path: Path) -> list[Release]:
    data = json.loads(path.read_text())
    if data.get("format") != _FORMAT:
        raise ManifestError(f"unsupported manifest format {data.get('format')!r}")
    releases = []
    for entry in data["releases"]:
        release = Release(PgVersion.from_tag(entry["tag"]), entry["tag"], entry["commit"])
        if str(release.version) != entry["version"]:
            raise ManifestError(f"{entry['tag']} does not match version {entry['version']}")
        releases.append(release)
    if releases != sorted(releases) or len({r.tag for r in releases}) != len(releases):
        raise ManifestError("releases must be unique and sorted by version")
    return releases
