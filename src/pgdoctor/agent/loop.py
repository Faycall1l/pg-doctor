"""The question-answering procedure.

1. Deterministic checks: version coverage (abstain without calling the model),
   subject binding, gaps where a value changed at an unobserved release.
2. Query: the model writes SPARQL; the guard admits it; it runs; errors and
   empty results go back to the model for repair, up to a fixed budget
   (SPINACH, Findings of EMNLP 2024; Interactive-KBQA, ACL 2024).
3. Answer: the model answers from the numbered rows only, citing them, or
   abstains. Citations are checked against the rows; gaps are attached to the
   answer by the system, not left to the model.

Abstention reasons are a closed set (METHODS §4).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from enum import Enum

from pgdoctor.agent import prompts
from pgdoctor.agent.grounding import (
    BoundSubject,
    Coverage,
    Gap,
    Lexicon,
    aspect_notes,
    aspects_of,
    coverage,
    definitions,
    gaps,
    note_count,
    schema_summary,
)
from pgdoctor.agent.guard import ROW_LIMIT, QueryRejected, guard
from pgdoctor.agent.llm import ChatModel, LlmError, Message, parse_json_reply
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.store import GraphStore

__all__ = ["Abstention", "Agent", "Answer", "Reason", "Step"]

# Repair budget after the first query; see docs/research/HEURISTICS.md (H4).
MAX_REPAIRS = 3

_PERMALINK_PREFIX = "https://github.com/postgres/postgres/"


class Reason(Enum):
    VERSION_NOT_COVERED = "version_not_covered"
    UNKNOWN_SUBJECT = "unknown_subject"
    NO_RESULT = "no_result"
    CHANGED_NEAR_VERSION = "changed_near_version"
    QUERY_FAILED = "query_failed"
    NOT_IN_GRAPH = "not_in_graph"
    UNGROUNDED_ANSWER = "ungrounded_answer"


@dataclass(frozen=True, slots=True)
class Step:
    """One query attempt, kept for inspection and evaluation."""

    sparql: str | None
    outcome: str  # "rows", "empty", "rejected", "error", "unparsable"
    detail: str = ""


@dataclass(frozen=True, slots=True)
class Answer:
    text: str
    sources: tuple[str, ...]
    rows: tuple[dict[str, str | None], ...]
    sparql: str
    caveats: tuple[Gap, ...]
    steps: tuple[Step, ...]


@dataclass(frozen=True, slots=True)
class Abstention:
    reason: Reason
    detail: str
    steps: tuple[Step, ...] = ()
    caveats: tuple[Gap, ...] = ()


@dataclass(slots=True)
class _Attempt:
    sparql: str = ""
    rows: list[dict[str, str | None]] = field(default_factory=list)
    steps: list[Step] = field(default_factory=list)


class Agent:
    def __init__(
        self,
        store: GraphStore,
        model: ChatModel,
        max_repairs: int = MAX_REPAIRS,
        grounded: bool = True,
        glossary: bool = True,
    ) -> None:
        self._store = store
        self._model = model
        self._max_repairs = max_repairs
        # grounded=False is the one-shot baseline: no lexicon binding and none of
        # the deterministic pre-checks below. Paired with max_repairs=0 it spends
        # exactly one draft, executed once through the same guard and answer step.
        self._grounded = grounded
        # glossary=False drops the aspect descriptions and value definitions from
        # the answer prompt (ablation); the rows and citation rule stay.
        self._glossary = glossary
        self._coverage: Coverage = coverage(store)
        self._lexicon = Lexicon(store)
        self._system = prompts.QUERY_SYSTEM.format(schema=schema_summary(store))

    def ask(self, question: str, version: PgVersion) -> Answer | Abstention:
        bound: list[BoundSubject] = []
        near: tuple[Gap, ...] = ()
        if self._grounded:
            if not self._coverage.covers(version):
                return Abstention(
                    Reason.VERSION_NOT_COVERED,
                    f"{version} is outside the ingested releases "
                    f"{self._coverage.first}..{self._coverage.last}",
                )
            unknown = self._lexicon.unknown_names(question)
            if unknown:
                return Abstention(
                    Reason.UNKNOWN_SUBJECT,
                    f"no parameter or condition named {', '.join(unknown)} in the graph",
                )
            bound = self._lexicon.bind(question)
            near = tuple(gaps(self._store, bound, version))
            presence = tuple(g for g in near if g.aspect == "exists")
            if presence:
                # Whether the subject exists at this version is unknown; nothing about it
                # can be stated safely (ADR-0004).
                return Abstention(Reason.CHANGED_NEAR_VERSION, _describe(presence), (), near)
        attempt = self._query(question, version, bound)
        steps = tuple(attempt.steps)
        if not attempt.rows:
            if near:
                return Abstention(Reason.CHANGED_NEAR_VERSION, _describe(near), steps, near)
            failed = steps[-1].outcome in ("rejected", "error", "unparsable")
            reason = Reason.QUERY_FAILED if failed else Reason.NO_RESULT
            return Abstention(reason, steps[-1].detail, steps)
        return self._answer(question, version, attempt, near)

    def _query(self, question: str, version: PgVersion, bound: list[BoundSubject]) -> _Attempt:
        listed = (
            "".join(
                f"\n- {b.identifier} ({b.kind}, matched from '{b.via}') <{b.iri}>; aspects: "
                + ", ".join(aspects_of(self._store, b))
                + _notes_mentioning(note_count(self._store, b))
                for b in bound
            )
            or " none"
        )
        messages = [
            Message("system", self._system),
            Message(
                "user",
                prompts.QUERY_USER.format(
                    question=question, version=version, ordinal=version.ordinal, bound=listed
                ),
            ),
        ]
        attempt = _Attempt()
        for _ in range(1 + self._max_repairs):
            reply = self._model.complete(messages)
            messages.append(Message("assistant", reply))
            try:
                sparql = str(parse_json_reply(reply)["sparql"])
            except (LlmError, KeyError) as e:
                attempt.steps.append(Step(None, "unparsable", str(e)))
                messages.append(
                    Message(
                        "user",
                        prompts.QUERY_FEEDBACK.format(problem=f"Your reply was not usable: {e}"),
                    )
                )
                continue
            try:
                admitted = guard(sparql)
                if admitted.is_ask:
                    rows: list[dict[str, str | None]] = [
                        {"ask": str(self._store.ask(admitted.text)).lower()}
                    ]
                else:
                    rows = self._store.select(admitted.text)[:ROW_LIMIT]
            except QueryRejected as e:
                attempt.steps.append(Step(sparql, "rejected", str(e)))
                problem = f"The query was rejected: {e}" + _syntax_hint(str(e))
                messages.append(Message("user", prompts.QUERY_FEEDBACK.format(problem=problem)))
                continue
            except (SyntaxError, OSError, ValueError) as e:
                attempt.steps.append(Step(sparql, "error", str(e)))
                messages.append(
                    Message("user", prompts.QUERY_FEEDBACK.format(problem=f"The query failed: {e}"))
                )
                continue
            if not rows:
                attempt.steps.append(Step(sparql, "empty", "no rows"))
                hints = "".join(f"\n- {w}" for w in admitted.warnings)
                _feedback(
                    messages,
                    "The query returned no rows. Check identifiers, aspects and the version "
                    "filter; the subject may not exist at that version." + hints,
                )
                continue
            unbound = sorted(k for k in rows[0] if all(r.get(k) is None for r in rows))
            if unbound and not attempt.rows:
                # Keep these rows in case no repair does better.
                attempt.steps.append(Step(sparql, "unbound", ", ".join(unbound)))
                attempt.sparql, attempt.rows = admitted.text, rows
                names = ", ".join(f"?{k}" for k in unbound)
                _feedback(
                    messages,
                    f"{names} is selected but never bound, so it is empty in every row. "
                    "Bind it in the pattern (for a subject, ?s dcterms:identifier ?id).",
                )
                continue
            if not _sourced(rows) and not attempt.rows:
                # An answer needs a permalink to cite; keep the rows as a fallback.
                attempt.steps.append(Step(sparql, "unsourced", "no source permalink in rows"))
                attempt.sparql, attempt.rows = admitted.text, rows
                _feedback(
                    messages,
                    "No row carries a source permalink, so no answer can cite evidence. "
                    "Also select ?source with st prov:wasDerivedFrom/pgd:permalink ?source "
                    "on the statement the answer rests on.",
                )
                continue
            if _reads_notes(admitted.text) and not _cites_notes(rows) and not attempt.rows:
                # Note text without its permalink: the answer would rest on a
                # source it cannot cite.
                attempt.steps.append(Step(sparql, "unsourced", "note text without its source"))
                attempt.sparql, attempt.rows = admitted.text, rows
                _feedback(
                    messages,
                    "The rows carry release note text but not the notes' permalinks, so an "
                    "answer using them cannot cite them. Also select ?noteSource with "
                    "?e prov:wasDerivedFrom/pgd:permalink ?noteSource on the note entry.",
                )
                continue
            if not _scoped(admitted.text) and not attempt.rows:
                attempt.steps.append(Step(sparql, "unscoped", "no version filter or range"))
                attempt.sparql, attempt.rows = admitted.text, rows
                _feedback(
                    messages,
                    f"The question is about version {version}, but the query neither filters on "
                    "the version ordinal (?f <= VERSION_ORDINAL && VERSION_ORDINAL <= ?l) nor "
                    "selects the releases the rows hold for (?from, ?to), so rows from other "
                    "versions can answer it.",
                )
                continue
            attempt.steps.append(Step(sparql, "rows", f"{len(rows)} rows"))
            attempt.sparql, attempt.rows = admitted.text, rows
            break
        return attempt

    def _answer(
        self, question: str, version: PgVersion, attempt: _Attempt, near: tuple[Gap, ...]
    ) -> Answer | Abstention:
        numbered = "\n".join(
            f"{i}. {json.dumps(r, ensure_ascii=False)}" for i, r in enumerate(attempt.rows, 1)
        )
        terms = (
            aspect_notes(self._store, attempt.sparql)
            + definitions(self._store, (v for r in attempt.rows for v in r.values() if v))
            if self._glossary
            else []
        )
        glossary = "".join(f"\n- {notation}: {text}" for notation, text in terms) or " none"
        user = prompts.ANSWER_USER.format(
            question=question,
            version=version,
            sparql=attempt.sparql,
            rows=numbered,
            glossary=glossary,
        )
        if str(version.ordinal) in attempt.sparql:
            # Models read the sources' release names as the releases a row holds
            # at; say plainly that the query already restricted rows to the version.
            user += prompts.ANSWER_FILTERED.format(version=version)
        messages = [Message("system", prompts.ANSWER_SYSTEM), Message("user", user)]
        steps = tuple(attempt.steps)
        try:
            reply = parse_json_reply(self._model.complete(messages))
        except LlmError as e:
            return Abstention(Reason.UNGROUNDED_ANSWER, str(e), steps, near)
        if "abstain" in reply:
            return Abstention(Reason.NOT_IN_GRAPH, str(reply.get("detail", "")), steps, near)
        text, cited = reply.get("answer"), reply.get("citations")
        n = len(attempt.rows)
        if (
            not isinstance(text, str)
            or not text.strip()
            or not isinstance(cited, list)
            or not cited
            or not all(isinstance(c, int) and 1 <= c <= n for c in cited)
        ):
            return Abstention(
                Reason.UNGROUNDED_ANSWER, f"answer without valid citations: {reply!r}", steps, near
            )
        rows = tuple(attempt.rows[c - 1] for c in sorted(set(cited)))
        sources = tuple(
            dict.fromkeys(
                v for r in rows for v in r.values() if v and v.startswith(_PERMALINK_PREFIX)
            )
        )
        if not sources:
            return Abstention(
                Reason.UNGROUNDED_ANSWER, "cited rows carry no source permalink", steps, near
            )
        return Answer(text.strip(), sources, rows, attempt.sparql, near, steps)


def _sourced(rows: list[dict[str, str | None]]) -> bool:
    """Whether any row holds a source permalink an answer could cite."""
    return any(v and v.startswith(_PERMALINK_PREFIX) for r in rows for v in r.values())


_NOTES_FILE = "/doc/src/sgml/release-"


def _reads_notes(query: str) -> bool:
    return "ReleaseNoteEntry" in query or "pgd:mentions" in query


def _cites_notes(rows: list[dict[str, str | None]]) -> bool:
    """Whether any row holds a release notes permalink."""
    return any(v and _NOTES_FILE in v for r in rows for v in r.values())


def _scoped(query: str) -> bool:
    """Whether the query constrains or reports the releases its rows hold for."""
    return any(term in query for term in ("Ordinal", "firstObserved", "lastObserved"))


def _feedback(messages: list[Message], problem: str) -> None:
    messages.append(Message("user", prompts.QUERY_FEEDBACK.format(problem=problem)))


def _describe(near: tuple[Gap, ...]) -> str:
    return "; ".join(
        f"{g.identifier} {g.aspect} changed between {g.last_seen} and {g.next_seen}" for g in near
    )


def _notes_mentioning(n: int) -> str:
    return f"; mentioned by {n} release note entries" if n else ""


_MISPLACED_MODIFIER = re.compile(r"found '(ORDER|LIMIT|GROUP|OFFSET)'")


def _syntax_hint(error: str) -> str:
    """A targeted hint for parse errors models repeat when given only the message."""
    m = _MISPLACED_MODIFIER.search(error)
    if m is None:
        return ""
    return (
        f"\n{m[1]} must come after the closing brace of the WHERE block, "
        "as in SELECT ... WHERE { ... } ORDER BY ?o LIMIT 5."
    )
