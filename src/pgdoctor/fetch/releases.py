"""Release tags of the postgres repository and the policy choosing which to ingest."""

from __future__ import annotations

import subprocess
from collections.abc import Iterable

from pgdoctor.core.release import Release
from pgdoctor.core.versions import PgVersion, VersionSyntaxError

__all__ = [
    "POSTGRES_REPO",
    "list_releases",
    "parse_ls_remote",
    "select_releases",
]

POSTGRES_REPO = "https://github.com/postgres/postgres"


def parse_ls_remote(text: str) -> list[Release]:
    """Parse `git ls-remote --tags` output, keeping release tags only, sorted by version.

    Beta and RC tags, branch-era tags (PG95-*) and anything else that is not a
    final release are dropped. For annotated tags, the peeled `^{}` line gives
    the commit and takes precedence.
    """
    commits: dict[str, str] = {}
    peeled: dict[str, str] = {}
    for line in text.splitlines():
        if not line.strip():
            continue
        sha, _, ref = line.partition("\t")
        name = ref.removeprefix("refs/tags/")
        if name.endswith("^{}"):
            peeled[name.removesuffix("^{}")] = sha
        else:
            commits[name] = sha
    releases = []
    for tag, sha in commits.items():
        try:
            version = PgVersion.from_tag(tag)
        except VersionSyntaxError:
            continue
        releases.append(Release(version, tag, peeled.get(tag, sha)))
    return sorted(releases)


def list_releases(repo: str = POSTGRES_REPO, timeout: float = 60.0) -> list[Release]:
    """Query the remote's tags with git. Needs network access and a git binary."""
    out = subprocess.run(
        ["git", "ls-remote", "--tags", repo],
        check=True,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    return parse_ls_remote(out.stdout)


def select_releases(
    releases: Iterable[Release], since: PgVersion, every_minor: bool = False
) -> list[Release]:
    """Choose releases to ingest, from the major of `since` onwards.

    Default: the first and the latest release of each major. Features change
    at majors, so this bounds every major from both sides while keeping the
    fetch count linear in the number of majors. `every_minor=True` adds all
    bug-fix releases, needed only for facts that change within a major.
    """
    floor = since.major_version
    by_major: dict[tuple[int, ...], list[Release]] = {}
    for r in sorted(releases):
        if r.version >= floor:
            by_major.setdefault(r.version.major, []).append(r)
    chosen: list[Release] = []
    for group in by_major.values():
        chosen.extend(group if every_minor else dict.fromkeys([group[0], group[-1]]))
    return chosen


def add_releases(
    pinned: Iterable[Release], available: Iterable[Release], versions: Iterable[PgVersion]
) -> list[Release]:
    """`pinned` plus the releases of `versions`, sorted; pinned entries are kept
    as they are, so the existing releases do not move."""
    by_version = {r.version: r for r in available}
    out = {r.version: r for r in pinned}
    for v in versions:
        if v not in by_version:
            raise ValueError(f"no release tag for {v}")
        out.setdefault(v, by_version[v])
    return sorted(out.values())
