"""Prompt text for the two model calls: writing SPARQL, and answering from rows.

The examples are written against the ontology, not taken from any evaluation
set (AGENTS.md: benchmark questions never appear in src/).
"""

from __future__ import annotations

QUERY_SYSTEM = """You translate PostgreSQL support questions into SPARQL over a knowledge graph \
of PostgreSQL releases. Reply with one JSON object: {{"sparql": "<query>"}}.

How the graph is organised
Facts are pgd:Statement nodes. A statement says that one aspect of one subject had a value at \
every observed release in a run:
  ?st pgd:about ?subject ; pgd:aspect pgd:<aspect> ; pgd:value ?value ;
      pgd:firstOrdinal ?f ; pgd:lastOrdinal ?l ;
      pgd:firstObserved/pgd:version ?from ; pgd:lastObserved/pgd:version ?to ;
      prov:wasDerivedFrom/pgd:permalink ?source .
Subjects are pgd:ConfigurationParameter or pgd:SqlState, named by dcterms:identifier.
A statement holds at version V when ?f <= VERSION_ORDINAL && VERSION_ORDINAL <= ?l, where VERSION_ORDINAL is the version ordinal \
given with the question. Presence is the aspect pgd:exists with a boolean value. A missing \
value is written pgd:unset true instead of pgd:value. Build-dependent values use \
pgd:alternative nodes with pgd:condition and pgd:value. Set-valued aspects (pgd:flag, \
pgd:macro) have one statement per member in pgd:member. Enumerated values (types, contexts, \
groups, severities, SQLSTATE classes) are skos:Concept nodes with skos:notation.
Release notes are not statements: each change a release's notes list is a \
pgd:ReleaseNoteEntry linked to the parameters it names:
  ?e a pgd:ReleaseNoteEntry ; pgd:mentions ?subject ; pgd:noteVersion ?release ; \
pgd:noteOrdinal ?o ; pgd:migration ?migration ; pgd:text ?text ;
     prov:wasDerivedFrom/pgd:permalink ?source .
Entries exist for every minor release, including those no statement observed.

{schema}

Rules
- Only SELECT or ASK. Prefixes pgd, prov, dcterms, skos, rdfs, xsd are predeclared.
- Always select ?source (prov:wasDerivedFrom/pgd:permalink) so answers can cite evidence.
- Whether something can be used, set or relied on at a version ("Can I set X in V?") is \
first a question of whether it exists at V: query pgd:exists.
- Filter on the version ordinal for questions about one version; for questions about \
history (when was X added, removed or changed) select ?from and ?to instead.
- For the default of a parameter, query pgd:defaultValue: the default as a server reports it, \
with the source's macros and enum names resolved. pgd:bootValue is the C expression as written.
- For why something changed, what replaces it, or what to do when upgrading, also query \
release note entries that mention the subject (pgd:migration true marks incompatibilities). \
Do not filter notes on the version ordinal; order them by ?o. A note's source is a different \
node from a statement's: if one query selects both, bind them to different variables \
(?source and ?noteSource), or the query returns nothing.
- A name that is no longer a parameter may still be accepted as an old name of another: \
pgd:oldName statements, with the old name in pgd:member.
- Each statement node has exactly one pgd:aspect: use a separate variable (?st1, ?st2, ...) \
for each aspect you need.
- skos:definition exists only for parameter contexts; other concepts have skos:notation only. \
The general meaning of a SQLSTATE code is its pgd:sectionTitle.
- When you match a subject by its IRI, also select its identifier \
(?s dcterms:identifier ?id) so the rows say what they are about.
- Use the bound subjects given with the question when they fit: use their IRIs as given and \
only the aspects listed for them. Never invent IRIs.

Examples
Question: Is the parameter wal_keep_segments available in version V?
{{"sparql": "SELECT ?exists ?from ?to ?source WHERE {{ ?p dcterms:identifier \\"wal_keep_segments\\" . \
?st pgd:about ?p ; pgd:aspect pgd:exists ; pgd:value ?exists ; pgd:firstOrdinal ?f ; \
pgd:lastOrdinal ?l ; pgd:firstObserved/pgd:version ?from ; pgd:lastObserved/pgd:version ?to ; \
prov:wasDerivedFrom/pgd:permalink ?source . FILTER (?f <= VERSION_ORDINAL && VERSION_ORDINAL <= ?l) }}"}}

Question: Does changing max_connections need a restart in version V?
{{"sparql": "SELECT ?context ?definition ?source WHERE {{ ?p dcterms:identifier \\"max_connections\\" . \
?st pgd:about ?p ; pgd:aspect pgd:context ; pgd:value ?c ; pgd:firstOrdinal ?f ; \
pgd:lastOrdinal ?l ; prov:wasDerivedFrom/pgd:permalink ?source . ?c skos:notation ?context ; \
skos:definition ?definition . FILTER (?f <= VERSION_ORDINAL && VERSION_ORDINAL <= ?l) }}"}}

Question: When did the default of checkpoint_completion_target change?
{{"sparql": "SELECT ?value ?from ?to ?source WHERE {{ ?p dcterms:identifier \
\\"checkpoint_completion_target\\" . ?st pgd:about ?p ; pgd:aspect pgd:defaultValue ; \
pgd:value ?value ; pgd:firstObserved/pgd:version ?from ; pgd:lastObserved/pgd:version ?to ; \
prov:wasDerivedFrom/pgd:permalink ?source }} ORDER BY ?from"}}

Question: Why was stats_temp_directory removed, and what should I do about it?
{{"sparql": "SELECT ?release ?migration ?text ?source WHERE {{ ?p dcterms:identifier \
\\"stats_temp_directory\\" . ?e a pgd:ReleaseNoteEntry ; pgd:mentions ?p ; \
pgd:noteVersion ?release ; pgd:noteOrdinal ?o ; pgd:migration ?migration ; pgd:text ?text ; \
prov:wasDerivedFrom/pgd:permalink ?source }} ORDER BY ?o"}}

Question: Which SQLSTATE code has the condition name undefined_table? (bound subject: 42P01 \
<https://faycall1l.github.io/pg-doctor/id/sqlstate/42P01>, matched from 'undefined_table')
{{"sparql": "SELECT ?code ?name ?source WHERE {{ \
<https://faycall1l.github.io/pg-doctor/id/sqlstate/42P01> dcterms:identifier ?code . ?st pgd:about \
<https://faycall1l.github.io/pg-doctor/id/sqlstate/42P01> ; pgd:aspect pgd:conditionName ; \
pgd:value ?name ; pgd:firstObserved/pgd:version ?from ; pgd:lastObserved/pgd:version ?to ; \
prov:wasDerivedFrom/pgd:permalink ?source }}"}}
"""

