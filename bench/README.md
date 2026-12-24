# PG-Doctor benchmark, v1

`items.v1.jsonl`: 187 questions about PostgreSQL configuration parameters and
SQLSTATE codes at specific versions, each with a gold answer and the source
lines that support it, or with an expected abstention.

## Construction

Generated from the graph built from the pinned releases (`data/releases.json`,
9.6.0 to 19.0) by `python -m pgdoctor.eval generate --seed 1`. Each item is a
templated question minted from one statement of the graph, following the
idea of Q²Forge (2025) of minting question/query pairs from a KG. Gold values
and gold sources (permalinks of the statement's evidence) come from the same
statement, so they are reproducible from the source tree.

Asked versions are releases that were read, so gold never depends on the
assumption that values hold between observed releases, except where the
expected outcome is an abstention.

| Kind | n | Expects | Gold |
|---|---|---|---|
| `exists` | 60 | answer | presence at two adjacent observed releases with opposite answers (version traps, `pair`) |
| `context` | 25 | answer | parameter context (`PGC_*`), which decides restart vs reload |
| `default` | 25 | answer | compiled-in default (C expression as written) |
| `default_change` | 12 | answer | new default and the first release observed with it; only parameters whose default changed once between numeric values (excludes literal-to-macro refactors) |
| `code_by_condition` | 15 | answer | SQLSTATE code for a PL/pgSQL condition name |
| `condition_by_code` | 15 | answer | condition name for a code |
| `unknown_subject` | 15 | abstain | names built from real ones that match no parameter or condition |
| `version_not_covered` | 10 | abstain | versions outside 9.6.0-19.0 |
| `changed_in_gap` | 10 | abstain | presence changed at an unread minor release around the asked version |

## Splits

By subject (hash of the identifier, 30% dev): no subject is in both splits,
so tuning on dev cannot leak test subjects. Dev: 48 items; test: 139.

## Scoring (`pgdoctor.eval.score`)

An answer is correct when its cited rows include at least one gold source and
every gold value (case-folded exact match; IRIs match on their last segment).
A gold value may also be the identifier of a subject the executed query was
restricted to by IRI, since the query then guarantees what the rows are
about. (This rule was added during dev tuning, before any test run.)
Right value from the wrong statement does not count. For abstention items any
abstention is correct; a failed run is not. Reported, with 95% percentile
bootstrap intervals: accuracy and coverage on answerable items, accuracy of
the answers given, abstention recall on unanswerable items, and abstention
precision over all abstentions (separated as recommended by Wen et al.,
TACL 2025).

## Results

Test split, all systems with qwen3.5-9b (thinking off, temperature 0).
Value accuracy is the cross-system metric (stated value extracted from each
answer, compared with gold); grounded accuracy needs graph evidence and is
defined for PG-Doctor only.

| System | Value accuracy | Strict accuracy | Abstention recall |
|---|---|---|---|
| PG-Doctor `0fb79af` | 0.857 [0.795, 0.920] | 0.848 [0.786, 0.911] | 1.000 |
| PG-Doctor `15156b3` | 0.830 [0.759, 0.902] | 0.812 [0.741, 0.884] | 0.926 |
| Text RAG (BM25, same sources) | 0.643 [0.554, 0.732] | n/a | 0.630 |
| Version-filtered RAG | 0.580 [0.491, 0.670] | n/a | 0.963 |
| Closed-book | 0.321 [0.241, 0.411] | n/a | 0.000 |

With `ministral-3-8b` as the backbone (values still extracted with
qwen3.5-9b): PG-Doctor 0.884 value / 0.884 strict, version-filtered RAG 0.634,
text RAG 0.598, closed-book 0.170; PG-Doctor/ministral vs PG-Doctor/qwen
p_holm = 0.7. With `gemma-4-12b`: PG-Doctor 0.929 value / 0.902 strict,
version-filtered RAG 0.580, text RAG 0.536, closed-book 0.125.

Strict accuracy (grounded on gold evidence and value-correct) is defined for
PG-Doctor only. PG-Doctor `0fb79af` vs each baseline: exact McNemar,
Holm-corrected p ≤ 0.00036.

## Limitations

- Questions are templates (2-3 phrasings per kind). They test grounding,
  version handling and abstention, not robustness to free-form questions;
  see v2 below.
- Grounded scoring checks the cited evidence and values, not the wording of
  the answer: an answer citing `false` but saying "yes" scores as correct.
  This happened in the second v1 test run; strict accuracy, which also
  requires the stated value to be right, is the headline metric since.
- The gold is what the source tree says. Where the graph has a known
  limitation (macro defaults compared as text), items avoid it
  rather than encode it.
- Small per-kind counts: per-kind intervals are wide.

Only `15156b3` is a held-out v1 result. Its errors were read and the agent changed
in response, so `0fb79af` and the ministral and gemma runs are not held out.

# Benchmark v2: free-form questions (held out)

`items.v2.jsonl`: 168 questions, all `test`. Built by
`python -m pgdoctor.eval freeform --exclude bench/items.v1.jsonl --out bench/items.v2.jsonl`
(seed 2, graph as above, rewriter `qwen3.5-9b-long`, thinking off).

- **Subjects disjoint from v1.** Items are minted as in v1 but on parameters
  and SQLSTATEs that no v1 item uses, so nothing tuned on v1 dev, or learned
  from v1 test error analysis, is about these subjects.
- **Rewritten questions.** Each minted question is rewritten by the model in
  one of four registers (terse chat, goal then question, quoting a
  `postgresql.conf` line, indirect), as LC-QuAD 2.0 paraphrases its
  verbalised questions (Dubey et al., ISWC 2019). The template is kept in
  `origin`.
- **Mechanical checks** (`eval.freeform.problem`): identifiers and version of
  the template appear verbatim; no gold value absent from the template
  appears (the rewrite must not give the answer); word-set Jaccard with the
  template below 0.8; at most 400 characters. A failed rewrite is retried
  twice with the reason, then dropped. None were dropped.
- **Distance from the templates.** Median word-set Jaccard 0.38, maximum
  0.69; 141 of 168 below 0.5. A first pass without the overlap check kept 20
  templates verbatim and 57 at or above 0.8, and was discarded.

| Kind | n |
|---|---|
| `exists` | 60 |
| `context` | 25 |
| `default` | 25 |
| `code_by_condition` | 15 |
| `condition_by_code` | 15 |
| `unknown_subject` (abstain) | 15 |
| `version_not_covered` (abstain) | 10 |
| `changed_in_gap` (abstain) | 3 |

Limitations of v2:

- No `default_change` items: v1 used every parameter whose default changed
  once between numeric values. Only 3 `changed_in_gap` items remain.
- The rewriter is the same model family as the agent under test; a rewrite
  may suit that model's own phrasing. Not human-written questions.
- Some rewrites add an unrelated `postgresql.conf` line (for example to a
  SQLSTATE question). This is kept as realistic noise; it never contains a
  gold value (checked).
- Rewrites were read in samples, not all verified by hand.

Results (run once, `qwen3.5-9b-long`, agent at `b802896`): PG-Doctor value and
strict accuracy 0.921 [0.871, 0.964], abstention recall 1.000, no wrong
answers among the 129 answered; text RAG 0.550, version-filtered RAG 0.550,
closed-book 0.336 (Holm-corrected p ≤ 2.7e-10 against each).


Two systems were run on v2 test afterwards: two-hop RAG (follows C symbols to
their definitions) 0.464 [0.379, 0.543], and one-shot SPARQL (same schema and
examples; no name binding, pre-checks or repairs) 0.336 [0.257, 0.414].

# Benchmarks v3 and v4: resolved defaults, names and notes

`items.v3.jsonl` (56 answerable test items) covers resolved defaults, reasons for
a change, minor-release additions and old names. `items.v4.jsonl` (24) has 21
resolved defaults on parameters v3 did not use, and v3's 3 old names again.
Model: `qwen3.5-9b-long`. PG-Doctor was run once on each.

| System (value accuracy) | v3 | v4 |
|---|---|---|
| PG-Doctor | 0.875 [0.786, 0.946] | 0.917 [0.792, 1.000] |
| Version-filtered RAG | 0.625 | 0.167 |
| Text RAG | 0.464 | 0.083 |
| Closed-book | 0.196 | 0.250 |

The v3 column was rescored after a fix to the value extractor. As first scored,
PG-Doctor had 0.839 and version-filtered RAG 0.625 (p = 0.012). On 14 of 40 v3
and 12 of 26 v4 resolved-default items, the gold source is a header file that
the retrieval corpus did not contain, so these gaps overstate the advantage over
retrieval in general.

# Ablations (v1 dev, 40 answerable items)

| Configuration | Value accuracy |
|---|---|
| Full agent | 0.900 |
| No repairs | 0.875 |
| No aspect descriptions in the answer step | 0.975 |
| No name binding or pre-checks | 0.550 |
| One-shot (no binding, no repairs) | 0.575 |

Differences under about 0.1 are within noise at this size.

# Raw outputs

`bench/results/` holds the output of every run, one JSON line per question: the
answer or abstention reason, the SPARQL steps, the returned rows, the cited
sources, the latency, the model and the commit. The `.values.jsonl` file next to
a run holds the value extracted from each answer, which value accuracy is
computed from. Scoring reads these files and calls no model:

```sh
uv run python -m pgdoctor.eval report bench/results/v2-pg-doctor-qwen3.5-9b-long-b802896.jsonl \
    --items bench/items.v2.jsonl --split test
```

`compare` takes a reference run and the baselines, and prints the paired tests.

| Results above | Files in `bench/results/` |
|---|---|
| v1, PG-Doctor `15156b3` (held out) and `0fb79af` | `qwen3.5-9b-nothink-test-*` |
| v1, baselines with qwen3.5-9b | `rag-qwen*`, `rag-versioned-qwen*`, `closed-book-qwen*` |
| v1, other models | `*-ministral-*`, `*-gemma-*` |
| v2 | `v2-*` |
| v3 and v4 | `v3-test-*`, `v4-test-*` |
| Ablations | `pg-doctor-qwen3.5-9b-long-dev-31e4ad1` (full agent), `abl-*`, `oneshot-*-dev` |

The remaining `dev` files are tuning runs. The first two v1 runs and the v3 `dev`
runs have no extracted values. `v4-test-rag-2hop` and `v4-test-rag-2hop2` are two
versions of two-hop RAG, tried after the v4 results were known (0.083 and 0.292). A commit ending in `+dirty` means the code had
uncommitted changes when the run started. Commit hashes were updated to match
this repository's history; nothing else in the files was changed.

## Graph version the item sets belong to

v1 and v2 were generated from, and run against, the graph built from the
21-release manifest (`data/releases.json` as of commit `1b0efc9`). The
manifest later gained 36 minor releases chosen by the release notes.
Facts at the releases read before are unchanged, but the generator samples
from whatever releases are pinned, and some intervals that were uncertain are
now known. To regenerate the sets or rerun them, build the graph from that
manifest: `git show 1b0efc9:data/releases.json > /tmp/releases.json`, then
`python -m pgdoctor.build --manifest /tmp/releases.json`.
