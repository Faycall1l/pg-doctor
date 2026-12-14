# PG-Doctor

A PostgreSQL support agent that answers *for your version*, shows its query,
cites its evidence, and abstains when it cannot ground an answer.

> "`wal_keep_segments` was removed in PostgreSQL 13; on your 15.4 server the
> equivalent is `wal_keep_size` (currently `0`, observed via `pg_settings`)."
> — every clause backed by a graph triple with a source span, or a live
> read-only observation.

## Why

PostgreSQL answers found online are often right for one version and wrong for
yours. Existing LLM DBA assistants (D-Bot, Andromeda, AGRL) retrieve text or
property-graph chunks; none model *when* a fact holds, and none expose an
inspectable query behind each answer. PG-Doctor builds an RDF knowledge graph,
on a formal ontology, from the PostgreSQL source tree at every release tag, so
each fact has a validity interval over versions and a provenance span. An agent
translates questions to SPARQL, combines graph facts with read-only diagnostics
of a live server, and returns a cited answer or a typed abstention.

## Status

Early construction. What exists is what is listed in `CHANGELOG.md`; nothing
else is implied.

## Layout

| Path | Role |
|---|---|
| `src/pgdoctor/core` | Domain types: versions, version ranges, provenance |
| `src/pgdoctor/sources` | Parsers for PostgreSQL source artifacts at a git ref |
| `docs/ARCHITECTURE.md` | Target module boundaries and data flow |
| `docs/adr/` | Architecture decision records |
| `docs/research/` | Related work, research questions, heuristics register |

## Development

```sh
uv sync --extra dev
uv run ruff check && uv run mypy && uv run pytest
```

See `AGENTS.md` for the working agreement.
