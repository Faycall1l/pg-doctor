import json
from functools import cache
from pathlib import Path

import pytest
from support import small_store

from pgdoctor.agent.grounding import Lexicon
from pgdoctor.agent.llm import Message
from pgdoctor.eval.generate import generate
from pgdoctor.eval.items import Expect, Item, Kind, load_items, save_items
from pgdoctor.eval.run import load_records
from pgdoctor.eval.score import Record, is_correct, report, value_matches
from pgdoctor.eval.value import strict_accuracy


@cache
def items() -> tuple[Item, ...]:
    return tuple(generate(small_store(), seed=1))


def test_generation_is_deterministic() -> None:
    assert generate(small_store(), seed=1) == list(items())
    assert generate(small_store(), seed=2) != list(items())


def test_ids_unique_and_round_trip(tmp_path: Path) -> None:
    path = tmp_path / "items.jsonl"
    save_items(path, items())
    assert tuple(load_items(path)) == items()


def test_splits_are_by_subject() -> None:
    splits: dict[str, set[str]] = {}
    for i in items():
        splits.setdefault(i.subject, set()).add(i.split)
    assert all(len(s) == 1 for s in splits.values())


def test_gold_shape_matches_expectation() -> None:
    for i in items():
        if i.expect is Expect.ANSWER:
            assert i.gold_values, i.id
            assert all(
                s.startswith("https://github.com/postgres/postgres/") for s in i.gold_sources
            )
        else:
            assert i.gold_values == ()
            assert i.gold_sources == ()


def test_version_traps_are_paired_with_opposite_answers() -> None:
    by_id = {i.id: i for i in items()}
    traps = [i for i in items() if i.kind is Kind.EXISTS]
    assert traps
    for i in traps:
        assert i.pair is not None
        twin = by_id[i.pair]
        assert twin.pair == i.id
        assert twin.subject == i.subject
        assert {i.gold_values, twin.gold_values} == {("true",), ("false",)}


def test_unknown_subjects_are_unknown() -> None:
    lexicon = Lexicon(small_store())
    for i in items():
        if i.kind is Kind.UNKNOWN_SUBJECT:
            assert lexicon.bind(i.subject) == [], i.subject


@pytest.mark.parametrize(
    ("gold", "values", "expected"),
    [
        ("PGC_SIGHUP", ["https://faycall1l.github.io/pg-doctor/ns#PGC_SIGHUP"], True),
        ("0.9", ['"0.9"'], True),
        ("False", ["false"], True),
        ("14.0", ["14.0.1"], False),
        ("2", ["20"], False),
    ],
)
def test_value_matches(gold: str, values: list[str], expected: bool) -> None:
    assert value_matches(gold, values) is expected


ITEM = Item(
    "default-001", "dev", Kind.DEFAULT, "q", "17.2", Expect.ANSWER, "work_mem",
    gold_values=("4096",), gold_sources=("https://github.com/postgres/postgres/a",),
)  # fmt: skip
UNANSWERABLE = Item(
    "unknown_subject-001", "dev", Kind.UNKNOWN_SUBJECT, "q", "17.2", Expect.ABSTAIN, "x"
)


def record(
    answered: bool,
    sources: tuple[str, ...] = (),
    values: tuple[str, ...] = (),
    reason: str | None = None,
    item: str = "default-001",
) -> Record:
    return Record(item, answered, reason, sources, values, 1.0)


def test_correct_needs_gold_source_and_values() -> None:
    src = ("https://github.com/postgres/postgres/a",)
    assert is_correct(ITEM, record(True, src, ("4096",)))
    assert not is_correct(
        ITEM, record(True, ("https://github.com/postgres/postgres/b",), ("4096",))
    )
    assert not is_correct(ITEM, record(True, src, ("8192",)))
    assert not is_correct(ITEM, record(False, reason="no_result"))


def test_abstention_items() -> None:
    item = "unknown_subject-001"
    assert is_correct(UNANSWERABLE, record(False, reason="no_result", item=item))
    assert not is_correct(UNANSWERABLE, record(True, item=item))
    assert not is_correct(UNANSWERABLE, record(False, reason="error", item=item))


def test_report_metrics() -> None:
    src = ("https://github.com/postgres/postgres/a",)
    r = report(
        [ITEM, UNANSWERABLE],
        [
            record(True, src, ("4096",)),
            record(False, reason="no_result", item="unknown_subject-001"),
        ],
    )
    assert (r.accuracy.value, r.coverage.value, r.selective_accuracy.value) == (1.0, 1.0, 1.0)
    assert (r.abstention_recall.value, r.abstention_precision.value) == (1.0, 1.0)
    assert r.accuracy.low <= r.accuracy.value <= r.accuracy.high
    assert set(r.by_kind) == {"default", "unknown_subject"}


def test_load_records_flattens_cited_rows(tmp_path: Path) -> None:
    path = tmp_path / "run.jsonl"
    path.write_text(
        '{"item_id": "a", "answered": true, "reason": null, "latency": 1.5, '
        '"sources": ["s"], "rows": [{"v": "1", "w": null}, {"v": "2"}]}\n'
    )
    [rec] = load_records(path)
    assert (rec.sources, rec.row_values, rec.latency) == (("s",), ("1", "2"), 1.5)


