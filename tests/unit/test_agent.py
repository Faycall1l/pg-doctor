import json
import threading
from collections.abc import Iterator
from functools import cache
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any

import pytest
from support import small_store

from pgdoctor.agent.grounding import Lexicon, coverage, gaps, schema_summary
from pgdoctor.agent.guard import ROW_LIMIT, QueryRejected, guard
from pgdoctor.agent.llm import (
    LlmConfig,
    LlmError,
    Message,
    OpenAICompatibleClient,
    parse_json_reply,
)
from pgdoctor.agent.loop import (
    Abstention,
    Agent,
    Answer,
    Reason,
    _cites_notes,
    _reads_notes,
    _syntax_hint,
)
from pgdoctor.core.versions import PgVersion
from pgdoctor.kg.store import GraphStore


@cache
def store() -> GraphStore:
    return small_store()


def v(s: str) -> PgVersion:
    return PgVersion.parse(s)


class Scripted:
    """A chat model that replies from a script and records what it was sent."""

    def __init__(self, *replies: dict[str, Any] | str) -> None:
        self.replies = [r if isinstance(r, str) else json.dumps(r) for r in replies]
        self.calls: list[list[Message]] = []

    def complete(self, messages: list[Message]) -> str:
        self.calls.append(list(messages))
        if not self.replies:
            raise AssertionError("model called more often than scripted")
        return self.replies.pop(0)


EXISTS_QUERY = """SELECT ?value ?source WHERE {
  ?p dcterms:identifier "wal_keep_segments" .
  ?st pgd:about ?p ; pgd:aspect pgd:exists ; pgd:value ?value ;
      pgd:firstOrdinal ?f ; pgd:lastOrdinal ?l ; prov:wasDerivedFrom/pgd:permalink ?source .
  FILTER (?f <= %d && %d <= ?l) }"""


def exists_query(version: str) -> str:
    o = v(version).ordinal
    return EXISTS_QUERY % (o, o)


# --- guard ------------------------------------------------------------------


def test_guard_adds_prefixes_and_limit() -> None:
    q = guard("SELECT ?s WHERE { ?s a pgd:Release }")
    assert not q.is_ask
    assert q.text.startswith("PREFIX pgd:")
    assert q.text.rstrip().endswith(f"LIMIT {ROW_LIMIT}")


def test_guard_keeps_an_existing_limit_and_ask() -> None:
    assert guard("SELECT ?s WHERE { ?s ?p ?o } LIMIT 3").text.rstrip().endswith("LIMIT 3")
    assert guard("ASK { ?s a pgd:Release }").is_ask


@pytest.mark.parametrize(
    ("query", "message"),
    [
        ("INSERT DATA { <a> <b> <c> }", "not a valid"),
        ("DELETE WHERE { ?s ?p ?o }", "not a valid"),
        ("SELECT * WHERE { SERVICE <http://example.org/sparql> { ?s ?p ?o } }", "SERVICE"),
        ("SELECT * FROM <http://example.org/g> WHERE { ?s ?p ?o }", "FROM"),
        ("CONSTRUCT { ?s ?p ?o } WHERE { ?s ?p ?o }", "only SELECT and ASK"),
        ("SELEC ?s WHERE { ?s ?p ?o }", "not a valid"),
    ],
)
def test_guard_rejects(query: str, message: str) -> None:
    with pytest.raises(QueryRejected, match=message):
        guard(query)


def test_guard_warns_about_two_aspects_on_one_statement() -> None:
    q = guard("SELECT * WHERE { ?st pgd:aspect pgd:context ; pgd:aspect pgd:bootValue . }")
    assert len(q.warnings) == 1
    assert "?st" in q.warnings[0]
    assert "bootValue" in q.warnings[0]
    ok = guard("SELECT * WHERE { ?a pgd:aspect pgd:context . ?b pgd:aspect pgd:bootValue }")
    assert ok.warnings == ()


def test_empty_result_feedback_carries_guard_warnings() -> None:
    bad = "SELECT ?v WHERE { ?st pgd:aspect pgd:context ; pgd:aspect pgd:exists ; pgd:value ?v }"
    model = Scripted({"sparql": bad}, {"sparql": bad})
    Agent(store(), model, max_repairs=1).ask("wal_keep_size?", v("18.7"))
    assert "separate statement variable" in model.calls[1][-1].content


