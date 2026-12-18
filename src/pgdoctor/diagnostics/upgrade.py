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

from dataclasses import dataclass, field
from enum import Enum

from pgdoctor.core.versions import PgVersion
from pgdoctor.diagnostics.facts import Fact, Status, coverage, parameter_facts
from pgdoctor.diagnostics.settings import ServerSetting, ServerSnapshot
from pgdoctor.diagnostics.values import CONTEXTS, normalize
from pgdoctor.kg.store import GraphStore

__all__ = ["Finding", "Kind", "Severity", "UpgradeReport", "upgrade_report"]


class Kind(Enum):
    REMOVED = "removed"
    DEFAULT_CHANGED = "default_changed"
    SYMBOLIC_DEFAULT = "symbolic_default"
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


@dataclass(frozen=True, slots=True)
class UpgradeReport:
    current: PgVersion
    target: PgVersion
    findings: tuple[Finding, ...]
    checked: int
    custom: tuple[str, ...] = field(default_factory=tuple)  # extension settings, skipped
    not_in_graph: tuple[str, ...] = field(default_factory=tuple)


def upgrade_report(store: GraphStore, snapshot: ServerSnapshot, target: PgVersion) -> UpgradeReport:
    first, last = coverage(store)
    for version in (snapshot.version, target):
        if not first <= version <= last:
            raise ValueError(f"{version} is outside the graph ({first} to {last})")
    if target <= snapshot.version:
        raise ValueError(f"target {target} is not after the server's {snapshot.version}")
    settings = [s for s in snapshot.settings if not s.is_custom]
    names = [s.name for s in settings]
    now = parameter_facts(store, names, snapshot.version)
    then = parameter_facts(store, names, target)
    findings: list[Finding] = []
    missing: list[str] = []
    for s in settings:
        if s.name not in now and s.name not in then:
            missing.append(s.name)
            continue
        findings += _compare(s, now.get(s.name, {}), then.get(s.name, {}), target)
    findings.sort(key=lambda f: (f.severity.value, f.kind.value, f.parameter))
    return UpgradeReport(
        current=snapshot.version,
        target=target,
        findings=tuple(findings),
        checked=len(settings) - len(missing),
        custom=tuple(s.name for s in snapshot.settings if s.is_custom),
        not_in_graph=tuple(missing),
    )


def _compare(
    s: ServerSetting, now: dict[str, Fact], then: dict[str, Fact], target: PgVersion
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
            )
        )
        return found
    if s.is_default:
        found += _default(s.name, now.get("bootValue"), then.get("bootValue"), target)
    else:
        found += _context(s.name, now.get("context"), then.get("context"), target)
    return found


def _default(name: str, now: Fact | None, then: Fact | None, target: PgVersion) -> list[Finding]:
    if now is None or then is None:
        return []
    if then.status is Status.UNCERTAIN:
        return [_uncertain(name, then, target, "default")]
    if now.value is None or then.value is None or now.value == then.value:
        return []
    sources = tuple(sorted({*now.sources, *then.sources}))
    before, after = normalize(now.value), normalize(then.value)
    comparable = before is not None and after is not None
    if comparable and before == after:  # e.g. 1024 and 1024L
        return []
    kind, severity = (
        (Kind.DEFAULT_CHANGED, Severity.CHANGE)
        if comparable
        else (Kind.SYMBOLIC_DEFAULT, Severity.INFO)
    )
    return [
        Finding(
            kind,
            severity,
            name,
            f"left at its default, which is {now.value} now and {then.value} at {target}"
            f" (from {then.observed[0]})",
            sources,
        )
    ]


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
