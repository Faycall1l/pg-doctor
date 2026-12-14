# PG-Doctor

Answers PostgreSQL support questions for a specific server version. Each
answer comes with the SPARQL query that produced it and the source lines it
rests on, or a stated reason for not answering.

Example target output:

    wal_keep_segments was removed in 13. On your server (15.4) use wal_keep_size
    (current value: 0, read from pg_settings).
      evidence: postgresql.conf.sample @ REL_12_22 line 289 (present)
                postgresql.conf.sample @ REL_13_0 line 292 (wal_keep_size; wal_keep_segments absent)

## Approach

1. Parse files from the PostgreSQL repository at each release tag (error codes,
   configuration parameters, release notes, reference docs). Every record keeps
   its file, tag and line span.
2. Diff the per-tag snapshots to get the versions in which each fact holds.
3. Store the result as RDF under a small OWL ontology, validated with SHACL.
4. An LLM translates a question into SPARQL over that graph, runs it, repairs
   it on errors, and can also run read-only SQL against the user's server.
5. Evaluate on a question set with gold queries, version-dependent traps and
   unanswerable items.

Design and references: `docs/ARCHITECTURE.md`, `docs/METHODS.md`, `docs/adr/`.
Prior work: `docs/research/related-work.md`.

## Status

Under construction. `CHANGELOG.md` lists what works; nothing else is implied.

## Development

```sh
uv sync --extra dev
uv run ruff check && uv run mypy && uv run pytest

# Build the graph from the pinned releases (downloads ~2 MB on first run)
uv run python -m pgdoctor.build      # -> data/build/pgdoctor.nt, SHACL-validated

# Ask a question (any OpenAI-compatible endpoint; see .env.example)
set -a && source .env && set +a
uv run python -m pgdoctor.agent "Does max_connections need a restart?" --version 15.4
```

Working agreement: `AGENTS.md`.
