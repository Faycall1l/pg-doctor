"""Okapi BM25 (Robertson & Zaragoza, 2009) over identifier-aware tokens.

Identifiers are indexed whole and by their underscore-separated parts, so
`wal_keep_size` matches both the name and the words `wal`, `keep`, `size`.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from collections.abc import Sequence

__all__ = ["K1", "B", "Bm25", "tokenize"]

# Standard values from the literature; heuristic H7.
K1 = 1.5
B = 0.75

_TOKEN = re.compile(r"[a-z0-9_]+")


def tokenize(text: str) -> list[str]:
    tokens: list[str] = []
    for t in _TOKEN.findall(text.lower()):
        tokens.append(t)
        if "_" in t:
            tokens.extend(p for p in t.split("_") if p)
    return tokens


class Bm25:
    def __init__(self, documents: Sequence[str]) -> None:
        self._docs = [Counter(tokenize(d)) for d in documents]
        self._lengths = [sum(c.values()) for c in self._docs]
        self._avg = sum(self._lengths) / len(self._lengths) if self._lengths else 0.0
        df: Counter[str] = Counter()
        for c in self._docs:
            df.update(c.keys())
        n = len(self._docs)
        self._idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def top(self, query: str, k: int, among: Sequence[int] | None = None) -> list[int]:
        """Indices of the k best documents, optionally restricted to `among`."""
        terms = [t for t in set(tokenize(query)) if t in self._idf]
        candidates = range(len(self._docs)) if among is None else among
        scored = []
        for i in candidates:
            doc, length = self._docs[i], self._lengths[i]
            s = 0.0
            for t in terms:
                f = doc.get(t, 0)
                if f:
                    s += self._idf[t] * f * (K1 + 1) / (f + K1 * (1 - B + B * length / self._avg))
            if s > 0:
                scored.append((s, i))
        scored.sort(key=lambda x: (-x[0], x[1]))
        return [i for _, i in scored[:k]]
