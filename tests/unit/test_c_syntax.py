import pytest

from pgdoctor.sources.c_syntax import (
    CSyntaxError,
    Group,
    Token,
    conditions_by_line,
    enclosing_conditions,
    evaluate_condition,
    macros_in,
    parse_initializer,
    render,
    tokenize,
    unescape,
)


def texts(source: str) -> list[str]:
    return [t.text for t in tokenize(source)]


def test_tokenize_skips_comments_and_tracks_lines() -> None:
    tokens = tokenize('a /* x\ny */ b // z\n"s"', first_line=10)
    assert [(t.kind, t.text, t.line) for t in tokens] == [
        ("ident", "a", 10),
        ("ident", "b", 11),
        ("str", "s", 12),
    ]


def test_tokenize_literals_and_operators() -> None:
    assert texts(r"""x->y || 'c' 1.5e3 0x1F 10L "a\"b" """) == [
        "x", "->", "y", "||", "'c'", "1.5e3", "0x1F", "10L", 'a"b',
    ]  # fmt: skip


def test_tokenize_rejects_stray_characters() -> None:
    with pytest.raises(CSyntaxError, match="line 2"):
        tokenize("a\n@")


def test_unescape() -> None:
    assert unescape(r"tab\there \"q\" back\\slash \'") == 'tab\there "q" back\\slash \''


def test_conditions_by_line() -> None:
    lines = [
        "a",
        "#ifdef X",
        "b",
        "#elif defined(Y)",
        "c",
        "#else /* neither */",
        "d",
        "#endif",
        "#define LONG \\",
        "   continued",
        "e",
    ]
    out = conditions_by_line(lines)
    assert out[0] == ()
    assert out[2] == ("defined(X)",)
    assert out[4] == ("!(defined(X)) && (defined(Y))",)
    assert out[6] == ("!(defined(X)) && !(!(defined(X)) && (defined(Y)))",)
    assert out[1] is None
    assert out[8] is None
    assert out[9] is None
    assert out[10] == ()


def test_conditions_nest() -> None:
    out = conditions_by_line(["#ifndef A", "#if B", "x", "#endif", "#endif"])
    assert out[2] == ("!defined(A)", "B")


@pytest.mark.parametrize("lines", [["#endif"], ["#else"], ["#if A", "x"]])
def test_unbalanced_conditionals(lines: list[str]) -> None:
    with pytest.raises(CSyntaxError):
        conditions_by_line(lines)


@pytest.mark.parametrize(
    ("condition", "defined", "expected"),
    [
        ("defined(A)", {"A"}, True),
        ("defined A", set(), False),
        ("!defined(A) && B", {"B"}, True),
        ("defined(A) || defined(B)", {"B"}, True),
        ("!(A || B)", set(), True),
        ("0", set(), False),
        ("1", set(), True),
    ],
)
def test_evaluate_condition(condition: str, defined: set[str], expected: bool) -> None:
    assert evaluate_condition(condition, defined) is expected


@pytest.mark.parametrize("condition", ["A &&", "(A", "A B", "defined("])
def test_evaluate_condition_rejects_malformed(condition: str) -> None:
    with pytest.raises(CSyntaxError):
        evaluate_condition(condition, set())


def test_macros_in() -> None:
    assert macros_in(["defined(A) && !defined(B)", "C"]) == {"A", "B", "C"}


def test_parse_initializer_nesting_and_parentheses() -> None:
    tokens = tokenize('{ {"n", X}, &v, Min(a, b), -1, }')
    group, end = parse_initializer(tokens, 0)
    assert end == len(tokens)
    assert len(group.fields) == 4
    inner = group.fields[0][0]
    assert isinstance(inner, Group)
    assert [render(f) for f in inner.fields] == ['"n"', "X"]
    assert [render(f) for f in group.fields[1:]] == ["& v", "Min ( a , b )", "-1"]


def test_parse_initializer_unterminated() -> None:
    with pytest.raises(CSyntaxError, match="unterminated"):
        parse_initializer(tokenize("{ a, { b }"), 0)


def test_render_merges_adjacent_strings_and_quotes() -> None:
    items: list[Token | Group] = list(tokenize('"a" "b\\"c"'))
    assert render(items) == '"ab\\"c"'


@pytest.mark.parametrize(
    ("source", "expected"),
    [("-1", "-1"), ("64 * 1024", "64 * 1024"), ("x - 1", "x - 1"), ("(-1)", "( -1 )")],
)
def test_render_unary_signs(source: str, expected: str) -> None:
    assert render(tokenize(source)) == expected


def test_enclosing_conditions_cover_directive_lines() -> None:
    lines = [
        "#ifdef USE_PREFETCH",
        "#define DEFAULT_IO 1",
        "#else",
        "#define DEFAULT_IO 0",
        "#endif",
        "#define OTHER 2",
    ]
    assert enclosing_conditions(lines) == [
        (),
        ("defined(USE_PREFETCH)",),
        (),
        ("!(defined(USE_PREFETCH))",),
        (),
        (),
    ]
