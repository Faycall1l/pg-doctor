"""Per-release snapshots of entities, and their histories across releases.

An entity is something a support question is about (a SQLSTATE code, a
configuration parameter), identified by a key that is stable across releases.
At each release it has a set of attributes. Histories are built for the
entity's presence and for each attribute separately, so "removed in 13" and
"default changed in 16" are distinct facts with their own evidence.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.history import Observation, Run, runs
from pgdoctor.sources.errcodes import SqlState
from pgdoctor.sources.guc import GucParameter

__all__ = [
    "Entity",
    "EntityHistory",
    "SnapshotError",
    "build_histories",
    "guc_entities",
    "sqlstate_entities",
]


class SnapshotError(ValueError):
    """Records of one release are inconsistent (e.g. a key defined twice)."""


@dataclass(frozen=True, slots=True)
class Entity:
    attributes: Mapping[str, Hashable]
    evidence: Provenance


@dataclass(slots=True)
class EntityHistory:
    key: str
    presence: list[Run[bool]]
    attributes: dict[str, list[Run[Hashable]]] = field(default_factory=dict)


def sqlstate_entities(records: Iterable[SqlState]) -> dict[str, Entity]:
    """One entity per SQLSTATE code, merging alias macros.

    Evidence is the line carrying the condition name, which is the entry the
    documentation lists; aliases only add macro names.
    """
    by_code: dict[str, list[SqlState]] = {}
    for r in records:
        by_code.setdefault(r.code, []).append(r)
    out: dict[str, Entity] = {}
    for code, group in by_code.items():
        severities = {r.severity for r in group}
        named = [r for r in group if r.condition is not None]
        if len(severities) != 1 or len(named) > 1:
            raise SnapshotError(f"SQLSTATE {code}: aliases disagree or name it twice")
        primary = named[0] if named else group[0]
        out[code] = Entity(
            {
                "severity": primary.severity.value,
                "condition": primary.condition,
                "macros": frozenset(r.macro for r in group),
                "section": primary.section.code,
            },
            primary.provenance,
        )
    return out


def guc_entities(records: Iterable[GucParameter]) -> dict[str, Entity]:
    out: dict[str, Entity] = {}
    for p in records:
        if p.name in out:
            raise SnapshotError(f"parameter {p.name} defined twice in {p.provenance.ref}")
        out[p.name] = Entity(
            {
                "type": p.type.value,
                "context": p.context,
                "group": p.group,
                "short_desc": p.short_desc,
                "long_desc": p.long_desc,
                "flags": p.flags,
                "boot_val": p.boot_val,
                "min": p.min,
                "max": p.max,
                "enum_options": p.enum_options,
                "build_condition": p.build_condition,
            },
            p.provenance,
        )
    return out


def build_histories(
    snapshots: Sequence[tuple[PgVersion, Mapping[str, Entity]]],
) -> dict[str, EntityHistory]:
    """Histories for every key seen in any snapshot.

    Presence is observed at every snapshot. An attribute is observed only
    where the entity is present, so its runs may span releases where the
    entity is absent; callers check presence first.
    """
    if len({v for v, _ in snapshots}) != len(snapshots):
        raise SnapshotError("two snapshots of the same version")
    keys = sorted({k for _, snap in snapshots for k in snap})
    out: dict[str, EntityHistory] = {}
    for key in keys:
        presence = [
            Observation(v, key in snap, snap[key].evidence if key in snap else None)
            for v, snap in snapshots
        ]
        history = EntityHistory(key, runs(presence))
        names = sorted({a for _, snap in snapshots if key in snap for a in snap[key].attributes})
        for name in names:
            observed: list[Observation[Hashable]] = [
                Observation(v, snap[key].attributes.get(name), snap[key].evidence)
                for v, snap in snapshots
                if key in snap
            ]
            history.attributes[name] = runs(observed)
        out[key] = history
    return out
