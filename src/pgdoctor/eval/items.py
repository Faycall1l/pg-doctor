"""Benchmark items and their JSONL storage."""

from __future__ import annotations

import json
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from enum import Enum
from pathlib import Path

__all__ = ["Expect", "Item", "Kind", "load_items", "save_items"]


class Kind(Enum):
    EXISTS = "exists"  # is X defined at V (paired version traps)
    CONTEXT = "context"  # does changing X need a restart / reload at V
    DEFAULT = "default"  # compiled-in default of X at V
    DEFAULT_CHANGE = "default_change"  # when did the default of X change, and to what
    CODE_BY_CONDITION = "code_by_condition"
    CONDITION_BY_CODE = "condition_by_code"
    UNKNOWN_SUBJECT = "unknown_subject"  # a name that is not a parameter or code
    VERSION_NOT_COVERED = "version_not_covered"
    CHANGED_IN_GAP = "changed_in_gap"  # the value changed at an unobserved release around V
    # Item set v3: what resolved defaults, old names and release notes make answerable.
    RESOLVED_DEFAULT = "resolved_default"  # a default written as a C symbol in the source
    OLD_NAME = "old_name"  # a former name the server still maps to a parameter
    CHANGE_REASON = "change_reason"  # which release changed X and why (release notes)
    MINOR_ADDED = "minor_added"  # which minor release of a branch added X


class Expect(Enum):
    ANSWER = "answer"
    ABSTAIN = "abstain"


@dataclass(frozen=True, slots=True)
class Item:
    id: str
    split: str  # "dev" or "test"
    kind: Kind
    question: str
    version: str
    expect: Expect
    subject: str  # the identifier the item is about (used for the split)
    gold_values: tuple[str, ...] = ()  # each must appear in the cited rows
    gold_sources: tuple[str, ...] = ()  # at least one must be among the cited sources
    pair: str | None = None  # id of the version-trap twin
    origin: str | None = None  # template question a free-form question was rewritten from

    def to_json(self) -> str:
        d = asdict(self)
        d["kind"], d["expect"] = self.kind.value, self.expect.value
        if d["origin"] is None:  # template items: keep files written before the field
            del d["origin"]
        return json.dumps(d, ensure_ascii=False, sort_keys=True)

    @classmethod
    def from_json(cls, line: str) -> Item:
        d = json.loads(line)
        return cls(
            id=d["id"],
            split=d["split"],
            kind=Kind(d["kind"]),
            question=d["question"],
            version=d["version"],
            expect=Expect(d["expect"]),
            subject=d["subject"],
            gold_values=tuple(d["gold_values"]),
            gold_sources=tuple(d["gold_sources"]),
            pair=d["pair"],
            origin=d.get("origin"),
        )


def save_items(path: Path, items: Iterable[Item]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(i.to_json() + "\n" for i in items))


def load_items(path: Path) -> list[Item]:
    items = [Item.from_json(line) for line in path.read_text().splitlines() if line.strip()]
    if len({i.id for i in items}) != len(items):
        raise ValueError(f"{path}: duplicate item ids")
    return items
