"""Systems compared on the benchmark: PG-Doctor and its baselines.

- `AgentSystem`: the agent (graph, SPARQL, cited rows), or its one-shot
  variant (no binding, no pre-checks, no repair; see `Agent(grounded=False)`).
- `ClosedBook`: the same model answering from its own knowledge.
- `TextRag`: the same model answering from BM25-retrieved chunks of the same
  source files, optionally filtered to the release nearest the asked version.

All return a `Result`; baselines use the same model, temperature and request
options as the agent, so differences come from what the model is given.
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol

from pgdoctor.agent.llm import ChatModel, LlmError, Message, parse_json_reply
from pgdoctor.agent.loop import Abstention, Agent
from pgdoctor.core.versions import PgVersion
from pgdoctor.eval.bm25 import Bm25

__all__ = [
    "RAG_TOP_K",
    "AgentSystem",
    "Chunk",
    "ClosedBook",
    "Result",
    "System",
    "TextRag",
    "load_chunks",
]

# Chunks given to the RAG baselines; heuristic H8.
RAG_TOP_K = 8

# Macro and enum symbols a GUC entry can name as its default. The two-hop
# baseline follows these to their definition chunks.
_SYMBOL = re.compile(r"\b[A-Z][A-Z0-9_]{3,}\b")
_DEFINED = re.compile(r":\s*(?:symbol|enum)\s+([A-Za-z_]\w*)")

# Extra definition chunks the two-hop baseline may add to the first retrieval.
TWO_HOP_EXTRA = 4


@dataclass(frozen=True, slots=True)
class Result:
    answered: bool
    text: str
    reason: str | None = None
    sources: tuple[str, ...] = ()
    rows: tuple[dict[str, Any], ...] = ()
    sparql: str = ""
    steps: tuple[dict[str, Any], ...] = field(default_factory=tuple)


class System(Protocol):
    name: str

    def ask(self, question: str, version: PgVersion) -> Result: ...


class AgentSystem:
    name = "pg-doctor"

    def __init__(self, agent: Agent, name: str = "pg-doctor") -> None:
        self._agent = agent
        self.name = name

    def ask(self, question: str, version: PgVersion) -> Result:
        r = self._agent.ask(question, version)
        steps = tuple(
            {"outcome": s.outcome, "detail": s.detail, "sparql": s.sparql} for s in r.steps
        )
        if isinstance(r, Abstention):
            return Result(False, r.detail, r.reason.value, steps=steps)
        return Result(
            True, r.text, None, r.sources, tuple(dict(x) for x in r.rows), r.sparql, steps
        )


_CLOSED_SYSTEM = """You answer PostgreSQL support questions about a specific server version from \
your own knowledge. Reply with one JSON object: {"answer": "<answer>"}, or \
{"abstain": "not_sure", "detail": "<why>"} if you do not know the answer for that version."""

_RAG_SYSTEM = """You answer PostgreSQL support questions about a specific server version using \
only the numbered excerpts of the PostgreSQL source tree below. Each excerpt names the release \
it comes from; a configuration parameter is defined in that release if it has an entry there. \
Do not use outside knowledge.
Reply with one JSON object, either {"answer": "<answer>", "citations": [<excerpt numbers>]} or \
{"abstain": "not_in_excerpts", "detail": "<what is missing>"}."""


def _reply(model: ChatModel, system: str, user: str) -> dict[str, Any] | None:
    try:
        return parse_json_reply(model.complete([Message("system", system), Message("user", user)]))
    except LlmError:
        return None


class ClosedBook:
    name = "closed-book"

    def __init__(self, model: ChatModel) -> None:
        self._model = model

    def ask(self, question: str, version: PgVersion) -> Result:
        reply = _reply(self._model, _CLOSED_SYSTEM, f"PostgreSQL {version}. {question}")
        if reply is None:
            return Result(False, "", "unparsable")
        if "abstain" in reply or not isinstance(reply.get("answer"), str):
            return Result(False, str(reply.get("detail", "")), "not_sure")
        return Result(True, reply["answer"])


@dataclass(frozen=True, slots=True)
class Chunk:
    version: PgVersion
    tag: str
    permalink: str
    text: str


def load_chunks(path: Path) -> list[Chunk]:
    chunks = []
    for line in path.read_text().splitlines():
        d = json.loads(line)
        chunks.append(Chunk(PgVersion.parse(d["version"]), d["tag"], d["permalink"], d["text"]))
    return chunks


class TextRag:
    """BM25 retrieval over source chunks; `versioned` keeps only the nearest release.

    The nearest release is the latest ingested release at or below the asked
    version; with first-and-latest sampling per major this is a release of
    the same major whenever one exists. Release note chunks are dated by the
    release they describe and kept when it is at or below the asked version.
    """

    def __init__(
        self, model: ChatModel, chunks: Sequence[Chunk], versioned: bool, two_hop: bool = False
    ) -> None:
        self._model = model
        self._chunks = list(chunks)
        self._index = Bm25([c.text for c in self._chunks])
        self._versioned = versioned
        self._two_hop = two_hop
        self.name = "rag-2hop" if two_hop else ("rag-versioned" if versioned else "rag")
        # Symbols with a definition chunk in this corpus precede their values;
        # following only these keeps the second pass from diluting itself with
        # every constant that happens to appear in a retrieved entry.
        self._defined = {m for c in self._chunks for m in _DEFINED.findall(c.text)}
        self._releases = sorted({c.version for c in self._chunks if not _is_note(c)})

    def ask(self, question: str, version: PgVersion) -> Result:
        among: list[int] | None = None
        if self._versioned:
            older = [r for r in self._releases if r <= version]
            if not older:
                return Result(False, f"no release at or below {version}", "no_release")
            among = [
                i
                for i, c in enumerate(self._chunks)
                if c.version == older[-1] or (_is_note(c) and c.version <= version)
            ]
        hits = self._index.top(f"{question} PostgreSQL {version}", RAG_TOP_K, among)
        if hits and self._two_hop:
            hits = [*hits, *self._follow_symbols(hits, version)]
        if not hits:
            return Result(False, "nothing retrieved", "no_result")
        excerpts = "\n\n".join(f"[{n}] {self._chunks[i].text}" for n, i in enumerate(hits, 1))
        user = f"Version: {version}\nQuestion: {question}\n\nExcerpts:\n{excerpts}"
        reply = _reply(self._model, _RAG_SYSTEM, user)
        if reply is None:
            return Result(False, "", "unparsable")
        if "abstain" in reply or not isinstance(reply.get("answer"), str):
            return Result(False, str(reply.get("detail", "")), "not_in_excerpts")
        cited = [
            c for c in reply.get("citations", []) if isinstance(c, int) and 1 <= c <= len(hits)
        ]
        sources = tuple(dict.fromkeys(self._chunks[hits[c - 1]].permalink for c in cited))
        return Result(True, reply["answer"], None, sources)

    def _follow_symbols(self, hits: list[int], version: PgVersion) -> list[int]:
        """Definition chunks for the symbols the first retrieval named.

        A second BM25 pass over the symbols in the retrieved excerpts that
        have a definition chunk (``DEFAULT_FOO``, ``WAL_LEVEL_REPLICA``),
        keeping chunks not already retrieved, at most `TWO_HOP_EXTRA`.
        Context constants (``PGC_*``) have no definition chunk and are
        skipped by the same filter.
        """
        symbols = {
            t
            for i in hits
            for t in _SYMBOL.findall(self._chunks[i].text)
            if t in self._defined
        }
        if not symbols:
            return []
        seen = set(hits)
        query = f"{' '.join(sorted(symbols))} PostgreSQL {version}"
        return [
            i for i in self._index.top(query, RAG_TOP_K, None) if i not in seen
        ][:TWO_HOP_EXTRA]


def _is_note(chunk: Chunk) -> bool:
    return "/doc/src/sgml/release-" in chunk.permalink