# --- llm --------------------------------------------------------------------


@pytest.mark.parametrize(
    "reply",
    [
        '{"sparql": "ASK {}"}',
        '```json\n{"sparql": "ASK {}"}\n```',
        '<think>reasoning {not json}</think>{"sparql": "ASK {}"}',
        'Here it is: {"sparql": "ASK {}"} done',
    ],
)
def test_parse_json_reply(reply: str) -> None:
    assert parse_json_reply(reply) == {"sparql": "ASK {}"}


@pytest.mark.parametrize("reply", ["no json", "[1, 2]", '{"a": '])
def test_parse_json_reply_rejects(reply: str) -> None:
    with pytest.raises(LlmError):
        parse_json_reply(reply)


def test_config_from_env() -> None:
    with pytest.raises(LlmError, match="PGD_LLM_API_KEY"):
        LlmConfig.from_env({"PGD_LLM_BASE_URL": "http://x", "PGD_LLM_MODEL": "m"})
    c = LlmConfig.from_env(
        {
            "PGD_LLM_BASE_URL": "http://x/v1/",
            "PGD_LLM_API_KEY": "k",
            "PGD_LLM_MODEL": "m",
            "PGD_LLM_JSON_MODE": "0",
            "PGD_LLM_ATTEMPTS": "8",
        }
    )
    assert (c.base_url, c.json_mode, c.temperature) == ("http://x/v1", False, 0.0)
    assert c.attempts == 8
    assert c.extra_body == {}


@pytest.mark.parametrize(("raw", "message"), [("{", "not valid JSON"), ("[1]", "JSON object")])
def test_config_rejects_bad_extra_body(raw: str, message: str) -> None:
    env = {"PGD_LLM_BASE_URL": "u", "PGD_LLM_API_KEY": "k", "PGD_LLM_MODEL": "m"}
    with pytest.raises(LlmError, match=message):
        LlmConfig.from_env({**env, "PGD_LLM_EXTRA_BODY": raw})


@pytest.fixture
def server() -> Iterator[tuple[str, list[dict[str, Any]], list[int]]]:
    """A local chat completions endpoint: records requests, fails with queued status codes."""
    received: list[dict[str, Any]] = []
    failures: list[int] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            body["_auth"] = self.headers["Authorization"]
            received.append(body)
            if failures:
                self.send_response(failures.pop(0))
                self.end_headers()
                self.wfile.write(b"{}")
                return
            payload = {"choices": [{"message": {"content": '{"ok": true}'}}]}
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.end_headers()
            self.wfile.write(json.dumps(payload).encode())

        def log_message(self, format: str, *args: object) -> None:
            pass

    httpd = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{httpd.server_port}/v1", received, failures
    httpd.shutdown()


def test_client_request_shape(server: tuple[str, list[dict[str, Any]], list[int]]) -> None:
    url, received, _ = server
    extra = {"chat_template_kwargs": {"enable_thinking": False}}
    client = OpenAICompatibleClient(LlmConfig(url, "secret", "some-model", extra_body=extra))
    assert client.complete([Message("user", "hi")]) == '{"ok": true}'
    body = received[0]
    assert body["model"] == "some-model"
    assert body["messages"] == [{"role": "user", "content": "hi"}]
    assert body["response_format"] == {"type": "json_object"}
    assert body["_auth"] == "Bearer secret"
    assert body["chat_template_kwargs"] == {"enable_thinking": False}


def test_client_retries_server_errors_not_client_errors(
    server: tuple[str, list[dict[str, Any]], list[int]],
) -> None:
    url, received, failures = server
    client = OpenAICompatibleClient(LlmConfig(url, "k", "m"), backoff=0)
    failures.extend([503, 429])
    assert client.complete([Message("user", "hi")]) == '{"ok": true}'
    assert len(received) == 3
    failures.append(401)
    with pytest.raises(LlmError, match="HTTP 401"):
        client.complete([Message("user", "hi")])