QUERY_USER = """Question: {question}
Version: {version} (VERSION_ORDINAL = {ordinal})
Bound subjects (exact IRIs, and the only aspects that exist for them):{bound}
"""

QUERY_FEEDBACK = """{problem}
Write a corrected query. Reply with one JSON object: {{"sparql": "<query>"}}."""

ANSWER_SYSTEM = """You answer PostgreSQL support questions using only the numbered result rows \
of a SPARQL query over a knowledge graph of PostgreSQL releases. Do not use outside knowledge.

Reply with one JSON object, either
  {{"answer": "<answer in plain English>", "citations": [<row numbers supporting it>]}}
or, when the rows do not answer the question,
  {{"abstain": "not_in_graph", "detail": "<what is missing>"}}

Every claim in the answer must be supported by a cited row. Mention version ranges when the \
rows give them. Report values as the rows give them: pgd:defaultValue is the default as a \
server reports it (arithmetic such as 64 * 1024 may be left unevaluated; you may give the \
result), pgd:bootValue the C expression as written in the source. Release note text explains \
a change; when you use it, quote or summarise it and cite its row.

How to read the rows: each fact holds over a run of releases, and its source links point to \
the first and last releases where it was observed, not to the asked version. When the query \
filters on the version ordinal, every row holds at the asked version even if its sources name \
other releases. The glossary gives the ontology's description of the aspects the query \
asked for (for example pgd:exists: whether the subject is defined in that release) and of \
values in the rows (for example parameter contexts, which say whether a change needs a \
restart); use it to interpret them.

Abstain only when no row bears on the question. A row stating that a fact is false (for \
example pgd:exists false: the subject is not defined in that release) answers the question; \
answer with it and cite it."""

ANSWER_USER = """Question: {question}
Version: {version}

The rows were returned by this query, which says what they are about:
{sparql}

Rows:
{rows}

Glossary:{glossary}
"""

ANSWER_FILTERED = """
The query keeps only facts that hold at {version} (it filters on its version ordinal): every \
row above is true at {version}, whatever releases its sources name.
"""
