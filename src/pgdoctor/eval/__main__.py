"""Command line for the benchmark.

    python -m pgdoctor.eval generate [--graph G] [--out bench/items.v1.jsonl] [--seed 1]
    python -m pgdoctor.eval features [--graph G] --out bench/items.v3.jsonl [--seed 3]
    python -m pgdoctor.eval freeform --exclude bench/items.v1.jsonl --out bench/items.v2.jsonl
        [--seed 2]
    python -m pgdoctor.eval run --split dev --out bench/runs/NAME.jsonl
        [--system pg-doctor|oneshot|closed-book|rag|rag-versioned|rag-2hop]
        [--items I] [--graph G] [--corpus C]
    python -m pgdoctor.eval extract bench/runs/NAME.jsonl   # value extraction for value accuracy
    python -m pgdoctor.eval report bench/runs/NAME.jsonl [--items I] [--split dev]
    python -m pgdoctor.eval compare REFERENCE.jsonl OTHER.jsonl [...] [--split test]

`run` reads the model from PGD_LLM_* (agent/llm.py) and records it with each result.
"""

from __future__ import annotations

import argparse
import json
import subprocess
import sys
from collections import Counter
from dataclasses import replace
from pathlib import Path
from typing import Any

from pgdoctor.agent.llm import ChatModel, LlmConfig, LlmError, OpenAICompatibleClient
from pgdoctor.agent.loop import Agent
from pgdoctor.eval.compare import compare
from pgdoctor.eval.freeform import STYLES, rewrite
from pgdoctor.eval.generate import generate
from pgdoctor.eval.generate_features import generate_features
from pgdoctor.eval.items import Expect, Item, load_items, save_items
from pgdoctor.eval.run import load_records, run
from pgdoctor.eval.score import report
from pgdoctor.eval.systems import AgentSystem, ClosedBook, System, TextRag, load_chunks
from pgdoctor.eval.value import (
    extract,
    load_values,
    strict_accuracy,
    value_correct,
    value_report,
)
from pgdoctor.kg.store import GraphStore

DEFAULT_ITEMS = Path("bench/items.v1.jsonl")
DEFAULT_GRAPH = Path("data/build/pgdoctor.nt")
DEFAULT_CORPUS = Path("data/build/corpus.jsonl")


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
    ft = sub.add_parser("features", help="v3: resolved defaults, old names, release notes")
    ft.add_argument("--graph", type=Path, default=DEFAULT_GRAPH)
    ft.add_argument("--out", type=Path, required=True)
    ft.add_argument("--seed", type=int, default=3)
    ft.add_argument("--exclude", type=Path, action="append", default=[], help="earlier item sets")
    f = sub.add_parser("freeform", help="mint items on unused subjects and rewrite them")
    f.add_argument("--graph", type=Path, default=DEFAULT_GRAPH)
    f.add_argument("--exclude", type=Path, required=True, help="item set whose subjects to avoid")
    f.add_argument("--out", type=Path, required=True)
    f.add_argument("--seed", type=int, default=2)
    r = sub.add_parser("run")
    r.add_argument("--items", type=Path, default=DEFAULT_ITEMS)
    r.add_argument("--graph", type=Path, default=DEFAULT_GRAPH)
    r.add_argument("--split", choices=["dev", "test"], required=True)
    r.add_argument("--out", type=Path, required=True)
    r.add_argument(
        "--system",
        choices=[
            "pg-doctor",
            "oneshot",
            "abl-norepair",
            "abl-noground",
            "abl-noglossary",
            "closed-book",
            "rag",
            "rag-versioned",
            "rag-2hop",
        ],
        default="pg-doctor",
    )
    r.add_argument("--corpus", type=Path, default=DEFAULT_CORPUS)
    c = sub.add_parser("compare", help="paired value-accuracy tests against a reference run")
    c.add_argument("reference", type=Path)
    c.add_argument("others", type=Path, nargs="+")
    c.add_argument("--items", type=Path, default=DEFAULT_ITEMS)
    c.add_argument("--split", choices=["dev", "test"])
    x = sub.add_parser("extract")
    x.add_argument("results", type=Path)
    x.add_argument("--items", type=Path, default=DEFAULT_ITEMS)
    p = sub.add_parser("report")
    p.add_argument("results", type=Path)
    p.add_argument("--items", type=Path, default=DEFAULT_ITEMS)
    p.add_argument("--split", choices=["dev", "test"])
    args = parser.parse_args(argv)

    if args.command in ("generate", "features"):
        store = GraphStore.from_ntriples([args.graph])
        if args.command == "generate":
            items = generate(store, seed=args.seed)
        else:
            used = frozenset(i.subject for p in args.exclude for i in load_items(p))
            items = generate_features(store, seed=args.seed, exclude=used)
        save_items(args.out, items)
        counts = Counter((i.kind.value, i.split) for i in items)
        print(f"wrote {len(items)} items to {args.out}")
        for (kind, split), n in sorted(counts.items()):
            print(f"  {kind:<22}{split:<5}{n}")
        return 0

    if args.command == "freeform":
        return _freeform(args.graph, args.exclude, args.out, args.seed)

    if args.command == "extract":
        return _extract(args.results, load_items(args.items))

    items = _select(load_items(args.items), args.split)
    if args.command == "run":
        try:
            config = LlmConfig.from_env()
        except LlmError as e:
            print(f"error: {e}", file=sys.stderr)
            return 2
        model = OpenAICompatibleClient(config)
        system = _system(args.system, model, args.graph, args.corpus)
        meta: dict[str, Any] = {
            "system": system.name,
            "model": config.model,
            "extra_body": config.extra_body,
            "commit": _commit(),
        }

        def progress(n: int, total: int, item: Item, row: dict[str, Any]) -> None:
            status = "answer" if row["answered"] else row["reason"]
            print(f"[{n}/{total}] {item.id:<26} {status:<22} {row['latency']:.1f}s", flush=True)

        run(system, items, args.out, meta, progress)
        return 0

    if args.command == "compare":
        reference = _value_flags(args.reference, items)
        others = {p.stem: _value_flags(p, items) for p in args.others}
        print(f"reference: {args.reference.stem} (value accuracy, exact McNemar, Holm)")
        for result in compare(reference, others):
            print(
                f"  vs {result.other:<45} reference-only {result.only_reference:>3}  "
                f"other-only {result.only_other:>3}  p={result.p:.2g}  p_holm={result.p_holm:.2g}"
            )
        return 0

    records = load_records(args.results)
    for line in report(items, records).lines():
        print(line)
    values = load_values(_values_path(args.results))
    missing = {r.item_id for r in records} - values.keys()
    if values and missing:
        print(f"value metrics skipped: {len(missing)} answers not yet extracted (rerun extract)")
    elif values:
        answered = {r.item_id: r.answered for r in records}
        overall, by_kind = value_report(items, answered, values)
        print(f"value accuracy (answerable) {overall}")
        print(f"strict accuracy             {strict_accuracy(items, records, values)}")
        for kind, interval in by_kind.items():
            print(f"  {kind:<22}{interval}")
    return 0