def test_client_retries_errors_while_reading_the_body(
    server: tuple[str, list[dict[str, Any]], list[int]], monkeypatch: pytest.MonkeyPatch
) -> None:
    import ssl
    import urllib.request

    url, _, _ = server
    real = urllib.request.urlopen
    calls: list[int] = []

    def flaky(*args: Any, **kwargs: Any) -> Any:
        calls.append(1)
        if len(calls) == 1:
            raise ssl.SSLError("record layer failure")
        return real(*args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", flaky)
    client = OpenAICompatibleClient(LlmConfig(url, "k", "m"), backoff=0)
    assert client.complete([Message("user", "hi")]) == '{"ok": true}'
    assert len(calls) == 2


# --- grounding --------------------------------------------------------------


def test_coverage_and_lexicon() -> None:
    s = store()
    assert coverage(s).covers(v("15.4"))
    assert not coverage(s).covers(v("9.5.0"))
    bound = Lexicon(s).bind("Why does undefined_table happen, and what about WAL_KEEP_SIZE?")
    assert {(b.identifier, b.kind) for b in bound} == {
        ("42P01", "sqlstate"),
        ("wal_keep_size", "parameter"),
    }


def test_gaps_report_changes_between_observations() -> None:
    s = store()
    # 2203A is absent at 9.6.24 and present at 17.2 in the fixtures.
    bound = Lexicon(s).bind("2203A")
    found = gaps(s, bound, v("14.0"))
    assert [(g.identifier, g.aspect, g.last_seen, g.next_seen) for g in found] == [
        ("2203A", "exists", "9.6.24", "17.2")
    ]
    assert gaps(s, bound, v("17.2")) == []


def test_query_prompt_lists_bound_iris_and_their_aspects() -> None:
    model = Scripted({"sparql": exists_query("18.7")}, {"answer": "Yes.", "citations": [1]})
    Agent(store(), model).ask("Is wal_keep_segments available?", v("18.7"))
    user = model.calls[0][1].content
    assert "<https://faycall1l.github.io/pg-doctor/id/parameter/wal_keep_segments>" in user
    assert "pgd:bootValue" in user
    assert "pgd:severity" not in user


def test_schema_summary_documents_aspects_and_contexts() -> None:
    text = schema_summary(store())
    assert "pgd:bootValue" in text
    assert "a change needs a restart" in text


# --- loop -------------------------------------------------------------------


def test_ungrounded_agent_skips_prechecks_binding_and_repair() -> None:
    # bonjour_delay would trip the unknown-subject gate on the grounded agent;
    # the one-shot draft is executed once and answered from its rows.
    model = Scripted({"sparql": exists_query("18.7")}, {"answer": "Yes.", "citations": [1]})
    result = Agent(store(), model, max_repairs=0, grounded=False).ask(
        "Does bonjour_delay need a restart?", v("18.7")
    )
    assert isinstance(result, Answer)
    assert len(model.calls) == 2
    assert "matched from" not in model.calls[0][1].content


def test_glossary_off_sends_empty_glossary_to_the_answer_step() -> None:
    model = Scripted({"sparql": exists_query("18.7")}, {"answer": "Yes.", "citations": [1]})
    result = Agent(store(), model, glossary=False).ask(
        "Is wal_keep_segments available?", v("18.7")
    )
    assert isinstance(result, Answer)
    assert "Glossary: none" in model.calls[1][1].content


def test_uncovered_version_abstains_without_calling_the_model() -> None:
    model = Scripted()
    result = Agent(store(), model).ask("Is wal_keep_segments available?", v("8.4.0"))
    assert isinstance(result, Abstention)
    assert result.reason is Reason.VERSION_NOT_COVERED
    assert model.calls == []


def test_answer_after_repairing_an_empty_result() -> None:
    model = Scripted(
        {"sparql": exists_query("19.0").replace("wal_keep_segments", "wal_keep_segment")},
        {"sparql": exists_query("19.0")},
        {"answer": "No: wal_keep_segments is absent in 19.0.", "citations": [1]},
    )
    result = Agent(store(), model).ask("Is wal_keep_segments available?", v("19.0"))
    assert isinstance(result, Answer)
    assert [s.outcome for s in result.steps] == ["empty", "rows"]
    assert result.rows[0]["value"] == "false"
    assert result.sources == (result.rows[0]["source"],)
    assert result.sources[0].startswith("https://github.com/postgres/postgres/blob/REL_")
    # The repair request told the model why.
    assert "no rows" in model.calls[1][-1].content


def test_rejected_and_unparsable_replies_are_fed_back() -> None:
    model = Scripted(
        "not json at all",
        {"sparql": "DELETE WHERE { ?s ?p ?o }"},
        {"sparql": exists_query("9.6.24")},
        {"answer": "Yes.", "citations": [1]},
    )
    result = Agent(store(), model).ask("Is wal_keep_segments available?", v("9.6.24"))
    assert isinstance(result, Answer)
    assert [s.outcome for s in result.steps] == ["unparsable", "rejected", "rows"]


def test_repair_budget_exhausted() -> None:
    model = Scripted(*[{"sparql": "SELEC nonsense"}] * 2)
    result = Agent(store(), model, max_repairs=1).ask("Is wal_keep_size available?", v("18.7"))
    assert isinstance(result, Abstention)
    assert result.reason is Reason.QUERY_FAILED
    assert len(result.steps) == 2


def test_empty_result_near_a_change_abstains_with_the_gap() -> None:
    empty = {"sparql": 'SELECT ?x WHERE { ?x dcterms:identifier "nothing" }'}
    model = Scripted(empty, empty)
    result = Agent(store(), model, max_repairs=1).ask("Does 2203A exist?", v("14.0"))
    assert isinstance(result, Abstention)
    assert result.reason is Reason.CHANGED_NEAR_VERSION
    # Presence is unknown at 14.0, so the model is never asked.
    assert model.calls == []
    assert "between 9.6.24 and 17.2" in result.detail


@pytest.mark.parametrize(
    "reply",
    [
        {"answer": "Yes.", "citations": []},
        {"answer": "Yes.", "citations": [2]},
        {"answer": "Yes.", "citations": ["1"]},
        {"answer": "", "citations": [1]},
        {"citations": [1]},
    ],
)
def test_answers_without_valid_citations_are_refused(reply: dict[str, Any]) -> None:
    model = Scripted({"sparql": exists_query("9.6.24")}, reply)
    result = Agent(store(), model).ask("Is wal_keep_segments available?", v("9.6.24"))
    assert isinstance(result, Abstention)
    assert result.reason is Reason.UNGROUNDED_ANSWER


def test_rows_without_sources_cannot_support_an_answer() -> None:
    query = (
        "SELECT ?id WHERE { ?st pgd:about ?p ; pgd:firstOrdinal ?f . "
        "?p dcterms:identifier ?id } LIMIT 1"
    )
    model = Scripted({"sparql": query}, {"answer": "Some id.", "citations": [1]})
    # No repair budget: the unsourced rows are kept and reach the answer step.
    result = Agent(store(), model, max_repairs=0).ask("Name a parameter", v("18.7"))
    assert isinstance(result, Abstention)
    assert result.reason is Reason.UNGROUNDED_ANSWER


def test_model_abstention_is_reported() -> None:
    model = Scripted(
        {"sparql": exists_query("9.6.24")},
        {"abstain": "not_in_graph", "detail": "the graph has no performance data"},
    )
    result = Agent(store(), model).ask("Why is my query slow?", v("9.6.24"))
    assert isinstance(result, Abstention)
    assert result.reason is Reason.NOT_IN_GRAPH
    assert "performance" in result.detail


UNBOUND_QUERY = """SELECT ?code ?value ?source WHERE {
  ?st pgd:about <https://faycall1l.github.io/pg-doctor/id/sqlstate/42P01> ;
      pgd:aspect pgd:conditionName ; pgd:value ?value ;
      prov:wasDerivedFrom/pgd:permalink ?source }"""

BOUND_QUERY = """SELECT ?code ?value ?source WHERE {
  ?s dcterms:identifier ?code . FILTER (?code = "42P01")
  ?st pgd:about ?s ; pgd:aspect pgd:conditionName ; pgd:value ?value ;
      prov:wasDerivedFrom/pgd:permalink ?source }"""


def test_unbound_columns_are_repaired() -> None:
    model = Scripted(
        {"sparql": UNBOUND_QUERY}, {"sparql": BOUND_QUERY}, {"answer": "42P01.", "citations": [1]}
    )
    result = Agent(store(), model).ask("Which code is undefined_table?", v("17.2"))
    assert [s.outcome for s in result.steps] == ["unbound", "rows"]
    assert "?code is selected but never bound" in model.calls[1][-1].content
    assert isinstance(result, Answer)
    assert result.rows[0]["code"] == "42P01"


def test_unbound_rows_are_kept_when_repairs_fail() -> None:
    model = Scripted(
        {"sparql": UNBOUND_QUERY}, {"sparql": "SELEC broken"}, {"answer": "x", "citations": [1]}
    )
    result = Agent(store(), model, max_repairs=1).ask("undefined_table?", v("17.2"))
    assert isinstance(result, Answer)
    assert [s.outcome for s in result.steps] == ["unbound", "rejected"]


def test_answer_prompt_carries_glossary_of_contexts() -> None:
    query = """SELECT ?c ?source WHERE { ?p dcterms:identifier "wal_keep_size" .
      ?st pgd:about ?p ; pgd:aspect pgd:context ; pgd:value ?c ;
          pgd:firstObserved/pgd:version ?from ; prov:wasDerivedFrom/pgd:permalink ?source }"""
    model = Scripted({"sparql": query}, {"answer": "Reload.", "citations": [1]})
    Agent(store(), model).ask("Does wal_keep_size need a restart?", v("18.7"))
    answer_prompt = model.calls[1][1].content
    assert "PGC_SIGHUP: Set in the configuration files" in answer_prompt


def test_unknown_names_abstain_without_calling_the_model() -> None:
    model = Scripted()
    result = Agent(store(), model).ask("Does bonjour_delay need a restart?", v("17.2"))
    assert isinstance(result, Abstention)
    assert result.reason is Reason.UNKNOWN_SUBJECT
    assert "bonjour_delay" in result.detail
    assert model.calls == []


def test_known_names_and_plain_words_are_not_unknown() -> None:
    lexicon = Lexicon(store())
    assert lexicon.unknown_names("Is wal_keep_size or undefined_table relevant here?") == []
    assert lexicon.unknown_names("pg_stat_activity and WAL_KEEP_SIZE") == ["pg_stat_activity"]


def test_unscoped_query_is_repaired() -> None:
    unscoped = """SELECT ?value ?source WHERE {
      ?p dcterms:identifier "wal_keep_segments" .
      ?st pgd:about ?p ; pgd:aspect pgd:exists ; pgd:value ?value ;
          prov:wasDerivedFrom/pgd:permalink ?source }"""
    model = Scripted(
        {"sparql": unscoped},
        {"sparql": exists_query("19.0")},
        {"answer": "No.", "citations": [1]},
    )
    result = Agent(store(), model).ask("Is wal_keep_segments available?", v("19.0"))
    assert isinstance(result, Answer)
    assert [s.outcome for s in result.steps] == ["unscoped", "rows"]
    assert "version 19.0" in model.calls[1][-1].content
    assert result.rows[0]["value"] == "false"


def test_bound_subjects_show_what_they_matched() -> None:
    model = Scripted({"sparql": exists_query("18.7")}, {"answer": "x", "citations": [1]})
    Agent(store(), model).ask("What code is undefined_table?", v("18.7"))
    assert "42P01 (sqlstate, matched from 'undefined_table')" in model.calls[0][1].content


def test_answer_glossary_describes_queried_aspects() -> None:
    model = Scripted({"sparql": exists_query("19.0")}, {"answer": "No.", "citations": [1]})
    Agent(store(), model).ask("Is wal_keep_segments available?", v("19.0"))
    assert "pgd:exists: Whether the subject is defined in the release" in model.calls[1][1].content


def test_unsourced_query_is_repaired() -> None:
    o = v("19.0").ordinal
    unsourced = f"""SELECT ?value WHERE {{
      ?p dcterms:identifier "wal_keep_segments" .
      ?st pgd:about ?p ; pgd:aspect pgd:exists ; pgd:value ?value ;
          pgd:firstOrdinal ?f ; pgd:lastOrdinal ?l .
      FILTER (?f <= {o} && {o} <= ?l) }}"""
    model = Scripted(
        {"sparql": unsourced},
        {"sparql": exists_query("19.0")},
        {"answer": "No.", "citations": [1]},
    )
    result = Agent(store(), model).ask("Is wal_keep_segments available?", v("19.0"))
    assert isinstance(result, Answer)
    assert [s.outcome for s in result.steps] == ["unsourced", "rows"]
    assert "No row carries a source permalink" in model.calls[1][-1].content


def test_answer_prompt_says_false_facts_are_answers() -> None:
    from pgdoctor.agent import prompts

    assert "pgd:exists false" in prompts.ANSWER_SYSTEM
    assert "Can I set X in V?" in prompts.QUERY_SYSTEM


def test_answer_prompt_says_version_filtered_rows_hold_at_the_version() -> None:
    query = """SELECT ?c ?source WHERE { ?p dcterms:identifier "wal_keep_size" .
      ?st pgd:about ?p ; pgd:aspect pgd:context ; pgd:value ?c ; pgd:firstOrdinal ?f ;
          pgd:lastOrdinal ?l ; prov:wasDerivedFrom/pgd:permalink ?source .
      FILTER (?f <= 1800007 && 1800007 <= ?l) }"""
    model = Scripted({"sparql": query}, {"answer": "Reload.", "citations": [1]})
    Agent(store(), model).ask("Does wal_keep_size need a restart?", v("18.7"))
    assert "every row above is true at 18.7" in model.calls[1][1].content
    plain = query.replace("FILTER (?f <= 1800007 && 1800007 <= ?l)", "")
    unfiltered = Scripted({"sparql": plain}, {"answer": "x", "citations": [1]})
    Agent(store(), unfiltered).ask("Does wal_keep_size need a restart?", v("18.7"))
    assert "every row above is true" not in unfiltered.calls[-1][1].content


def test_misplaced_order_by_gets_a_specific_hint() -> None:
    hint = _syntax_hint("Expected SelectQuery, found 'ORDER'  (at char 70)")
    assert "after the closing brace of the WHERE block" in hint
    assert _syntax_hint("Expected SelectQuery, found 'FILTER'") == ""


def test_note_text_without_its_permalink_is_repaired() -> None:
    assert _reads_notes("SELECT ?t WHERE { ?e a pgd:ReleaseNoteEntry ; pgd:text ?t }")
    assert not _reads_notes(EXISTS_QUERY)
    note = "https://github.com/postgres/postgres/blob/REL_13_23/doc/src/sgml/release-13.sgml#L1"
    assert _cites_notes([{"text": "Rename ...", "noteSource": note}])
    assert not _cites_notes([{"text": "Rename ...", "source": "https://github.com/x/guc.c"}])


UNBOUND_FILTER = """SELECT ?from ?source WHERE { ?p dcterms:identifier "data_sync_retry" .
  ?st pgd:about ?p ; pgd:aspect pgd:exists ; pgd:value ?e ;
      pgd:firstObserved/pgd:version ?from ; prov:wasDerivedFrom/pgd:permalink ?source .
  FILTER (?f <= 1100022 && 1100022 <= ?l) }"""


def test_guard_warns_on_filters_that_fail_on_every_row() -> None:
    unbound = guard(UNBOUND_FILTER).warnings
    assert any("?f, which no pattern binds" in w for w in unbound)
    as_string = guard(UNBOUND_FILTER.replace("?f <= 1100022 && 1100022 <= ?l", "?from <= 1100022"))
    assert any("version string" in w for w in as_string.warnings)
    fixed = UNBOUND_FILTER.replace(
        "pgd:value ?e ;", "pgd:value ?e ; pgd:firstOrdinal ?f ; pgd:lastOrdinal ?l ;"
    )
    assert guard(fixed).warnings == ()
    assigned = (
        "SELECT ?x WHERE { VALUES ?v { 1 } BIND(?v AS ?w) ?s ?p ?x FILTER(?w > 0 && ?v > 0) }"
    )
    assert guard(assigned).warnings == ()


def test_lexicon_binds_old_names_to_the_parameter_they_set() -> None:
    from support import built

    lexicon = Lexicon(GraphStore.from_ntriples([built().serialize(format="nt", encoding="utf-8")]))
    question = "My old configuration sets sort_mem. What does PostgreSQL 9.6.24 do with it?"
    (bound,) = lexicon.bind(question)
    assert (bound.identifier, bound.via) == ("work_mem", "sort_mem, an old name")
    assert lexicon.unknown_names(question) == []
