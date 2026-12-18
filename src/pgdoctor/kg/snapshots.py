"""Per-release snapshots of entities, and their histories across releases.

An entity is something a support question is about (a SQLSTATE code, a
configuration parameter), identified by a key that is stable across releases.
At each release it has a set of attributes. Histories are built for the
entity's presence and for each attribute separately, so "removed in 13" and
"default changed in 16" are distinct facts with their own evidence.

Set-valued properties are split into one boolean attribute per member,
named `<property>:<member>` (`flag:GUC_UNIT_MB`, `macro:ERRCODE_...`): each
member then has its own history, and a member that is not set reads as None
like any attribute the entity lacks.
"""

from __future__ import annotations

from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field

from pgdoctor.core.provenance import Provenance
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.history import Observation, Run, runs
from pgdoctor.sources.errcodes import SqlState
from pgdoctor.sources.guc import GucParameter, OldName
from pgdoctor.sources.symbols import SymbolTable, enum_options, resolve_default

__all__ = [
    "Entity",
    "EntityHistory",
    "Snapshot",
    "SnapshotError",
    "build_histories",
    "default_entities",
    "enum_label_entities",
    "guc_entities",
    "old_name_entities",
    "sqlstate_entities",
]


class SnapshotError(ValueError):
    """Records of one release are inconsistent (e.g. a key defined twice)."""


@dataclass(frozen=True, slots=True)
class Entity:
    attributes: Mapping[str, Hashable]
    evidence: Provenance


@dataclass(frozen=True, slots=True)
class Snapshot:
    """The entities read from one file at one release.

    `source` is the whole-file provenance; it is the evidence for every entity
    that is absent from this snapshot.
    """

    version: PgVersion
    source: Provenance
    entities: Mapping[str, Entity]

    def __post_init__(self) -> None:
        if not self.source.is_whole_file:
            raise SnapshotError("a snapshot's source is a whole file")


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
        attributes: dict[str, Hashable] = {
            "severity": primary.severity.value,
            "condition": primary.condition,
            "section": primary.section.code,
            "section_title": primary.section.title,
        }
        attributes.update(_members("macro", (r.macro for r in group)))
        out[code] = Entity(attributes, primary.provenance)
    return out


def guc_entities(records: Iterable[GucParameter]) -> dict[str, Entity]:
    out: dict[str, Entity] = {}
    for p in records:
        if p.name in out:
            raise SnapshotError(f"parameter {p.name} defined twice in {p.provenance.ref}")
        attributes: dict[str, Hashable] = {
            "type": p.type.value,
            "context": p.context,
            "group": p.group,
            "short_desc": p.short_desc,
            "long_desc": p.long_desc,
            "boot_val": p.boot_val,
            "min": p.min,
            "max": p.max,
            "enum_options": p.enum_options,
            "build_condition": p.build_condition,
        }
        attributes.update(_members("flag", p.flags))
        out[p.name] = Entity(attributes, p.provenance)
    return out


def default_entities(
    records: Iterable[GucParameter], symbols: SymbolTable
) -> tuple[dict[str, Entity], set[str]]:
    """Resolved defaults, one entity per parameter, and the symbols left unresolved.

    The evidence is the definition the value comes from (a macro or an option
    entry), or the parameter's entry when its default needs no substitution.
    """
    out: dict[str, Entity] = {}
    unresolved: set[str] = set()
    for p in records:
        r = resolve_default(p, symbols)
        unresolved |= r.unresolved
        out[p.name] = Entity({"default": r.value}, r.evidence or p.provenance)
    return out, unresolved


def enum_label_entities(records: Iterable[GucParameter], symbols: SymbolTable) -> dict[str, Entity]:
    """The values each enum parameter accepts, with its option table as evidence.

    Hidden entries are included: the server accepts them (`on` for
    `password_encryption` up to 13). Enum parameters whose table is not in the
    symbol files are absent.
    """
    out: dict[str, Entity] = {}
    for p in records:
        entries = enum_options(p, symbols)
        if not entries:
            continue
        first, last = entries[0].provenance, entries[-1].provenance
        assert first.line_start is not None
        assert last.line_start is not None
        span = Provenance.lines(first.path, first.ref, first.line_start, last.line_start)
        out[p.name] = Entity(_members("enum_label", (e.label for e in entries)), span)
    return out


def old_name_entities(records: Iterable[OldName]) -> dict[str, Entity]:
    """Accepted old names, one entity per current parameter name.

    Only parameters with an old name at the release are present, so the
    history of a member starts where guc.c first maps it.
    """
    by_current: dict[str, list[OldName]] = {}
    for r in records:
        by_current.setdefault(r.current, []).append(r)
    return {
        current: Entity(_members("old_name", (n.old for n in names)), names[0].provenance)
        for current, names in by_current.items()
    }


def _members(prefix: str, members: Iterable[str]) -> dict[str, Hashable]:
    return {f"{prefix}:{m}": True for m in members}


def build_histories(snapshots: Sequence[Snapshot]) -> dict[str, EntityHistory]:
    """Histories for every key seen in any snapshot.

    Presence is observed at every snapshot; absence is evidenced by the
    snapshot's source file. An attribute is observed only where the entity is
    present, so its runs may span releases where the entity is absent;
    callers check presence first.
    """
    if len({s.version for s in snapshots}) != len(snapshots):
        raise SnapshotError("two snapshots of the same version")
    keys = sorted({k for s in snapshots for k in s.entities})
    out: dict[str, EntityHistory] = {}
    for key in keys:
        presence = [Observation(s.version, key in s.entities, _evidence(s, key)) for s in snapshots]
        history = EntityHistory(key, runs(presence))
        names = sorted(
            {a for s in snapshots if key in s.entities for a in s.entities[key].attributes}
        )
        for name in names:
            observed: list[Observation[Hashable]] = [
                Observation(s.version, s.entities[key].attributes.get(name), _evidence(s, key))
                for s in snapshots
                if key in s.entities
            ]
            history.attributes[name] = runs(observed)
        out[key] = history
    return out


def _evidence(snapshot: Snapshot, key: str) -> Provenance:
    entity = snapshot.entities.get(key)
    return entity.evidence if entity is not None else snapshot.source
