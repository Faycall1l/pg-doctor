"""How many of the graph's parameter changes a release note entry names.

A change is a pair of consecutive runs with different values: a parameter
added or removed, its resolved default or its context changed. Versions are
ordered by number, not by date, so a parameter added to old branches in a
minor release (restrict_nonsystem_relation_kind) looks removed between the
last minor of one branch and the .0 of the next, which predates it, and
added again later. Those are counted apart, as backport gaps. It happened
somewhere in (last release of the earlier run, first release of the later
run]. It is covered when an entry of a release in that interval names the
parameter (`<varname>` or a guc-* link), which is how the graph links notes.

    uv run python scripts/notes_coverage.py [--misses N]

Needs the fetch cache (data/cache) for the pinned releases.
"""

from __future__ import annotations

import argparse
import itertools
import sys
from collections import Counter, defaultdict
from collections.abc import Hashable
from dataclasses import dataclass, replace
from pathlib import Path

from pgdoctor.build.pipeline import release_notes, snapshots
from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.values import normalize
from pgdoctor.fetch.cache import ArtifactCache
from pgdoctor.fetch.github import GitHubRawFetcher
from pgdoctor.fetch.manifest import load_manifest
from pgdoctor.kg.history import Run
from pgdoctor.kg.snapshots import build_histories
from pgdoctor.sources.guc import Expr

ROOT = Path(__file__).resolve().parents[1]


@dataclass(frozen=True, slots=True)
class Change:
    kind: str
    parameter: str
    after: PgVersion  # last release with the old value
    upto: PgVersion  # first release with the new value
    before_value: str
    after_value: str


def changes(cache: ArtifactCache, releases: list) -> list[Change]:  # type: ignore[type-arg]
    snaps = snapshots(cache, releases)
    params = build_histories(snaps.parameters)
    defaults = build_histories(snaps.defaults)
    out: list[Change] = []
    for name, h in params.items():
        out += _pairs("added", name, h.presence, lambda a, b: a is False and b is True)
        removed = _pairs("removed", name, h.presence, lambda a, b: a is True and b is False)
        again = [c.upto for c in out if c.kind == "added" and c.parameter == name]
        out += [
            replace(c, kind="backport gap") if any(v > c.upto for v in again) else c
            for c in removed
        ]
        out += _pairs("context", name, h.attributes.get("context", []), _differ)
        d = defaults.get(name)
        if d is not None:
            out += _pairs("default", name, d.attributes.get("default", []), _value_changed)
    return out


def _pairs(kind: str, name: str, runs: list[Run[Hashable]], changed) -> list[Change]:  # type: ignore[no-untyped-def]
    out = []
    for a, b in itertools.pairwise(runs):
        if changed(a.value, b.value):
            out.append(
                Change(kind, name, a.last.version, b.first.version, _show(a.value), _show(b.value))
            )
    return out


def _differ(a: Hashable, b: Hashable) -> bool:
    return a is not None and b is not None and a != b


def _value_changed(a: Hashable, b: Hashable) -> bool:
    """A change of comparable values. Spelling changes (1024 and 1024L), and
    changes involving an unresolved symbol or a build-dependent value, whose
    value cannot be compared, are not counted."""
    if not (isinstance(a, Expr) and isinstance(b, Expr)) or a.text is None or b.text is None:
        return False
    before, after = normalize(a.text), normalize(b.text)
    return before is not None and after is not None and before != after


def _show(value: Hashable) -> str:
    if isinstance(value, Expr):
        return value.text if value.text is not None else "(build-dependent)"
    return str(value)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--misses", type=int, default=15, help="uncovered changes to list")
    args = parser.parse_args(argv)

    releases = load_manifest(ROOT / "data" / "releases.json")
    cache = ArtifactCache(ROOT / "data" / "cache", GitHubRawFetcher())
    found = changes(cache, releases)
    notes = release_notes(cache, releases)
    by_parameter: dict[str, list[PgVersion]] = defaultdict(list)
    for e in notes:
        for p in e.parameters:
            by_parameter[p].append(e.version)

    total: Counter[str] = Counter()
    covered: Counter[str] = Counter()
    misses: list[Change] = []
    for c in found:
        total[c.kind] += 1
        if any(c.after < v <= c.upto for v in by_parameter.get(c.parameter, [])):
            covered[c.kind] += 1
        else:
            misses.append(c)
    print("| Change | In the graph | Named by a note in its interval | Share |")
    print("|---|---|---|---|")
    for kind in ("added", "removed", "backport gap", "default", "context"):
        n, k = total[kind], covered[kind]
        print(f"| {kind} | {n} | {k} | {k / n:.2f} |" if n else f"| {kind} | 0 | 0 | - |")
    n, k = sum(total.values()), sum(covered.values())
    print(f"| all | {n} | {k} | {k / n:.2f} |")
    print(f"\nUncovered ({len(misses)}), first {args.misses}:")
    for c in sorted(misses, key=lambda c: (c.kind, c.upto, c.parameter))[: args.misses]:
        values = f"{c.before_value} -> {c.after_value}"
        print(f"- {c.kind} {c.parameter} in ({c.after}, {c.upto}]: {values}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
