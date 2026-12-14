"""Read-only SPARQL access to a built graph, backed by Oxigraph.

The store holds the ontology and the data, so queries can inspect the schema
(classes, aspects, concept definitions) as well as facts. It exposes queries
only: nothing outside the build writes to it.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from pyoxigraph import QueryBoolean, QuerySolutions, RdfFormat, Store

from pgdoctor.kg.vocab import ontology_path

__all__ = ["GraphStore", "QueryKindError"]


class QueryKindError(ValueError):
    """The query is not of the kind the method expects (SELECT or ASK)."""


class GraphStore:
    def __init__(self) -> None:
        self._store = Store()
        self._store.bulk_load(input=ontology_path().read_bytes(), format=RdfFormat.TURTLE)

    @classmethod
    def from_ntriples(cls, sources: Iterable[bytes | Path]) -> GraphStore:
        store = cls()
        for source in sources:
            data = source.read_bytes() if isinstance(source, Path) else source
            store._store.bulk_load(input=data, format=RdfFormat.N_TRIPLES)
        return store

    def __len__(self) -> int:
        return len(self._store)

    def select(self, query: str) -> list[dict[str, str | None]]:
        """Run a SELECT query; each row maps variable names to term values (None if unbound)."""
        result = self._store.query(query)
        if not isinstance(result, QuerySolutions):
            raise QueryKindError("expected a SELECT query")
        names = [v.value for v in result.variables]
        rows = []
        for solution in result:
            row: dict[str, str | None] = {}
            for name in names:
                term = solution[name]
                row[name] = None if term is None else str(term.value)
            rows.append(row)
        return rows

    def ask(self, query: str) -> bool:
        result = self._store.query(query)
        if not isinstance(result, QueryBoolean):
            raise QueryKindError("expected an ASK query")
        return bool(result)
