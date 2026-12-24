# PG-Doctor

Answers PostgreSQL support questions for a specific server version. Each
answer comes with the SPARQL query that produced it and the source lines it
rests on, or a stated reason for not answering.

It also checks a server before an upgrade: from one read-only query on
`pg_settings`, it lists the settings that stop existing, change default or
change context at the target version, each with the source lines it rests on.

## Approach

1. Parse files from the PostgreSQL repository at each release tag (error codes,
   configuration parameters, symbol definitions, release notes). Every record keeps
   its file, tag and line span.
2. Diff the per-tag snapshots to get the versions in which each fact holds.
3. Store the result as RDF under a small OWL ontology, validated with SHACL.
4. An LLM translates a question into SPARQL over that graph, runs it, repairs
   it on errors, and answers from the rows with citations or abstains.
5. Diagnostics compare a server's `pg_settings` with the graph at its version
   and at an upgrade target (ADR-0006), with defaults resolved through the
   tree's macros and enum tables (ADR-0007); no LLM is involved.
6. Evaluate on question sets with version traps and unanswerable items, against
   text-retrieval and closed-book baselines (`bench/README.md`).

Short technical report: `docs/REPORT.md`.
Design and references: `docs/ARCHITECTURE.md`, `docs/METHODS.md`, `docs/adr/`.
Prior work: `docs/research/related-work.md`.

## Status

Graph: 57 releases (9.6.0 to 19.0), 457 parameters, 264 SQLSTATE codes,
594 release note entries linked to the parameters they name.
Held-out free-form questions (bench v2, run once): strict accuracy 0.921
[0.871, 0.964] and no wrong answers among those answered, against 0.550 for
BM25 retrieval over the same sources (value accuracy; PG-Doctor's is also
0.921). The questions are generated from the graph, and `docs/REPORT.md` lists
what the comparison does and does not support.

Diagnostics on five stock servers (12 to 18) agree with the graph on existence
and context, with one disagreement on defaults (a packaging patch). The upgrade
check from 12.22 to 18.7 matches the real servers' removed parameters and
default changes exactly. Upgrade trials with changed configurations are judged
by whether the newer server starts: on a held-out 10 to 13 set, 4 of 4 rejected
settings were predicted, with no false alarm.

Reference documentation is not ingested. Results are recorded in
`docs/research/EXPERIMENTS.md` and features in `CHANGELOG.md`.

## Development

```sh
uv sync --extra dev
uv run ruff check && uv run mypy && uv run pytest

# Build the graph from the pinned releases (downloads ~2 MB on first run)
uv run python -m pgdoctor.build      # -> data/build/pgdoctor.nt, SHACL-validated

# Ask a question (any OpenAI-compatible endpoint; see .env.example)
set -a && source .env && set +a
uv run python -m pgdoctor.agent "Does max_connections need a restart?" --version 15.4

# Upgrade check from a psql export (nothing to install on the server)
psql -XAt -c "COPY ($(uv run python -m pgdoctor.diagnostics sql)) TO STDOUT WITH CSV HEADER" > settings.csv
uv run python -m pgdoctor.diagnostics upgrade --csv settings.csv --target 18.0
# or connect directly (read-only session): uv sync --extra live; --dsn postgresql://...
```

Working agreement: `AGENTS.md`.
