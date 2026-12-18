"""Command line: pin the release manifest and fill the artifact cache.

python -m pgdoctor.fetch pin  --since 9.6 [--every-minor] [--manifest PATH]
python -m pgdoctor.fetch add  16.3 16.4 [...]
python -m pgdoctor.fetch pull --path src/backend/utils/errcodes.txt [--path ...]
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pgdoctor.core.versions import PgVersion
from pgdoctor.fetch.cache import ArtifactCache
from pgdoctor.fetch.github import GitHubRawFetcher
from pgdoctor.fetch.manifest import load_manifest, save_manifest
from pgdoctor.fetch.releases import add_releases, list_releases, select_releases

DEFAULT_MANIFEST = Path("data/releases.json")
DEFAULT_CACHE = Path("data/cache")


def _pin(args: argparse.Namespace) -> int:
    chosen = select_releases(list_releases(), PgVersion.parse(args.since), args.every_minor)
    save_manifest(args.manifest, chosen)
    print(f"pinned {len(chosen)} releases ({chosen[0].tag} .. {chosen[-1].tag}) to {args.manifest}")
    return 0


def _add(args: argparse.Namespace) -> int:
    pinned = load_manifest(args.manifest)
    versions = [PgVersion.parse(v) for v in args.versions]
    merged = add_releases(pinned, list_releases(), versions)
    save_manifest(args.manifest, merged)
    print(f"added {len(merged) - len(pinned)} releases; {len(merged)} pinned in {args.manifest}")
    return 0


def _pull(args: argparse.Namespace) -> int:
    cache = ArtifactCache(args.cache, GitHubRawFetcher())
    for release in load_manifest(args.manifest):
        for path in args.path:
            found = cache.get(release.commit, path) is not None
            print(f"{release.tag:<12} {path}: {'ok' if found else 'absent'}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pgdoctor.fetch")
    parser.add_argument("--manifest", type=Path, default=DEFAULT_MANIFEST)
    sub = parser.add_subparsers(dest="command", required=True)

    pin = sub.add_parser("pin", help="resolve release tags and write the manifest")
    pin.add_argument("--since", default="9.6", help="oldest major to include")
    pin.add_argument("--every-minor", action="store_true")
    pin.set_defaults(run=_pin)

    add = sub.add_parser("add", help="pin more releases, keeping those already pinned")
    add.add_argument("versions", nargs="+", help="release versions, e.g. 16.4")
    add.set_defaults(run=_add)

    pull = sub.add_parser("pull", help="fetch files for every pinned release into the cache")
    pull.add_argument("--path", action="append", required=True)
    pull.add_argument("--cache", type=Path, default=DEFAULT_CACHE)
    pull.set_defaults(run=_pull)

    args = parser.parse_args(argv)
    code: int = args.run(args)
    return code


if __name__ == "__main__":
    sys.exit(main())