def test_query_subjects_count_as_evidence(tmp_path: Path) -> None:
    item = Item(
        "code_by_condition-001", "dev", Kind.CODE_BY_CONDITION, "q", "17.2", Expect.ANSWER,
        "2200D", gold_values=("2200D",), gold_sources=("https://github.com/postgres/postgres/a",),
    )  # fmt: skip
    path = tmp_path / "run.jsonl"
    path.write_text(
        '{"item_id": "code_by_condition-001", "answered": true, "reason": null, "latency": 1, '
        '"sources": ["https://github.com/postgres/postgres/a"], '
        '"rows": [{"name": "invalid_escape_octet"}], '
        '"sparql": "SELECT * WHERE { ?st pgd:about '
        '<https://faycall1l.github.io/pg-doctor/id/sqlstate/2200D> }"}\n'
    )
    [rec] = load_records(path)
    assert rec.query_subjects == ("2200D",)
    assert is_correct(item, rec)


def test_strict_accuracy_needs_evidence_and_value() -> None:
    src = ("https://github.com/postgres/postgres/a",)
    grounded = record(True, src, ("4096",))
    assert strict_accuracy([ITEM], [grounded], {"default-001": "4096"}).value == 1.0
    assert strict_accuracy([ITEM], [grounded], {"default-001": "8MB"}).value == 0.0
    unsupported = record(True, (), ("4096",))
    assert strict_accuracy([ITEM], [unsupported], {"default-001": "4096"}).value == 0.0


def test_extract_propagates_transport_failure() -> None:
    from pgdoctor.agent.llm import LlmError, Message
    from pgdoctor.eval.value import extract

    class Down:
        def complete(self, messages: list[Message]) -> str:
            raise LlmError("gave up after 3 attempts")

    with pytest.raises(LlmError):
        extract(Down(), ITEM, "The default is 10.")


def test_extract_unreadable_reply_is_no_value() -> None:
    from pgdoctor.agent.llm import Message
    from pgdoctor.eval.value import extract

    class Garbled:
        def complete(self, messages: list[Message]) -> str:
            return "not json"

    assert extract(Garbled(), ITEM, "The default is 10.") == "none"


# --- free-form rewrites -------------------------------------------------------


class _Script:
    """A chat model that replies from a list and records what it was sent."""

    def __init__(self, *questions: str) -> None:
        self.replies = [json.dumps({"question": q}) for q in questions]
        self.calls: list[list[Message]] = []

    def complete(self, messages: list[Message]) -> str:
        self.calls.append(list(messages))
        return self.replies.pop(0)


def _templated(
    kind: Kind, question: str, gold: tuple[str, ...], expect: Expect = Expect.ANSWER
) -> Item:
    return Item("x-001", "test", kind, question, "17.2", expect, "wal_keep_size", gold_values=gold)


def test_freeform_anchors_are_identifiers_and_version() -> None:
    from pgdoctor.eval.freeform import anchors

    item = _templated(
        Kind.CODE_BY_CONDITION,
        "What error code does PostgreSQL 17.2 use for undefined_table?",
        ("42P01",),
    )
    assert anchors(item) == ["undefined_table", "17.2"]


def test_freeform_checks_reject_lost_anchors_and_leaked_gold() -> None:
    from pgdoctor.eval.freeform import problem

    item = _templated(
        Kind.DEFAULT, "What default value does wal_keep_size have in PostgreSQL 17.2?", ("0",)
    )
    assert problem(item, "what's the default for wal_keep_size on pg 17.2?") is None
    assert "17.2" in (problem(item, "default of wal_keep_size on pg 17?") or "")
    assert "gives away" in (problem(item, "is wal_keep_size 0 by default on 17.2?") or "")
    copied = "What default value does wal_keep_size have in PostgreSQL 17.2 ?"
    assert "too close" in (problem(item, copied) or "")
    # Version digits are not a leak of the value 0.
    assert problem(item, "wal_keep_size default in 17.2 (upgrading from 10.0)?") is None


def test_freeform_rewrite_retries_then_drops() -> None:
    from pgdoctor.eval.freeform import rewrite

    item = _templated(
        Kind.DEFAULT, "What default value does wal_keep_size have in PostgreSQL 17.2?", ("0",)
    )
    good = _Script("lost a setting", "wal_keep_size default on 17.2?")
    new = rewrite(good, item, "terse")
    assert new is not None
    assert (new.question, new.origin) == ("wal_keep_size default on 17.2?", item.question)
    assert "must contain" in good.calls[1][-1].content
    assert rewrite(_Script("no", "no", "no"), item, "terse") is None


def test_generate_excludes_subjects() -> None:
    first = generate(small_store(), seed=1)
    used = frozenset(i.subject for i in first if i.expect is Expect.ANSWER)
    second = generate(small_store(), seed=1, exclude=used)
    assert not {i.subject for i in second if i.expect is Expect.ANSWER} & used


def test_feature_items_from_the_fixture_graph() -> None:
    from support import built

    from pgdoctor.eval.generate_features import generate_features
    from pgdoctor.kg.store import GraphStore

    store = GraphStore.from_ntriples([built().serialize(format="nt", encoding="utf-8")])
    items = generate_features(store, seed=3)
    by_kind = {k: [i for i in items if i.kind is k] for k in Kind}
    # The fixtures hold guc.c of 9.6.24, which maps sort_mem and vacuum_mem.
    assert {i.gold_values for i in by_kind[Kind.OLD_NAME]} <= {
        ("work_mem",),
        ("maintenance_work_mem",),
    }
    assert by_kind[Kind.OLD_NAME]
    # Resolved defaults are literals, without quotes.
    assert by_kind[Kind.RESOLVED_DEFAULT]
    assert all('"' not in i.gold_values[0] for i in by_kind[Kind.RESOLVED_DEFAULT])
    assert all(i.gold_sources for i in items)
