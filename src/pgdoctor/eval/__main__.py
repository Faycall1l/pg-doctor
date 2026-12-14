"""Command line for the benchmark.

    python -m pgdoctor.eval generate [--graph G] [--out bench/items.v1.jsonl] [--seed 1]
    python -m pgdoctor.eval run --split dev --out bench/runs/NAME.jsonl [--items I] [--graph G]
    python -m pgdoctor.eval report bench/runs/NAME.jsonl [--items I] [--split dev]

`run` reads the model from PGD_LLM_* (agent/llm.py) and records it with each result.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from pgdoctor.agent.llm import LlmConfig, LlmError, OpenAICompatibleClient
from pgdoctor.agent.loop import Agent
from pgdoctor.eval.generate import generate
from pgdoctor.eval.items import Item, load_items, save_items
from pgdoctor.eval.run import load_records, run
from pgdoctor.eval.score import report
from pgdoctor.kg.store import GraphStore

DEFAULT_ITEMS = Path("bench/items.v1.jsonl")
DEFAULT_GRAPH = Path("data/build/pgdoctor.nt")


def _commit() -> str:
    """The checked-out commit, with a marker if the tree has uncommitted changes."""
    try:
        head = subprocess.run(
            ["git", "rev-parse", "HEAD"], capture_output=True, text=True, check=True
        ).stdout.strip()
        dirty = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return head + ("+dirty" if dirty else "")


def _select(items: list[Item], split: str | None) -> list[Item]:
    return [i for i in items if split is None or i.split == split]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pgdoctor.eval")
    sub = parser.add_subparsers(dest="command", required=True)
    g = sub.add_parser("generate")
    g.add_argument("--graph", type=Path, default=DEFAULT_GRAPH)
    g.add_argument("--out", type=Path, default=DEFAULT_ITEMS)
    g.add_argument("--seed", type=int, default=1)
    r = sub.add_parser("run")
    r.add_argument("--items", type=Path, default=DEFAULT_ITEMS)
    r.add_argument("--graph", type=Path, default=DEFAULT_GRAPH)
    r.add_argument("--split", choices=["dev", "test"], required=True)
    r.add_argument("--out", type=Path, required=True)
    p = sub.add_parser("report")
    p.add_argument("results", type=Path)
    p.add_argument("--items", type=Path, default=DEFAULT_ITEMS)
    p.add_argument("--split", choices=["dev", "test"])
    args = parser.parse_args(argv)

    if args.command == "generate":
        items = generate(GraphStore.from_ntriples([args.graph]), seed=args.seed)
        save_items(args.out, items)
        counts = Counter((i.kind.value, i.split) for i in items)
        print(f"wrote {len(items)} items to {args.out}")
        for (kind, split), n in sorted(counts.items()):
            print(f"  {kind:<22}{split:<5}{n}")
        return 0

    items = _select(load_items(args.items), args.split)
    if args.command == "run":
        try:
            config = LlmConfig.from_env()
        except LlmError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        agent = Agent(GraphStore.from_ntriples([args.graph]), OpenAICompatibleClient(config))
        meta: dict[str, Any] = {
            "model": config.model,
            "extra_body": config.extra_body,
            "commit": _commit(),
        }

        def progress(n: int, total: int, item: Item, row: dict[str, Any]) -> None:
            status = "answer" if row["answered"] else row["reason"]
            print(f"[{n}/{total}] {item.id:<26} {status:<22} {row['latency']:.1f}s", flush=True)

        run(agent, items, args.out, meta, progress)
        return 0

    for line in report(items, load_records(args.results)).lines():
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
