"""Text corpus for retrieval baselines: the same source files the graph is built from.

One chunk per record, the unit a support engineer would look at: a GUC entry
(its source lines) or an errcodes.txt line with its section title. Each chunk
carries the release and a permalink, so a baseline can cite sources the same
way the agent does.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from dataclasses import asdict, dataclass
from pathlib import Path

from pgdoctor.core.release import Release
from pgdoctor.fetch.cache import ArtifactCache
from pgdoctor.sources.errcodes import ERRCODES_PATH, parse_errcodes
from pgdoctor.sources.guc import GUC_PATHS_BY_PRECEDENCE, parse_guc

__all__ = ["Chunk", "build_corpus", "save_corpus"]


@dataclass(frozen=True, slots=True)
class Chunk:
    id: str
    version: str
    tag: str
    path: str
    permalink: str
    text: str


def build_corpus(cache: ArtifactCache, releases: Sequence[Release]) -> Iterator[Chunk]:
    for r in releases:
        for path in GUC_PATHS_BY_PRECEDENCE:
            artifact = cache.get(r.commit, path)
            if artifact is None:
                continue
            lines = artifact.text.splitlines()
            for p in parse_guc(artifact.text, r.tag, path):
                assert p.provenance.line_start is not None
                assert p.provenance.line_end is not None
                body = "\n".join(lines[p.provenance.line_start - 1 : p.provenance.line_end])
                yield _chunk(r, path, p.provenance.url, f"parameter {p.name}", body)
            break
        errcodes = cache.get(r.commit, ERRCODES_PATH)
        if errcodes is not None:
            lines = errcodes.text.splitlines()
            for e in parse_errcodes(errcodes.text, r.tag):
                assert e.provenance.line_start is not None
                body = f"{e.section.code} {e.section.title}\n{lines[e.provenance.line_start - 1]}"
                yield _chunk(r, ERRCODES_PATH, e.provenance.url, f"SQLSTATE {e.code}", body)


def _chunk(r: Release, path: str, permalink: str, label: str, body: str) -> Chunk:
    header = f"PostgreSQL {r.version} ({r.tag}) {path}: {label}"
    return Chunk(
        f"{r.tag}:{permalink.rsplit('#', 1)[-1]}:{label}",
        str(r.version),
        r.tag,
        path,
        permalink,
        f"{header}\n{body}",
    )


def save_corpus(path: Path, chunks: Iterator[Chunk]) -> int:
    path.parent.mkdir(parents=True, exist_ok=True)
    n = 0
    with path.open("w") as f:
        for c in chunks:
            f.write(json.dumps(asdict(c), ensure_ascii=False) + "\n")
            n += 1
    return n
