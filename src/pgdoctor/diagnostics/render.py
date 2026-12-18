"""Reports as Markdown for people and JSON for tools."""

from __future__ import annotations

import json
from typing import Any

from pgdoctor.diagnostics.agreement import Agreement
from pgdoctor.diagnostics.upgrade import Severity, UpgradeReport

__all__ = ["agreement_markdown", "upgrade_json", "upgrade_markdown"]

_HEADINGS = {
    Severity.BLOCKING: "Blocking: fix before upgrading",
    Severity.CHANGE: "Changes in behaviour or operation",
    Severity.INFO: "For information",
}


_NOTES_SHOWN = 3
_CLIP = 280


def _clip(text: str) -> str:
    return text if len(text) <= _CLIP else text[: _CLIP - 1].rsplit(" ", 1)[0] + " …"


def upgrade_markdown(r: UpgradeReport) -> str:
    lines = [
        f"# Upgrade check: PostgreSQL {r.current} → {r.target}",
        "",
        f"{r.checked} settings checked against the graph; "
        f"{len(r.findings)} findings. "
        f"Skipped: {len(r.custom)} extension settings, {len(r.not_in_graph)} not in the graph.",
    ]
    if not r.values_checked:
        lines += [
            "",
            "Values as written in the configuration files were not checked: "
            "that needs pg_file_settings (see `sql --file-settings`).",
        ]
    for severity in Severity:
        found = [f for f in r.findings if f.severity is severity]
        if not found:
            continue
        lines += ["", f"## {_HEADINGS[severity]}", ""]
        for f in found:
            lines.append(f"- **{f.parameter}** ({f.kind.value}): {f.detail}")
            lines += [f"  - evidence: {s}" for s in f.sources]
            for n in f.notes[:_NOTES_SHOWN]:
                label = f"{n.version}, migration" if n.migration else n.version
                lines.append(f"  - release note ({label}): {_clip(n.text)} {n.source}")
            if len(f.notes) > _NOTES_SHOWN:
                lines.append(f"  - and {len(f.notes) - _NOTES_SHOWN} more release notes")
    if not r.findings:
        lines += ["", "No findings."]
    return "\n".join(lines) + "\n"


def upgrade_json(r: UpgradeReport) -> str:
    data: dict[str, Any] = {
        "current": str(r.current),
        "target": str(r.target),
        "checked": r.checked,
        "custom": list(r.custom),
        "not_in_graph": list(r.not_in_graph),
        "values_checked": r.values_checked,
        "findings": [
            {
                "kind": f.kind.value,
                "severity": f.severity.name.lower(),
                "parameter": f.parameter,
                "detail": f.detail,
                "sources": list(f.sources),
                "notes": [
                    {
                        "version": n.version,
                        "migration": n.migration,
                        "text": n.text,
                        "source": n.source,
                    }
                    for n in f.notes
                ],
            }
            for f in r.findings
        ],
    }
    return json.dumps(data, indent=2) + "\n"


def agreement_markdown(a: Agreement, version: str) -> str:
    lines = [
        f"# Graph vs server at PostgreSQL {version}",
        "",
        "| Aspect | Agree | Disagree | Not comparable | Rate |",
        "|---|---|---|---|---|",
    ]
    for aspect, c in a.counts.items():
        rate = a.rate(aspect)
        shown = "n/a" if rate is None else f"{rate:.3f}"
        lines.append(
            f"| {aspect} | {c['agree']} | {c['disagree']} | {c['not_comparable']} | {shown} |"
        )
    if a.disagreements:
        lines += ["", "## Disagreements", ""]
        for d in a.disagreements:
            lines.append(f"- **{d.parameter}** {d.aspect}: graph `{d.graph}`, server `{d.server}`")
            lines += [f"  - evidence: {s}" for s in d.sources]
    if a.not_in_graph:
        lines += ["", f"Not in the graph: {', '.join(a.not_in_graph)}"]
    return "\n".join(lines) + "\n"