def _system(name: str, model: ChatModel, graph: Path, corpus: Path) -> System:
    if name == "pg-doctor":
        return AgentSystem(Agent(GraphStore.from_ntriples([graph]), model))
    if name == "closed-book":
        return ClosedBook(model)
    if name == "oneshot":
        return AgentSystem(
            Agent(GraphStore.from_ntriples([graph]), model, max_repairs=0, grounded=False),
            name="oneshot",
        )
    if name in ("abl-norepair", "abl-noground", "abl-noglossary"):
        store = GraphStore.from_ntriples([graph])
        agent = {
            "abl-norepair": Agent(store, model, max_repairs=0),
            "abl-noground": Agent(store, model, grounded=False),
            "abl-noglossary": Agent(store, model, glossary=False),
        }[name]
        return AgentSystem(agent, name=name)
    if name == "rag-2hop":
        return TextRag(model, load_chunks(corpus), versioned=False, two_hop=True)
    return TextRag(model, load_chunks(corpus), versioned=name == "rag-versioned")


def _value_flags(results: Path, items: list[Item]) -> dict[str, bool]:
    """Value correctness per answerable item; abstentions count as wrong."""
    answered = {r.item_id: r.answered for r in load_records(results)}
    values = load_values(_values_path(results))
    if missing := answered.keys() - values.keys():
        raise SystemExit(f"error: {results}: {len(missing)} answers not yet extracted")
    return {
        i.id: answered[i.id] and value_correct(i, values.get(i.id))
        for i in items
        if i.expect is Expect.ANSWER and i.id in answered
    }


def _freeform(graph: Path, exclude: Path, out: Path, seed: int) -> int:
    """Write a held-out set of rewritten items (resumable; every item is test)."""
    try:
        model = OpenAICompatibleClient(LlmConfig.from_env())
    except LlmError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    used = frozenset(i.subject for i in load_items(exclude))
    minted = generate(GraphStore.from_ntriples([graph]), seed=seed, exclude=used)
    done = {i.id for i in load_items(out)} if out.exists() else set()
    tried = out.with_suffix(".dropped.txt")
    dropped = set(tried.read_text().split()) if tried.exists() else set()
    for n, item in enumerate(minted):
        if item.id in done or item.id in dropped:
            continue
        try:
            new = rewrite(model, replace(item, split="test"), STYLES[n % len(STYLES)])
        except LlmError as e:
            print(f"error at {item.id}: {e} (rerun to resume)", file=sys.stderr)
            return 1
        if new is None:
            with tried.open("a") as f:
                f.write(item.id + "\n")
            print(f"dropped {item.id}")
            continue
        with out.open("a") as f:
            f.write(new.to_json() + "\n")
        print(f"{item.id:<26}{new.question[:90]}")
    return 0


def _values_path(results: Path) -> Path:
    return results.with_suffix(".values.jsonl")


def _extract(results: Path, items: list[Item]) -> int:
    """Extract the stated value of every answer in a run (resumable)."""
    try:
        model = OpenAICompatibleClient(LlmConfig.from_env())
    except LlmError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    by_id = {i.id: i for i in items}
    out = _values_path(results)
    done = load_values(out)
    with out.open("a") as f:
        for line in results.read_text().splitlines():
            d = json.loads(line)
            if d["item_id"] in done:
                continue
            try:
                value = extract(model, by_id[d["item_id"]], d["answer"]) if d["answered"] else None
            except LlmError as e:
                print(f"error at {d['item_id']}: {e} (rerun to resume)", file=sys.stderr)
                return 1
            f.write(json.dumps({"item_id": d["item_id"], "value": value}) + "\n")
            f.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
