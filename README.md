<img src="assets/logo.svg" width="88" alt="PG-Doctor logo">

# PG-Doctor

PG-Doctor answers PostgreSQL support questions for a specific server version.
Each answer comes with the SPARQL query that produced it and the source lines it
rests on. When the evidence is missing, it abstains and gives a reason.

It also checks a server before an upgrade. From one read-only query on
`pg_settings`, it lists the settings that are removed or change default or
context at the target version, with the source lines for each.

The design and the results are explained in
[this blog post](https://faycall1l.github.io/blog/pg-doctor-postgresql-at-a-version/).

![System design: PostgreSQL source files are parsed at each release, compared, and stored as an RDF graph used by the agent and the diagnostics](assets/design.svg)

## How it works

1. **Parse.** Configuration parameters, SQLSTATE codes, symbol definitions and
   release notes are read from the PostgreSQL repository at 57 pinned release
   tags (9.6.0 to 19.0). Every record keeps its file, tag and line span.
2. **Compare.** Snapshots of successive releases are compared to find the runs of
   releases over which each fact was observed. A version that falls between two
   different values is reported as uncertain.
3. **Store.** The result is an RDF graph with a small OWL ontology, validated with
   SHACL. It covers 457 parameters and 264 SQLSTATE codes.
4. **Ask.** A language model translates the question into SPARQL. The query is
   checked, run, repaired if needed, and answered from the returned rows.
5. **Diagnose.** A server's settings are compared with the graph at its version
   and at the upgrade target. This step uses no language model.

## Results

Value accuracy on answerable test questions, against the best baseline on each set:

| Set | n | PG-Doctor | Best baseline | p (Holm) |
|---|---|---|---|---|
| v1: templated questions | 112 | 0.830 | 0.643 (text RAG) | 0.0011 |
| v2: free-form wording, unseen subjects | 140 | 0.921 | 0.550 (both RAGs) | ≤ 2.7e-10 |
| v3: resolved defaults, old names, notes | 56 | 0.875 | 0.625 (versioned RAG) | 0.0043 |
| v4: resolved defaults, unseen parameters | 24 | 0.917 | 0.250 (closed book) | 0.00014 |

The questions are generated from the graph, and none were written by PostgreSQL
users. The baselines are BM25 retrieval over the source files and the same model
without retrieval. Dense, hybrid and documentation-based retrieval have not been
tested. Models, intervals, ablations and caveats are in
[`bench/README.md`](bench/README.md).

The diagnostics were compared with five stock servers (12, 14, 16, 17 and 18).
The graph agrees with all of them on which parameters exist and on their
contexts, and disagrees on one default that the Docker images patch. The upgrade
check from 12.22 to 18.7 finds the same 13 missing parameters and 8 changed
defaults as the two real servers.

## Usage

```sh
uv sync --extra dev

# Build the graph from the pinned releases
uv run python -m pgdoctor.build

# Ask a question (any OpenAI-compatible endpoint; copy .env.example to .env)
set -a && source .env && set +a
uv run python -m pgdoctor.agent "Does max_connections need a restart?" --version 15.4

# Check an upgrade from a psql export
psql -XAt -c "COPY ($(uv run python -m pgdoctor.diagnostics sql)) TO STDOUT WITH CSV HEADER" > settings.csv
uv run python -m pgdoctor.diagnostics upgrade --csv settings.csv --target 18.0
```

To read a live server directly, install with `uv sync --extra live` and pass
`--dsn postgresql://...`. The session is read-only.

Run the checks with `uv run ruff check && uv run mypy && uv run pytest`.

## Limits

The graph covers configuration parameters and SQLSTATE codes. It does not include
the reference documentation, catalogs or functions. Values set by `configure`,
such as the default port, cannot be read from the source tree. Questions that use
a parameter's old name usually end in an abstention.

## License

MIT. The files in `tests/fixtures/postgres` come from PostgreSQL and are under the
[PostgreSQL License](tests/fixtures/postgres/COPYRIGHT).
