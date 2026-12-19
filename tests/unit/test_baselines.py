import json
from typing import Any

from pgdoctor.agent.llm import Message
from pgdoctor.core.versions import PgVersion
from pgdoctor.eval.bm25 import Bm25, tokenize
from pgdoctor.eval.compare import compare, holm, mcnemar_exact
from pgdoctor.eval.items import Expect, Item, Kind
from pgdoctor.eval.systems import Chunk, ClosedBook, TextRag
from pgdoctor.eval.value import expected_values, value_correct


class Scripted:
    def __init__(self, *replies: dict[str, Any]) -> None:
        self.replies = [json.dumps(r) for r in replies]
        self.calls: list[list[Message]] = []

    def complete(self, messages: list[Message]) -> str:
        self.calls.append(messages)
        return self.replies.pop(0)


def v(s: str) -> PgVersion:
    return PgVersion.parse(s)


def test_tokenize_keeps_identifiers_and_parts() -> None:
    assert tokenize("Is wal_keep_size set?") == [
        "is",
        "wal_keep_size",
        "wal",
        "keep",
        "size",
        "set",
    ]


def test_bm25_ranks_the_matching_document_first() -> None:
    index = Bm25(["parameter work_mem default 4096", "parameter wal_keep_size", "sqlstate 42P01"])
    assert index.top("what is wal_keep_size", 2) == [1]
    assert index.top("parameter", 3, among=[2]) == []


REPO = "https://github.com/postgres/postgres/"
CHUNKS = [
    Chunk(v("12.22"), "REL_12_22", REPO + "a", "PostgreSQL 12.22: parameter wal_keep_segments"),
    Chunk(v("13.0"), "REL_13_0", REPO + "b", "PostgreSQL 13.0: parameter wal_keep_size"),
]


def test_rag_cites_retrieved_chunks() -> None:
    model = Scripted({"answer": "Yes.", "citations": [1, 9]})
    result = TextRag(model, CHUNKS, versioned=False).ask("Is wal_keep_size there?", v("13.0"))
    assert result.answered
    assert result.sources == (REPO + "b",)
    assert "[1] PostgreSQL 13.0: parameter wal_keep_size" in model.calls[0][1].content


def test_versioned_rag_only_sees_the_nearest_release() -> None:
    model = Scripted({"abstain": "not_in_excerpts", "detail": "absent"})
    result = TextRag(model, CHUNKS, versioned=True).ask("Is wal_keep_size there?", v("12.22"))
    assert not result.answered
    assert result.reason == "not_in_excerpts"
    assert "REL_13_0" not in model.calls[0][1].content
    below = TextRag(Scripted(), CHUNKS, versioned=True).ask("wal_keep_size", v("9.6.0"))
    assert below.reason == "no_release"


def test_two_hop_rag_follows_a_symbol_to_its_definition() -> None:
    chunks = [
        Chunk(
            v("17.0"),
            "REL_17_0",
            REPO + "param",
            "PostgreSQL 17.0: parameter foo_param\n\t{\"foo_param\", PGC_USERSET, 0, DEFAULT_FOO},",
        ),
        Chunk(
            v("17.0"),
            "REL_17_0",
            REPO + "symbol",
            "PostgreSQL 17.0: symbol DEFAULT_FOO\n#define DEFAULT_FOO 42",
        ),
        Chunk(v("17.0"), "REL_17_0", REPO + "other", "PostgreSQL 17.0: parameter other_param"),
    ]
    model = Scripted({"answer": "42", "citations": [2]})
    result = TextRag(model, chunks, versioned=False, two_hop=True).ask(
        "What is the default of foo_param?", v("17.0")
    )
    assert result.answered
    assert "#define DEFAULT_FOO 42" in model.calls[0][1].content
    assert result.sources == (REPO + "symbol",)


def test_closed_book() -> None:
    assert ClosedBook(Scripted({"answer": "No."})).ask("q", v("15.4")).answered
    abstained = ClosedBook(Scripted({"abstain": "not_sure"})).ask("q", v("15.4"))
    assert abstained.reason == "not_sure"


def item(kind: Kind, gold: tuple[str, ...]) -> Item:
    return Item("x", "dev", kind, "q", "17.2", Expect.ANSWER, "s", gold_values=gold)


def test_context_is_compared_on_its_effect() -> None:
    i = item(Kind.CONTEXT, ("PGC_SIGHUP",))
    assert expected_values(i) == ("reload",)
    assert value_correct(i, "reload")
    assert not value_correct(i, "restart")


def test_value_correct_matches_every_gold_value() -> None:
    i = item(Kind.DEFAULT_CHANGE, ("0.9", "14.0"))
    assert value_correct(i, "0.9 14.0")
    assert value_correct(i, "0.9 (since 14.0)")
    assert not value_correct(i, "0.9")
    assert not value_correct(i, "none")
    assert not value_correct(i, None)


def test_mcnemar_and_holm() -> None:
    assert mcnemar_exact(0, 0) == 1.0
    assert mcnemar_exact(5, 5) == 1.0
    assert abs(mcnemar_exact(10, 0) - 2 / 1024) < 1e-12
    assert holm([0.01, 0.04, 0.03]) == [0.03, 0.06, 0.06]
    ref = {"a": True, "b": True, "c": False}
    [c] = compare(ref, {"x": {"a": False, "b": True, "c": True}})
    assert (c.only_reference, c.only_other, c.p) == (1, 1, 1.0)


NOTES = REPO + "blob/REL_13_23/doc/src/sgml/release-13.sgml#L"


def test_versioned_rag_keeps_release_notes_up_to_the_version() -> None:
    chunks = [
        *CHUNKS,
        Chunk(v("13.0"), "REL_13_23", NOTES + "1", "PostgreSQL 13.0 release notes: wal_keep_size"),
        Chunk(v("13.5"), "REL_13_23", NOTES + "2", "PostgreSQL 13.5 release notes: wal_keep_size"),
    ]
    model = Scripted({"answer": "Renamed.", "citations": [1]})
    TextRag(model, chunks, versioned=True).ask("wal_keep_size", v("13.2"))
    prompt = model.calls[0][1].content
    # The nearest source release is 13.0 (notes do not count as releases);
    # the 13.0 note is in, the 13.5 one is later than the asked version.
    assert "parameter wal_keep_size" in prompt
    assert "13.0 release notes" in prompt
    assert "13.5 release notes" not in prompt


def test_none_and_empty_are_values_not_sentinels() -> None:
    log_statement = item(Kind.DEFAULT, ("none",))
    assert value_correct(log_statement, "none")
    assert not value_correct(log_statement, None)
    empty = item(Kind.DEFAULT, ("",))
    assert value_correct(empty, "(empty)")
    assert not value_correct(empty, "")
