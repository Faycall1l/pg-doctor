"""Content-addressed cache of repository files, keyed by commit and path.

Layout under `root`:

    objects/<sha256[:2]>/<sha256>     file contents, stored once however many
                                      commits share them
    index/<commit>.json               {path: sha256, or null if the file does
                                      not exist at that commit}

Absence is cached too: a file missing at an old release is a fact the
version-range builder needs, and must not trigger a refetch.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Protocol

__all__ = ["Artifact", "ArtifactCache", "CacheCorruptionError", "Fetcher"]

_COMMIT_RE = re.compile(r"^[0-9a-f]{40}$")


class Fetcher(Protocol):
    def fetch(self, commit: str, path: str) -> bytes | None:
        """File contents at `commit`, or None if the file does not exist there."""
        ...


class CacheCorruptionError(RuntimeError):
    """A stored object no longer matches its hash."""


@dataclass(frozen=True, slots=True)
class Artifact:
    commit: str
    path: str
    sha256: str
    content: bytes

    @property
    def text(self) -> str:
        return self.content.decode("utf-8")


def _check_key(commit: str, path: str) -> None:
    if not _COMMIT_RE.match(commit):
        raise ValueError(f"not a full commit hash: {commit!r}")
    p = PurePosixPath(path)
    if p.is_absolute() or ".." in p.parts or not p.parts:
        raise ValueError(f"path must be relative to the repository root: {path!r}")


def _write_atomic(target: Path, data: bytes) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=target.parent, prefix=".tmp-")
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, target)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


class ArtifactCache:
    def __init__(self, root: Path, fetcher: Fetcher) -> None:
        self._root = root
        self._fetcher = fetcher

    def get(self, commit: str, path: str) -> Artifact | None:
        """Return the file at `commit`, fetching it once; None if it does not exist."""
        _check_key(commit, path)
        index = self._read_index(commit)
        if path not in index:
            content = self._fetcher.fetch(commit, path)
            index[path] = None if content is None else self._store(content)
            _write_atomic(self._index_path(commit), json.dumps(index, sort_keys=True).encode())
        digest = index[path]
        if digest is None:
            return None
        return Artifact(commit, path, digest, self._load(digest))

    def _index_path(self, commit: str) -> Path:
        return self._root / "index" / f"{commit}.json"

    def _object_path(self, digest: str) -> Path:
        return self._root / "objects" / digest[:2] / digest

    def _read_index(self, commit: str) -> dict[str, str | None]:
        p = self._index_path(commit)
        if not p.exists():
            return {}
        data: dict[str, str | None] = json.loads(p.read_text())
        return data

    def _store(self, content: bytes) -> str:
        digest = hashlib.sha256(content).hexdigest()
        target = self._object_path(digest)
        if not target.exists():
            _write_atomic(target, content)
        return digest

    def _load(self, digest: str) -> bytes:
        content = self._object_path(digest).read_bytes()
        if hashlib.sha256(content).hexdigest() != digest:
            raise CacheCorruptionError(f"object {digest} does not match its hash")
        return content
