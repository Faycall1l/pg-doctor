"""Command line: build, validate and write the graph.

python -m pgdoctor.build [--manifest data/releases.json] [--cache data/cache]
                         [--out data/build/pgdoctor.nt] [--skip-validation]
"""

from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

from pgdoctor.build.corpus import build_corpus, save_corpus
from pgdoctor.build.pipeline import build_graph, release_notes
from pgdoctor.fetch.cache import ArtifactCache
from pgdoctor.fetch.github import GitHubRawFetcher
from pgdoctor.fetch.manifest import load_manifest
from pgdoctor.kg.validate import validate


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pgdoctor.build")
    parser.add_argument("--manifest", type=Path, default=Path("data/releases.json"))
    parser.add_argument("--cache", type=Path, default=Path("data/cache"))
    parser.add_argument("--out", type=Path, default=Path("data/build/pgdoctor.nt"))
    parser.add_argument("--skip-validation", action="store_true")
    parser.add_argument(
        "--corpus", type=Path, help="also write the text corpus for retrieval baselines"
    )
    parser.add_argument(
        "--corpus-include-symbols",
        action="store_true",
        help="add symbol-definition chunks (the files the resolved-default aspect reads)",
    )
    args = parser.parse_args(argv)

    started = time.monotonic()
    releases = load_manifest(args.manifest)
    result = build_graph(ArtifactCache(args.cache, GitHubRawFetcher()), releases)
    print(
        f"built {len(result.graph)} triples: {len(releases)} releases, "
        f"{result.parameters} parameters, {result.sqlstates} SQLSTATE codes, "
        f"{result.release_notes} release note entries "
        f"({time.monotonic() - started:.1f}s)"
    )
    if result.unresolved:
        names = ", ".join(sorted(result.unresolved))
        print(f"symbols left unresolved in some default: {names}")
    if not args.skip_validation:
        report = validate(result.graph)
        if not report.conforms:
            print(report.text, file=sys.stderr)
            return 1
        print(f"SHACL: conforms ({time.monotonic() - started:.1f}s)")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    result.graph.serialize(args.out, format="nt", encoding="utf-8")
    print(f"wrote {args.out}")
    if args.corpus is not None:
        cache = ArtifactCache(args.cache, GitHubRawFetcher())
        n = save_corpus(
            args.corpus,
            build_corpus(
                cache,
                releases,
                release_notes(cache, releases),
                include_symbols=args.corpus_include_symbols,
            ),
        )
        print(f"wrote {n} chunks to {args.corpus}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
