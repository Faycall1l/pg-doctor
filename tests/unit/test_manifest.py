import json
from pathlib import Path

import pytest

from pgdoctor.core.versions import PgVersion
from pgdoctor.fetch.manifest import ManifestError, load_manifest, save_manifest
from pgdoctor.fetch.releases import Release

RELEASES = [
    Release(PgVersion.parse("9.6.24"), "REL9_6_24", "2" * 40),
    Release(PgVersion.parse("17.2"), "REL_17_2", "6" * 40),
]


def test_round_trip(tmp_path: Path) -> None:
    p = tmp_path / "m.json"
    save_manifest(p, list(reversed(RELEASES)))
    assert load_manifest(p) == RELEASES


def write(tmp_path: Path, data: object) -> Path:
    p = tmp_path / "m.json"
    p.write_text(json.dumps(data))
    return p


def test_rejects_unknown_format(tmp_path: Path) -> None:
    with pytest.raises(ManifestError, match="format"):
        load_manifest(write(tmp_path, {"format": 99, "releases": []}))


def test_rejects_version_mismatch(tmp_path: Path) -> None:
    entry = {"tag": "REL_17_2", "version": "17.3", "commit": "6" * 40}
    with pytest.raises(ManifestError, match="does not match"):
        load_manifest(write(tmp_path, {"format": 1, "releases": [entry]}))


def test_rejects_unsorted(tmp_path: Path) -> None:
    entries = [
        {"tag": "REL_17_2", "version": "17.2", "commit": "6" * 40},
        {"tag": "REL9_6_24", "version": "9.6.24", "commit": "2" * 40},
    ]
    with pytest.raises(ManifestError, match="sorted"):
        load_manifest(write(tmp_path, {"format": 1, "releases": entries}))
