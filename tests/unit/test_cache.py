from pathlib import Path

import pytest

from pgdoctor.fetch.cache import ArtifactCache, CacheCorruptionError
from pgdoctor.fetch.github import GitHubRawFetcher

C1 = "1" * 40
C2 = "2" * 40


class FakeFetcher:
    def __init__(self, files: dict[tuple[str, str], bytes]) -> None:
        self.files = files
        self.calls: list[tuple[str, str]] = []

    def fetch(self, commit: str, path: str) -> bytes | None:
        self.calls.append((commit, path))
        return self.files.get((commit, path))


@pytest.fixture
def fetcher() -> FakeFetcher:
    return FakeFetcher({(C1, "a/b.txt"): b"same", (C2, "a/b.txt"): b"same"})


def test_fetches_once_then_serves_from_disk(tmp_path: Path, fetcher: FakeFetcher) -> None:
    cache = ArtifactCache(tmp_path, fetcher)
    first = cache.get(C1, "a/b.txt")
    assert first is not None
    assert first.text == "same"
    assert cache.get(C1, "a/b.txt") == first
    # A fresh instance on the same root does not refetch either.
    assert ArtifactCache(tmp_path, fetcher).get(C1, "a/b.txt") == first
    assert fetcher.calls == [(C1, "a/b.txt")]


def test_identical_content_is_stored_once(tmp_path: Path, fetcher: FakeFetcher) -> None:
    cache = ArtifactCache(tmp_path, fetcher)
    a, b = cache.get(C1, "a/b.txt"), cache.get(C2, "a/b.txt")
    assert a is not None
    assert b is not None
    assert a.sha256 == b.sha256
    assert len(list((tmp_path / "objects").rglob("*"))) == 2  # one shard dir, one object


def test_absence_is_cached(tmp_path: Path, fetcher: FakeFetcher) -> None:
    cache = ArtifactCache(tmp_path, fetcher)
    assert cache.get(C1, "missing.txt") is None
    assert cache.get(C1, "missing.txt") is None
    assert fetcher.calls == [(C1, "missing.txt")]


def test_corruption_is_detected(tmp_path: Path, fetcher: FakeFetcher) -> None:
    cache = ArtifactCache(tmp_path, fetcher)
    art = cache.get(C1, "a/b.txt")
    assert art is not None
    (tmp_path / "objects" / art.sha256[:2] / art.sha256).write_bytes(b"tampered")
    with pytest.raises(CacheCorruptionError):
        cache.get(C1, "a/b.txt")


@pytest.mark.parametrize(
    ("commit", "path", "message"),
    [
        ("abc", "a.txt", "full commit hash"),
        ("G" * 40, "a.txt", "full commit hash"),
        (C1, "/etc/passwd", "relative"),
        (C1, "../x", "relative"),
        (C1, "", "relative"),
    ],
)
def test_rejects_bad_keys(
    tmp_path: Path, fetcher: FakeFetcher, commit: str, path: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        ArtifactCache(tmp_path, fetcher).get(commit, path)
    assert fetcher.calls == []


@pytest.mark.network
def test_github_fetcher_live() -> None:
    f = GitHubRawFetcher()
    # REL_17_2
    commit = "6304632eaa2107bb1763d29e213ff166ff6104c0"
    body = f.fetch(commit, "src/backend/utils/errcodes.txt")
    assert body is not None
    assert b"ERRCODE_UNDEFINED_TABLE" in body
    assert f.fetch(commit, "no/such/file") is None
