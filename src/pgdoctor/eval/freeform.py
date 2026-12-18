"""Free-form questions: template items rewritten as the messages users write.

Template questions share a handful of phrasings, so a system can do well on them
by matching surface forms. Here each minted item is rewritten by a language model
in one of several registers, the way paraphrase sets are built for KGQA
robustness tests (e.g. LC-QuAD 2.0's verbalised and paraphrased questions,
Dubey et al., ISWC 2019). Gold answers carry over unchanged, so every rewrite is
checked mechanically: the identifiers and the version of the original must
appear verbatim, and no gold value absent from the original may appear (that
would hand the answer to the system). A rewrite that fails is retried with the
problem stated, then the item is dropped.
"""

from __future__ import annotations

import re
from dataclasses import replace

from pgdoctor.agent.llm import ChatModel, LlmError, Message, parse_json_reply
from pgdoctor.eval.items import Expect, Item

__all__ = ["MAX_OVERLAP", "STYLES", "anchors", "overlap", "problem", "rewrite"]

# Registers assigned round-robin, so the set covers each about equally.
STYLES = (
    "a terse chat message, lowercase, no greeting",
    "a message that first says what the user is trying to do, then asks",
    "a message that quotes the relevant line of a postgresql.conf, then asks",
    "an indirect question that does not use the words of the original",
)

MAX_LENGTH = 400
# Word-set Jaccard similarity to the template above which a rewrite counts as a
# copy; a first pass without it left 57 of 168 rewrites at or above 0.8.
MAX_OVERLAP = 0.8
ATTEMPTS = 3

_SYSTEM = """You rewrite questions about PostgreSQL as a real user would write them \
in a support channel. Keep the meaning exactly: same subject, same version, same thing asked. \
Copy every identifier (parameter names, condition names, SQLSTATE codes) and every version \
number exactly as written. Change the wording and sentence structure; do not reuse the \
original sentence. Do not answer the question, and do not invent error messages, values or \
other facts about PostgreSQL.
Reply with one JSON object: {"question": "<rewritten question>"}."""

_IDENTIFIER = re.compile(r"\b(?:[a-z][a-z0-9]*(?:_[a-z0-9]+)+|[0-9A-Z]{5})\b")
_BOOLEAN = {"true", "false"}


def anchors(item: Item) -> list[str]:
    """Strings the rewrite must keep: identifiers of the original, and its version."""
    origin = item.origin or item.question
    found = list(dict.fromkeys(_IDENTIFIER.findall(origin)))
    if item.version in origin:
        found.append(item.version)
    return found


def overlap(a: str, b: str) -> float:
    """Jaccard similarity of the word sets of two texts."""
    x, y = set(re.findall(r"\w+", a.lower())), set(re.findall(r"\w+", b.lower()))
    return len(x & y) / len(x | y) if x | y else 1.0


def _mentions(text: str, value: str) -> bool:
    pattern = rf"(?<![\w.]){re.escape(value)}(?![\w.])"
    return re.search(pattern, text, re.IGNORECASE) is not None


def problem(item: Item, text: str) -> str | None:
    """Why a rewrite cannot replace the original, or None if it can."""
    origin = item.origin or item.question
    if not text.strip():
        return "the rewrite is empty"
    if len(text) > MAX_LENGTH:
        return f"the rewrite is longer than {MAX_LENGTH} characters"
    if overlap(origin, text) >= MAX_OVERLAP:
        return "the rewrite is too close to the original; use different words and structure"
    missing = [a for a in anchors(item) if a.lower() not in text.lower()]
    if missing:
        return "the rewrite must contain, exactly as written: " + ", ".join(missing)
    if item.expect is Expect.ANSWER:
        leaked = [
            g
            for g in item.gold_values
            if g.lower() not in _BOOLEAN and not _mentions(origin, g) and _mentions(text, g)
        ]
        if leaked:
            return "the rewrite gives away the answer: " + ", ".join(leaked)
    return None


def rewrite(model: ChatModel, item: Item, style: str) -> Item | None:
    """The item with a free-form question, or None if no rewrite passed the checks."""
    messages = [
        Message("system", _SYSTEM),
        Message("user", f"Style: {style}\nQuestion: {item.question}"),
    ]
    for _ in range(ATTEMPTS):
        reply = model.complete(messages)  # transport errors propagate
        try:
            text = str(parse_json_reply(reply).get("question", ""))
        except LlmError:
            text = ""
        issue = problem(replace(item, origin=item.question), text)
        if issue is None:
            return replace(item, question=text.strip(), origin=item.question)
        messages += [
            Message("assistant", reply),
            Message("user", f"Not usable: {issue}. Rewrite it again."),
        ]
    return None
