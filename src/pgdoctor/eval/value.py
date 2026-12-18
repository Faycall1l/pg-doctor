"""Value accuracy: the same check for every system, from its answer text.

Grounded accuracy needs graph evidence, which only PG-Doctor produces. To
compare against baselines, the value each answer states is extracted by the
same model (thinking off, temperature 0) and compared deterministically with
the gold value. Context questions are compared on what a change requires
(restart, reload, ...), mapped from the PGC_* context.
"""

from __future__ import annotations

import json
import random
import re
from collections.abc import Sequence
from pathlib import Path

from pgdoctor.agent.llm import ChatModel, LlmError, Message, parse_json_reply
from pgdoctor.eval.items import Expect, Item, Kind
from pgdoctor.eval.score import Interval, Record, bootstrap, is_correct, value_matches

__all__ = [
    "CONTEXT_EFFECT",
    "expected_values",
    "extract",
    "load_values",
    "strict_accuracy",
    "value_correct",
    "value_report",
]

CONTEXT_EFFECT = {
    "PGC_POSTMASTER": "restart",
    "PGC_SIGHUP": "reload",
    "PGC_BACKEND": "session_start",
    "PGC_SU_BACKEND": "session_start",
    "PGC_SUSET": "anytime_superuser",
    "PGC_USERSET": "anytime_user",
    "PGC_INTERNAL": "never",
}

_INSTRUCTIONS = {
    Kind.EXISTS: 'Give "true" if the answer says the parameter or code exists (or can be set) '
    'in that version, "false" if it says it does not.',
    Kind.CONTEXT: "Give one of: restart (needs a server restart), reload (configuration reload), "
    "session_start (only at connection start), anytime_superuser (superusers can change it at "
    "any time), anytime_user (any user can change it at any time), never (cannot be changed).",
    Kind.DEFAULT: "Give the default value exactly as the answer states it.",
    Kind.DEFAULT_CHANGE: "Give the new default value and the release where it changed, "
    'separated by a space (e.g. "0.9 14.0").',
    Kind.CODE_BY_CONDITION: "Give the five-character SQLSTATE code the answer states.",
    Kind.CONDITION_BY_CODE: "Give the condition name the answer states.",
    Kind.RESOLVED_DEFAULT: "Give the default value the answer states; if it gives an "
    "expression and its result, give the result.",
    Kind.OLD_NAME: "Give the name of the parameter the answer says the old name now sets.",
    Kind.CHANGE_REASON: "Give the release the answer says the change happened in (e.g. 13.0).",
    Kind.MINOR_ADDED: "Give the release the answer says added the parameter (e.g. 16.4).",
}

_EXTRACT_SYSTEM = """You read an answer to a PostgreSQL question and extract the value it gives. \
Reply with one JSON object: {"value": "<value>"}. Use {"value": null} if the answer does not give \
one, and "(empty)" if it says the value is empty (an empty string). Do not correct the answer or \
add knowledge."""

# The gold form of an empty value: a token match cannot find the empty string.
EMPTY = "(empty)"


def expected_values(item: Item) -> tuple[str, ...]:
    if item.kind is Kind.CONTEXT:
        return tuple(CONTEXT_EFFECT[v] for v in item.gold_values)
    return tuple(v if v else EMPTY for v in item.gold_values)


def extract(model: ChatModel, item: Item, answer: str) -> str | None:
    """The value the answer gives, or None when it gives none.

    None is not the string "none", which is a value some parameters take
    (log_statement = none).
    """
    instruction = _INSTRUCTIONS.get(item.kind)
    if instruction is None:
        return None
    user = f"Question: {item.question}\nAnswer: {answer}\nInstruction: {instruction}"
    # A transport failure propagates: recording no value would score a server
    # outage as a wrong answer. Only an unreadable reply counts as no value.
    text = model.complete([Message("system", _EXTRACT_SYSTEM), Message("user", user)])
    try:
        reply = parse_json_reply(text)
    except LlmError:
        return None
    value = reply.get("value")
    return None if value is None else str(value)


_SPLIT = re.compile(r"[\s,;()]+")


def value_correct(item: Item, value: str | None) -> bool:
    if value is None or not value.strip():
        return False
    tokens = [t for t in _SPLIT.split(value) if t] + [value]
    return all(value_matches(g, tokens) for g in expected_values(item))


def load_values(path: Path) -> dict[str, str | None]:
    if not path.exists():
        return {}
    return {
        d["item_id"]: d["value"]
        for d in (json.loads(line) for line in path.read_text().splitlines() if line.strip())
    }


def value_report(
    items: Sequence[Item], answered: dict[str, bool], values: dict[str, str | None], seed: int = 0
) -> tuple[Interval, dict[str, Interval]]:
    """Value accuracy on answerable items (abstentions count as wrong), overall and by kind."""
    scored = [
        (i, answered[i.id] and value_correct(i, values.get(i.id)))
        for i in items
        if i.expect is Expect.ANSWER and i.id in answered
    ]
    rng = random.Random(seed)
    overall = bootstrap([ok for _, ok in scored], rng)
    by_kind = {
        k: bootstrap([ok for i, ok in scored if i.kind.value == k], rng)
        for k in sorted({i.kind.value for i, _ in scored})
    }
    return overall, by_kind


def strict_accuracy(
    items: Sequence[Item], records: Sequence[Record], values: dict[str, str | None], seed: int = 0
) -> Interval:
    """Answerable items that are both grounded (gold evidence) and value-correct.

    Grounded scoring alone accepts an answer that cites the right row but
    misstates it; value scoring alone accepts an unsupported answer. Strict
    accuracy needs both.
    """
    by_id = {r.item_id: r for r in records}
    flags = [
        is_correct(i, by_id[i.id]) and value_correct(i, values.get(i.id))
        for i in items
        if i.expect is Expect.ANSWER and i.id in by_id
    ]
    return bootstrap(flags, random.Random(seed))
