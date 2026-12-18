"""Upgrade readiness: what changes for this server's settings at a target version.

For each setting the server reports, the graph is read at the server's version
and at the target (ADR-0006):

- `removed`: the parameter does not exist at the target. If it is set in a
  configuration file the new server will not start (guc.c: "During postmaster
  startup, any error is fatal"), so the finding is blocking.
- `default_changed`: the setting is left at its compiled-in default and the
  default differs at the target, so behaviour changes without any edit.
  Differences involving C symbols are reported as `symbolic_default` instead,
  since a literal replaced by a macro of the same value looks the same
  (ADR-0004).
- `context_changed`: an explicitly set parameter changes context (for example
  from reloadable to restart-only), which changes how it is operated.
- `uncertain`: the fact changed at a release the graph did not read between
  the two versions; the finding says between which releases.
- `pending_restart`: the server reports a changed value that waits for a
  restart; independent of the target, reported with the parameter's context.

Every finding cites the permalinks of the statements it rests on.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from enum import Enum

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.facts import (
    Fact,
    Note,
    Status,
    coverage,
    enum_labels,
    old_names,
    parameter_facts,
    release_notes,
)
from pgdoctor.diagnostics.settings import ServerSetting, ServerSnapshot
from pgdoctor.diagnostics.values import (
    CONTEXTS,
    matches_build,
    matching_condition,
    same_value,
)
from pgdoctor.kg.store import GraphStore

__all__ = ["Finding", "Kind", "Severity", "UpgradeReport", "upgrade_report"]


class Kind(Enum):
    REMOVED = "removed"
    DEFAULT_CHANGED = "default_changed"
    SYMBOLIC_DEFAULT = "symbolic_default"
    # The server's compiled-in default is no value the source gives at its
    # version: a patched or differently configured build.
    PATCHED_DEFAULT = "patched_default"
    # Gone under this name, but the target maps the name to its successor.
    RENAMED = "renamed"
    # A value written in a configuration file that the target does not accept.
    INVALID_VALUE = "invalid_value"
    CONTEXT_CHANGED = "context_changed"
    UNCERTAIN = "uncertain"
    PENDING_RESTART = "pending_restart"


class Severity(Enum):
    """Ordered from most to least urgent."""

    BLOCKING = 0
    CHANGE = 1
    INFO = 2


@dataclass(frozen=True, slots=True)
class Finding:
    kind: Kind
    severity: Severity
    parameter: str
    detail: str
    sources: tuple[str, ...]
    # First release observed with the new state, when the finding is a change.
    changed_in: str | None = None
    # Release notes of (current, target] naming the parameter; those of
    # `changed_in` first, then migration notes, then by release.
    notes: tuple[Note, ...] = ()


@dataclass(frozen=True, slots=True)
class UpgradeReport:
    current: PgVersion
    target: PgVersion
    findings: tuple[Finding, ...]
    checked: int
    custom: tuple[str, ...] = field(default_factory=tuple)  # extension settings, skipped
    not_in_graph: tuple[str, ...] = field(default_factory=tuple)
    # Whether written values were checked (pg_file_settings was read).
    values_checked: bool = False


def upgrade_report(store: GraphStore, snapshot: ServerSnapshot, target: PgVersion) -> UpgradeReport:
    first, last = coverage(store)
    for version in (snapshot.version, target):
        if not first <= version <= last:
            raise ValueError(f"{version} is outside the graph ({first} to {last})")
    if target <= snapshot.version:
        raise ValueError(f"target {target} is not after the server's {snapshot.version}")
    settings = [s for s in snapshot.settings if not s.is_custom]
    names = [s.name for s in settings]
    constants = snapshot.build_constants()
    now = _bound(parameter_facts(store, names, snapshot.version), constants)
    then = _bound(parameter_facts(store, names, target), constants)
    accepted = old_names(store, names, target)
    findings: list[Finding] = []
    missing: list[str] = []
    for s in settings:
        if s.name not in now and s.name not in then:
            missing.append(s.name)
            continue
        findings += _compare(
            s, now.get(s.name, {}), then.get(s.name, {}), target, accepted.get(s.name)
        )
    if snapshot.file_settings:
        findings += _values(store, snapshot, then, target)
    notes = release_notes(store, {f.parameter for f in findings}, snapshot.version, target)
    findings = [replace(f, notes=_ranked(notes.get(f.parameter, []), f)) for f in findings]
    findings.sort(key=lambda f: (f.severity.value, f.kind.value, f.parameter))
    return UpgradeReport(
        current=snapshot.version,
        target=target,
        findings=tuple(findings),
        checked=len(settings) - len(missing),
        custom=tuple(s.name for s in snapshot.settings if s.is_custom),
        not_in_graph=tuple(missing),
        values_checked=bool(snapshot.file_settings),
    )


_UNKNOWN = Fact("exists", Status.UNCERTAIN, None, (), ("", ""))


def _values(
    store: GraphStore,
    snapshot: ServerSnapshot,
    then: dict[str, dict[str, Fact]],
    target: PgVersion,
) -> list[Finding]:
    """Written enum values the target does not accept.

    Enum values are compared case-insensitively, as the server does. Values of
    other types are not checked: a boolean takes any spelling, and numbers
    would need the target's bounds and units.
    """
    written = {
        name: f
        for name, f in snapshot.written().items()
        if f.setting is not None and (then.get(name, {}).get("exists") or _UNKNOWN).value == "true"
    }
    found: list[Finding] = []
    for name, (labels, sources) in sorted(enum_labels(store, written, target).items()):
        f = written[name]
        value = f.setting or ""
        if value.lower() in {label.lower() for label in labels}:
            continue
        where = f"{f.sourcefile} line {f.sourceline}" if f.sourcefile else "a configuration file"
        accepted = ", ".join(sorted(label for label in labels if label)) or "(none)"
        found.append(
            Finding(
                Kind.INVALID_VALUE,
                Severity.BLOCKING,
                name,
                f"set to '{value}' in {where}, which {target} does not accept "
                f"(accepted: {accepted}); the server will not start",
                sources,
            )
        )
    return found


def _ranked(notes: list[Note], finding: Finding) -> tuple[Note, ...]:
    """Notes of the release where the change happened first, then migration notes."""
    return tuple(sorted(notes, key=lambda n: (n.version != finding.changed_in, not n.migration)))


def _bound(
    facts: dict[str, dict[str, Fact]], constants: Mapping[str, str]
) -> dict[str, dict[str, Fact]]:
    return {n: {a: f.bound(constants) for a, f in by.items()} for n, by in facts.items()}


def _compare(
    s: ServerSetting,
    now: dict[str, Fact],
    then: dict[str, Fact],
    target: PgVersion,
    renamed_to: tuple[str, tuple[str, ...]] | None = None,
) -> list[Finding]:
    found: list[Finding] = []
    if s.pending_restart:
        context = now.get("context")
        found.append(
            Finding(
                Kind.PENDING_RESTART,
                Severity.INFO,
                s.name,
                f"a changed value waits for a restart (context {s.context})",
                context.sources if context else (),
            )
        )
    exists = then.get("exists")
    if exists is None:
        return found
    if exists.status is Status.UNCERTAIN:
        found.append(_uncertain(s.name, exists, target, "presence"))
        return found
    if exists.value == "false" and renamed_to is not None:
        current, sources = renamed_to
        found.append(
            Finding(
                Kind.RENAMED,
                Severity.INFO if s.is_default else Severity.CHANGE,
                s.name,
                f"is {current} at {target}; the old name is still accepted and maps to it",
                tuple(sorted({*exists.sources, *sources})),
                changed_in=exists.observed[0],
            )
        )
        return found
    if exists.value == "false":
        set_in_file = s.source == "configuration file"
        found.append(
            Finding(
                Kind.REMOVED,
                Severity.BLOCKING
                if set_in_file
                else (Severity.INFO if s.is_default else Severity.CHANGE),
                s.name,
                f"does not exist at {target} (absent from {exists.observed[0]} on)"
                + (
                    "; it is set in a configuration file, so the server will not start"
                    if set_in_file
                    else ""
                ),
                exists.sources,
                changed_in=exists.observed[0],
            )
        )
        return found
    if s.is_default:
        found += _default(s, now.get("defaultValue"), then.get("defaultValue"), target)
    else:
        found += _context(s.name, now.get("context"), then.get("context"), target)
    return found


def _default(
    s: ServerSetting, now: Fact | None, then: Fact | None, target: PgVersion
) -> list[Finding]:
    """A change of the default of a setting the server leaves at its default.

    The server's `boot_val` is the default of its build. A target default with
    build alternatives is read for the same build when the server's value picks
    one condition at the current version and the target has that condition;
    otherwise a change is reported only if no build of the target has the
    server's value.
    """
    if now is None or then is None:
        return []
    if then.status is Status.UNCERTAIN:
        return [_uncertain(s.name, then, target, "default")]
    if (now.value, now.alternatives) == (then.value, then.alternatives):
        return []  # the same in the source: nothing to compare
    sources = tuple(sorted({*now.sources, *then.sources}))
    if _explains(now, s.boot_val) is False:
        return [
            Finding(
                Kind.PATCHED_DEFAULT,
                Severity.INFO,
                s.name,
                f"this server's default {s.boot_val} is not the source's at {now.observed[1]}"
                f" ({_describe(now)}): the build changes it, so compare by hand",
                sources,
            )
        ]
    after = then.value
    if after is None:
        condition = matching_condition(now.alternatives, s.boot_val)
        after = dict(then.alternatives).get(condition or "")
    if after is not None:
        same = same_value(after, s.boot_val)
    else:
        same = matches_build(then.alternatives, s.boot_val)
        after = _describe(then)
    if same is True:
        return []
    kind, severity = (
        (Kind.DEFAULT_CHANGED, Severity.CHANGE)
        if same is False
        else (Kind.SYMBOLIC_DEFAULT, Severity.INFO)
    )
    return [
        Finding(
            kind,
            severity,
            s.name,
            f"left at its default, which is {s.boot_val} on this server and {after} at {target}"
            f" (from {then.observed[0]})",
            sources,
            changed_in=then.observed[0],
        )
    ]


def _explains(fact: Fact, server: str | None) -> bool | None:
    """Whether the source's default, for some build, is the server's value."""
    if fact.value is not None or not fact.alternatives:
        return same_value(fact.value, server)
    return matches_build(fact.alternatives, server)


def _describe(fact: Fact) -> str:
    if fact.value is not None or not fact.alternatives:
        return str(fact.value)
    return " or ".join(f"{v} ({c})" for c, v in fact.alternatives)


def _context(name: str, now: Fact | None, then: Fact | None, target: PgVersion) -> list[Finding]:
    if now is None or then is None:
        return []
    if then.status is Status.UNCERTAIN:
        return [_uncertain(name, then, target, "context")]
    if now.value == then.value or now.value is None or then.value is None:
        return []
    before, after = CONTEXTS.get(now.value, now.value), CONTEXTS.get(then.value, then.value)
    return [
        Finding(
            Kind.CONTEXT_CHANGED,
            Severity.CHANGE,
            name,
            f"context changes from {before} to {after} at {target} (from {then.observed[0]})",
            tuple(sorted({*now.sources, *then.sources})),
            changed_in=then.observed[0],
        )
    ]


def _uncertain(name: str, fact: Fact, target: PgVersion, what: str) -> Finding:
    return Finding(
        Kind.UNCERTAIN,
        Severity.CHANGE,
        name,
        f"{what} changed at a release the graph did not read: {fact.value} up to"
        f" {fact.observed[1]}, {fact.after} later; cannot say which holds at {target}",
        fact.sources,
    )
