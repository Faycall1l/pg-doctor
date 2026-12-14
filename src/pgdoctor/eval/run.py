"""Run the agent over benchmark items, appending one JSON record per item.

Runs are resumable: items already present in the output file are skipped, so
an interrupted run (network, server restart) continues where it stopped.
"""

from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any
from urllib.parse import unquote

from pgdoctor.agent.llm import LlmError
from pgdoctor.agent.loop import Abstention, Agent, Answer
from pgdoctor.core.versions import PgVersion
from pgdoctor.eval.items import Item
from pgdoctor.eval.score import Record

__all__ = ["load_records", "run"]

_SUBJECT_IRI = re.compile(
    r"<https://faycall1l\.github\.io/pg-doctor/id/(?:parameter|sqlstate)/([^>]+)>"
)


def run(
    agent: Agent,
    items: Sequence[Item],
    out: Path,
    meta: dict[str, Any],
    progress: Callable[[int, int, Item, dict[str, Any]], None] | None = None,
) -> None:
    done = {json.loads(line)["item_id"] for line in _lines(out)}
    todo = [i for i in items if i.id not in done]
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("a") as f:
        for n, item in enumerate(todo, 1):
            started = time.monotonic()
            try:
                result: Answer | Abstention | None = agent.ask(
                    item.question, PgVersion.parse(item.version)
                )
                error = None
            except LlmError as e:
                result, error = None, str(e)
            row = _record(item, result, error, time.monotonic() - started, meta)
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            if progress is not None:
                progress(n, len(todo), item, row)


def _record(
    item: Item,
    result: Answer | Abstention | None,
    error: str | None,
    latency: float,
    meta: dict[str, Any],
) -> dict[str, Any]:
    base: dict[str, Any] = {"item_id": item.id, "latency": round(latency, 3), **meta}
    if result is None:
        return {**base, "answered": False, "reason": "error", "detail": error}
    steps = [{"outcome": s.outcome, "detail": s.detail, "sparql": s.sparql} for s in result.steps]
    if isinstance(result, Abstention):
        return {
            **base,
            "answered": False,
            "reason": result.reason.value,
            "detail": result.detail,
            "steps": steps,
        }
    return {
        **base,
        "answered": True,
        "reason": None,
        "answer": result.text,
        "sources": list(result.sources),
        "rows": [dict(r) for r in result.rows],
        "sparql": result.sparql,
        "steps": steps,
    }


def load_records(path: Path) -> list[Record]:
    records = []
    for line in _lines(path):
        d = json.loads(line)
        values = tuple(str(v) for row in d.get("rows", []) for v in row.values() if v is not None)
        subjects = tuple(unquote(m) for m in _SUBJECT_IRI.findall(d.get("sparql") or ""))
        records.append(
            Record(
                d["item_id"],
                d["answered"],
                d["reason"],
                tuple(d.get("sources", [])),
                values,
                float(d["latency"]),
                subjects,
            )
        )
    return records


def _lines(path: Path) -> list[str]:
    return [ln for ln in path.read_text().splitlines() if ln.strip()] if path.exists() else []
