"""Command line: ask a question about a PostgreSQL version.

    python -m pgdoctor.agent "Does max_connections need a restart?" --version 15.4

Needs PGD_LLM_BASE_URL, PGD_LLM_API_KEY and PGD_LLM_MODEL (see agent/llm.py) and a
graph built with `python -m pgdoctor.build`.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from pgdoctor.agent.llm import LlmConfig, LlmError, OpenAICompatibleClient
from pgdoctor.agent.loop import Abstention, Agent
from pgdoctor.core.versions import PgVersion, VersionSyntaxError
from pgdoctor.kg.store import GraphStore


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m pgdoctor.agent")
    parser.add_argument("question")
    parser.add_argument("--version", required=True, help="server version, e.g. 15.4")
    parser.add_argument("--graph", type=Path, default=Path("data/build/pgdoctor.nt"))
    parser.add_argument("--show-query", action="store_true")
    args = parser.parse_args(argv)

    try:
        version = PgVersion.parse(args.version)
        model = OpenAICompatibleClient(LlmConfig.from_env())
    except (VersionSyntaxError, LlmError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    if not args.graph.exists():
        print(f"error: {args.graph} not found; run python -m pgdoctor.build", file=sys.stderr)
        return 2

    agent = Agent(GraphStore.from_ntriples([args.graph]), model)
    try:
        result = agent.ask(args.question, version)
    except LlmError as e:
        print(f"error: {e}", file=sys.stderr)
        return 1

    if isinstance(result, Abstention):
        print(f"No answer ({result.reason.value}): {result.detail}")
    else:
        print(result.text)
        for gap in result.caveats:
            print(
                f"note: {gap.identifier} {gap.aspect} changed between {gap.last_seen} "
                f"and {gap.next_seen}; the exact release is not in the graph"
            )
        print("sources:")
        for source in result.sources:
            print(f"  {source}")
        if args.show_query:
            print(f"\n{result.sparql}")
    if args.show_query or isinstance(result, Abstention):
        for i, step in enumerate(result.steps, 1):
            print(f"step {i}: {step.outcome} {step.detail}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
