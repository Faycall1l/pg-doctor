"""Admission check for model-written SPARQL.

Decided on the parsed query, not by keyword matching: only SELECT and ASK
parse (updates are a different grammar), and the algebra is inspected for
federation (`SERVICE`) and dataset clauses (`FROM`), which could reach outside
the local graph. SELECT results are bounded by a LIMIT.
"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

from rdflib.plugins.sparql import prepareQuery
from rdflib.plugins.sparql.parserutils import CompValue

__all__ = ["ROW_LIMIT", "GuardedQuery", "QueryRejected", "guard"]

# Upper bound on rows shown to the model; see docs/research/HEURISTICS.md (H2).
ROW_LIMIT = 50

PREFIXES = """PREFIX pgd: <https://faycall1l.github.io/pg-doctor/ns#>
PREFIX prov: <http://www.w3.org/ns/prov#>
PREFIX dcterms: <http://purl.org/dc/terms/>
PREFIX skos: <http://www.w3.org/2004/02/skos/core#>
PREFIX rdfs: <http://www.w3.org/2000/01/rdf-schema#>
PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
"""


class QueryRejected(ValueError):
    """The query is malformed or not allowed; the message is shown to the model."""


@dataclass(frozen=True, slots=True)
class GuardedQuery:
    text: str
    is_ask: bool


def guard(query: str) -> GuardedQuery:
    """Parse `query` (standard prefixes added when missing) and admit it or raise."""
    text = query.strip()
    if "PREFIX pgd:" not in text:
        text = PREFIXES + text
    try:
        parsed = prepareQuery(text)
    except Exception as e:  # rdflib raises pyparsing and assorted errors
        raise QueryRejected(f"not a valid SPARQL SELECT/ASK query: {e}") from None
    algebra = parsed.algebra
    names = set(_names(algebra))
    if "ServiceGraphPattern" in names:
        raise QueryRejected("SERVICE (federated queries) is not allowed")
    if algebra.get("datasetClause"):
        raise QueryRejected("FROM / FROM NAMED is not allowed; query the default graph")
    if algebra.name == "AskQuery":
        return GuardedQuery(text, is_ask=True)
    if algebra.name != "SelectQuery":
        raise QueryRejected("only SELECT and ASK queries are allowed")
    if "Slice" not in names:
        text = f"{text}\nLIMIT {ROW_LIMIT}"
    return GuardedQuery(text, is_ask=False)


def _names(node: Any) -> Iterator[str]:
    if isinstance(node, CompValue):
        yield node.name
        for value in node.values():
            yield from _names(value)
    elif isinstance(node, list | tuple):
        for value in node:
            yield from _names(value)
