"""The lexer, the parser and the embedding of expressions of the restricted CEL profile.

The expression cases of the pinned specification (``cases/``, copied unchanged from the release)
that expect a syntax error are checked here by their code; the rest of the module pins the
grammar, the spans, the limits and the corrected mistakes down one by one.
"""

from collections.abc import Callable
from pathlib import Path

import pytest

from processgrid.core._json import JsonValue
from processgrid.core.cel.ast import (
    Binary,
    Call,
    Conditional,
    Expr,
    Ident,
    Index,
    ListLit,
    Literal,
    MapLit,
    Select,
    Unary,
    depth,
    parts,
    quote,
    unparse,
)
from processgrid.core.cel.lexer import Lexer, Token
from processgrid.core.cel.parser import MAX_DEPTH, MAX_LENGTH, parse
from processgrid.core.cel.problems import Problem, SyntaxProblem, edit, syntax
from processgrid.core.cel.templates import Form, Reading, Template, Text, Whole, read
from processgrid.core.diagnostics import ABSENT, Replacement, Span
from processgrid.core.documents import Parsed, read_document


def plain(value: object) -> str | None:
    """Return the test id of a string in printable ASCII without backslashes.

    Pytest escapes other characters in an id, and an escaped id does not select its test again.
    """
    if not isinstance(value, str):
        return None
    return "".join(
        char if " " <= char <= "~" and char != "\\" else f"<{ord(char):x}>" for char in value
    )


CASES = Path(__file__).parent / "cases"
SYNTAX_CODES = frozenset(
    {f"PGX00{n}" for n in range(1, 10)}
    | {"PGX101", "PGX102", "PGX103", "PGX106", "PGX107", "PGX109", "PGX110", "PGX116", "PGX118"}
)


def load(path: Path) -> dict[str, JsonValue]:
    reading = read_document(path.read_bytes())
    assert isinstance(reading, Parsed)
    assert isinstance(reading.value, dict)
    return reading.value


def syntax_cases() -> list[Path]:
    found: list[Path] = []
    for path in sorted(CASES.glob("*.yaml")):
        expect = load(path)["expect"]
        assert isinstance(expect, dict)
        if expect.get("code") in SYNTAX_CODES:
            found.append(path)
    return found


def as_form(value: JsonValue) -> Form:
    forms: tuple[Form, ...] = ("expression", "manifest-string", "member")
    for form in forms:
        if value == form:
            return form
    raise AssertionError(f"not a form: {value!r}")


def problems(text: str, form: Form = "expression") -> list[Problem]:
    return list(read(text, form).problems)


def codes(text: str, form: Form = "expression") -> list[str]:
    return [problem.code for problem in problems(text, form)]


def error(text: str) -> Problem:
    with pytest.raises(SyntaxProblem) as raised:
        parse(text)
    return raised.value.problem


def tree(text: str) -> Expr:
    parsed = parse(text)
    assert parsed.mistakes == ()
    return parsed.expr


# --- The cases of the specification --------------------------------------------------------------


def test_the_cases_with_a_syntax_error_are_found() -> None:
    assert len(syntax_cases()) == 34


@pytest.mark.parametrize("path", syntax_cases(), ids=lambda path: path.stem)
def test_a_case_with_a_syntax_error_gets_its_code(path: Path) -> None:
    case = load(path)
    given, expect = case["given"], case["expect"]
    assert isinstance(given, dict)
    assert isinstance(expect, dict)
    text, form = given["expression"], given.get("form", "expression")
    assert isinstance(text, str)
    reading = read(text, as_form(form))
    assert expect["code"] in [problem.code for problem in reading.problems]
    if expect["code"] not in {"PGX101", "PGX102", "PGX106", "PGX109", "PGX110", "PGX116"}:
        assert reading.shape is None


# --- Tokens --------------------------------------------------------------------------------------


def tokens(text: str) -> list[Token]:
    lexer = Lexer(text, 0, len(text))
    found = [lexer.next()]
    # Bounded: a lexer that never gives the end token fails here instead of running out of memory.
    for _ in text:
        if found[-1].kind == "end":
            break
        found.append(lexer.next())
    assert found[-1] == Token("end", "", len(text), len(text))
    return found


def lexed(text: str) -> list[tuple[str, str]]:
    return [(token.kind, token.text) for token in tokens(text)]


def lex_error(text: str) -> Problem:
    with pytest.raises(SyntaxProblem) as raised:
        tokens(text)
    return raised.value.problem


def test_whitespace_separates_tokens_and_is_otherwise_ignored() -> None:
    assert lexed(" \t\r\na\n+ b ") == [("ident", "a"), ("op", "+"), ("ident", "b"), ("end", "")]
    assert [token.span for token in tokens(" a +b")] == [
        Span(1, 2),
        Span(3, 4),
        Span(4, 5),
        Span(5, 5),
    ]


def test_the_lexer_reads_only_its_part_of_the_text() -> None:
    lexer = Lexer("xx a + b yy", 3, 8)
    assert [lexer.next().text for _ in range(4)] == ["a", "+", "b", ""]
    assert lexer.next().span == Span(8, 8)


def test_other_whitespace_is_an_unexpected_character() -> None:
    problem = lex_error("a\u00a0b")
    assert (problem.code, problem.span, problem.actual) == ("PGX001", Span(1, 2), "\u00a0")
    assert problem.message == "Unexpected character '\u00a0'."
    assert lex_error("a\fb").code == "PGX001"


@pytest.mark.parametrize(
    "text",
    [
        "===",
        "!==",
        "==",
        "!=",
        "<=",
        ">=",
        "&&",
        "||",
        "=>",
        "??",
        "?.",
        "<",
        ">",
        "!",
        "+",
        "-",
        "*",
        "/",
        "%",
        "?",
        ":",
        ".",
        ",",
        "(",
        ")",
        "[",
        "]",
        "{",
        "}",
        "=",
        "&",
        "|",
        "`",
    ],
    ids=plain,
)
def test_each_operator_is_one_token(text: str) -> None:
    assert lexed(text) == [("op", text), ("end", "")]


def test_the_longest_operator_is_read() -> None:
    assert lexed("a===b") == [("ident", "a"), ("op", "==="), ("ident", "b"), ("end", "")]
    assert lexed("<==") == [("op", "<="), ("op", "="), ("end", "")]
    assert lexed("!!") == [("op", "!"), ("op", "!"), ("end", "")]


def test_a_question_mark_before_a_number_is_not_optional_chaining() -> None:
    assert lexed("a?.5:1") == [
        ("ident", "a"),
        ("op", "?"),
        ("double", ".5"),
        ("op", ":"),
        ("int", "1"),
        ("end", ""),
    ]
    assert lexed("a?.b")[1] == ("op", "?.")


@pytest.mark.parametrize("word", ["true", "false", "null", "in"], ids=plain)
def test_keywords_are_operator_tokens(word: str) -> None:
    assert lexed(word) == [("op", word), ("end", "")]


@pytest.mark.parametrize(
    "word",
    [
        "as",
        "break",
        "const",
        "continue",
        "else",
        "for",
        "function",
        "if",
        "import",
        "let",
        "loop",
        "package",
        "namespace",
        "return",
        "var",
        "void",
        "while",
    ],
    ids=plain,
)
def test_reserved_words_are_their_own_kind(word: str) -> None:
    assert lexed(word) == [("reserved", word), ("end", "")]
    assert lexed(word + "s")[0] == ("ident", word + "s")


def test_identifiers() -> None:
    assert lexed("_a1 Z_9 inx") == [
        ("ident", "_a1"),
        ("ident", "Z_9"),
        ("ident", "inx"),
        ("end", ""),
    ]
    assert lex_error("é").code == "PGX001"


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        ("0", "int", 0),
        ("007", "int", 7),
        ("123", "int", 123),
        ("1.5", "double", 1.5),
        (".5", "double", 0.5),
        ("0.25e2", "double", 25.0),
        ("1e3", "double", 1000.0),
        ("1E+3", "double", 1000.0),
        ("25e-1", "double", 2.5),
        ("9223372036854775808", "int", 2**63),
    ],
    ids=plain,
)
def test_numbers(text: str, kind: str, value: float) -> None:
    token = tokens(text)[0]
    assert (token.kind, token.text, token.value) == (kind, text, value)
    assert isinstance(token.value, int if kind == "int" else float)


def test_a_number_ends_where_its_grammar_ends() -> None:
    assert lexed("1.e") == [("int", "1"), ("op", "."), ("ident", "e"), ("end", "")]
    assert lexed("1e") == [("int", "1"), ("ident", "e"), ("end", "")]
    assert lexed("1.5.a") == [("double", "1.5"), ("op", "."), ("ident", "a"), ("end", "")]
    assert lexed("2x") == [("int", "2"), ("ident", "x"), ("end", "")]


def test_a_double_beyond_the_range_of_double_is_refused() -> None:
    problem = lex_error("x + 1e400")
    assert (problem.code, problem.span, problem.actual) == ("PGX001", Span(4, 9), "1e400")
    assert problem.message == "The double literal 1e400 is outside the range of double."
    assert tokens("1e308")[0].value == 1e308


@pytest.mark.parametrize(
    ("text", "span", "actual"),
    [
        ("0x1F", Span(0, 4), "0x1F"),
        ("0X", Span(0, 2), "0X"),
        ("a + 0xff", Span(4, 8), "0xff"),
    ],
    ids=plain,
)
def test_hexadecimal_literals_are_removed(text: str, span: Span, actual: str) -> None:
    problem = lex_error(text)
    assert (problem.code, problem.span, problem.actual) == ("PGX006", span, actual)
    assert problem.message.startswith("Hexadecimal integer literals do not exist")


@pytest.mark.parametrize(("text", "span"), [("1u", Span(0, 2)), ("x+12U", Span(2, 5))], ids=plain)
def test_unsigned_literals_are_removed(text: str, span: Span) -> None:
    problem = lex_error(text)
    assert (problem.code, problem.span) == ("PGX006", span)
    assert problem.actual == text[span.start : span.end]
    assert problem.message.startswith("Unsigned integers do not exist")


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("'abc'", "abc"),
        ('"abc"', "abc"),
        ("''", ""),
        ("'a\"b'", 'a"b'),
        ('"a\'b"', "a'b"),
        (r"'\\ \' \" \n \r \t'", "\\ ' \" \n \r \t"),
        (r"'é€'", "é€"),
        (r"r'\d+\n'", r"\d+\n"),
        (r'R"\x"', r"\x"),
        ("'é😀'", "é😀"),
    ],
    ids=plain,
)
def test_strings(text: str, value: str) -> None:
    token = tokens(text)[0]
    assert (token.kind, token.text, token.value) == ("string", text, value)
    assert tokens(text)[1].kind == "end"


def test_a_raw_string_ends_at_its_quote_even_after_a_backslash() -> None:
    assert lexed(r"r'\'") == [("string", r"r'\'"), ("end", "")]


def test_a_name_ending_in_r_before_a_quote_is_a_name() -> None:
    assert lexed("rr'x'") == [("ident", "rr"), ("string", "'x'"), ("end", "")]
    assert lexed("br") == [("ident", "br"), ("end", "")]


@pytest.mark.parametrize(
    ("text", "span"),
    [("'open", Span(0, 5)), ("'a\nb'", Span(0, 2)), ('x + "a\rb"', Span(4, 6)), ("r'", Span(0, 2))],
    ids=plain,
)
def test_an_unterminated_string(text: str, span: Span) -> None:
    problem = lex_error(text)
    assert (problem.code, problem.span) == ("PGX002", span)
    assert problem.message.startswith("The string literal is not terminated; close it with ")


def test_the_quote_that_closes_a_string_is_named() -> None:
    assert lex_error("'a").message.endswith("close it with '.")
    assert lex_error('"a').message.endswith('close it with ".')


def test_a_string_ends_at_the_end_of_the_part_read() -> None:
    lexer = Lexer("'abc'", 0, 3)
    with pytest.raises(SyntaxProblem) as raised:
        lexer.next()
    assert raised.value.problem.span == Span(0, 3)


@pytest.mark.parametrize(
    ("text", "span", "actual"),
    [
        (r"'\x41'", Span(1, 3), r"\x"),
        (r"'\a'", Span(1, 3), r"\a"),
        (r"'\`'", Span(1, 3), r"\`"),
        (r"'\U0001F600'", Span(1, 3), r"\U"),
        (r"'\0'", Span(1, 3), r"\0"),
        (r"'\u12'", Span(1, 3), r"\u"),
        (r"'\u12g4'", Span(1, 3), r"\u"),
    ],
    ids=plain,
)
def test_an_escape_that_is_not_allowed(text: str, span: Span, actual: str) -> None:
    problem = lex_error(text)
    assert (problem.code, problem.span, problem.actual) == ("PGX008", span, actual)
    assert problem.message.startswith(f"The escape {actual} is not allowed")


def test_a_backslash_at_the_end_is_an_escape_not_allowed() -> None:
    lexer = Lexer("'a\\", 0, 3)
    with pytest.raises(SyntaxProblem) as raised:
        lexer.next()
    assert (raised.value.problem.code, raised.value.problem.actual) == ("PGX008", "\\")


@pytest.mark.parametrize("digits", ["d800", "DBFF", "dc00", "dfff"], ids=plain)
def test_a_surrogate_escape_is_not_allowed(digits: str) -> None:
    problem = lex_error(f"'\\u{digits}'")
    assert (problem.code, problem.span, problem.actual) == ("PGX008", Span(1, 7), f"\\u{digits}")
    assert "surrogate" in problem.message


@pytest.mark.parametrize("digits", ["d7ff", "e000", "0000", "ffff"], ids=plain)
def test_escapes_next_to_the_surrogates_are_allowed(digits: str) -> None:
    assert tokens(f"'\\u{digits}'")[0].value == chr(int(digits, 16))


@pytest.mark.parametrize(
    ("text", "span", "actual"),
    [
        ("b'x'", Span(0, 1), "b"),
        ('B"x"', Span(0, 1), "B"),
        ("br'x'", Span(0, 1), "b"),
        ("rb'x'", Span(0, 2), "rb"),
        ("Rb'x'", Span(0, 2), "Rb"),
    ],
    ids=plain,
)
def test_byte_strings_are_removed(text: str, span: Span, actual: str) -> None:
    problem = lex_error(text)
    assert (problem.code, problem.span, problem.actual) == ("PGX006", span, actual)
    assert problem.message.startswith("Byte strings do not exist")


@pytest.mark.parametrize(
    ("text", "span"),
    [("'''a'''", Span(0, 3)), ('x+"""a"""', Span(2, 5)), ("r'''a'''", Span(0, 4))],
    ids=plain,
)
def test_triple_quoted_strings_are_removed(text: str, span: Span) -> None:
    problem = lex_error(text)
    assert (problem.code, problem.span) == ("PGX006", span)
    assert problem.actual == text[span.end - 3 : span.end]


def test_comments_are_removed() -> None:
    problem = lex_error("a // b")
    assert (problem.code, problem.span, problem.actual) == ("PGX006", Span(2, 6), "//")
    assert lexed("a / / b")[1:3] == [("op", "/"), ("op", "/")]


def test_a_token_names_itself() -> None:
    assert tokens("ab")[0].describe() == "'ab'"
    assert tokens("")[0].describe() == "the end of the expression"


# --- The grammar ---------------------------------------------------------------------------------


def test_literals() -> None:
    assert tree("1") == Literal("int", 1)
    assert tree("1.0") == Literal("double", 1.0)
    assert tree("'a'") == Literal("string", "a")
    assert tree("true") == Literal("bool", value=True)
    assert tree("false") == Literal("bool", value=False)
    assert tree("null") == Literal("null", None)
    assert tree("1") != Literal("double", 1.0)
    assert tree("1") != Literal("bool", value=True)


def test_precedence_from_the_tightest() -> None:
    assert tree("a || b && c == d + e * -f.g") == Binary(
        "||",
        Ident("a"),
        Binary(
            "&&",
            Ident("b"),
            Binary(
                "==",
                Ident("c"),
                Binary(
                    "+", Ident("d"), Binary("*", Ident("e"), Unary("-", Select(Ident("f"), "g")))
                ),
            ),
        ),
    )


@pytest.mark.parametrize("op", ["||", "&&", "+", "-", "*", "/", "%", "??"], ids=plain)
def test_binary_operators_associate_to_the_left(op: str) -> None:
    assert tree(f"a {op} b {op} c") == Binary(op, Binary(op, Ident("a"), Ident("b")), Ident("c"))  # type: ignore[arg-type]  # each is a BinaryOp


@pytest.mark.parametrize("op", ["==", "!=", "<", "<=", ">", ">=", "in"], ids=plain)
def test_each_relation(op: str) -> None:
    assert tree(f"a {op} b") == Binary(op, Ident("a"), Ident("b"))  # type: ignore[arg-type]  # each is a BinaryOp


def test_the_relations_are_looser_than_addition_and_tighter_than_and() -> None:
    assert tree("a + b < c && d") == Binary(
        "&&", Binary("<", Binary("+", Ident("a"), Ident("b")), Ident("c")), Ident("d")
    )
    assert tree("a in b || c") == Binary("||", Binary("in", Ident("a"), Ident("b")), Ident("c"))


def test_multiplication_operators_share_a_level() -> None:
    assert tree("a % b * c / d") == Binary(
        "/", Binary("*", Binary("%", Ident("a"), Ident("b")), Ident("c")), Ident("d")
    )
    assert tree("a - b + c") == Binary("+", Binary("-", Ident("a"), Ident("b")), Ident("c"))


def test_coalescing_is_the_loosest_binary_operator() -> None:
    assert tree("a || b ?? c") == Binary("??", Binary("||", Ident("a"), Ident("b")), Ident("c"))


def test_the_conditional_associates_to_the_right() -> None:
    assert tree("a ? b : c ? d : e") == Conditional(
        Ident("a"), Ident("b"), Conditional(Ident("c"), Ident("d"), Ident("e"))
    )
    assert tree("a || b ? c || d : e") == Conditional(
        Binary("||", Ident("a"), Ident("b")), Binary("||", Ident("c"), Ident("d")), Ident("e")
    )


def test_the_then_branch_is_not_a_conditional_without_parentheses() -> None:
    assert error("a ? b ? c : d : e").code == "PGX001"
    assert tree("a ? (b ? c : d) : e") == Conditional(
        Ident("a"), Conditional(Ident("b"), Ident("c"), Ident("d")), Ident("e")
    )


def test_unary_operators_repeat_and_apply_to_a_member() -> None:
    assert tree("!!a.b") == Unary("!", Unary("!", Select(Ident("a"), "b")))
    assert tree("--3") == Unary("-", Unary("-", Literal("int", 3)))
    assert error("!-a").code == "PGX001"
    assert error("-!a").code == "PGX001"


def test_members_selections_indexes_and_calls() -> None:
    assert tree("a.b[c].d(e, f)[0]") == Index(
        Call("d", (Ident("e"), Ident("f")), Index(Select(Ident("a"), "b"), Ident("c"))),
        Literal("int", 0),
    )
    assert tree("f()") == Call("f", ())
    assert tree("a.f()") == Call("f", (), Ident("a"))
    assert tree("(a).b") == Select(Ident("a"), "b")
    assert tree("'s'.size()") == Call("size", (), Literal("string", "s"))
    assert tree("a.if") == Select(Ident("a"), "if")
    assert tree("a.while()") == Call("while", (), Ident("a"))


def test_literals_of_lists_and_maps() -> None:
    assert tree("[]") == ListLit(())
    assert tree("[1, 2,]") == ListLit((Literal("int", 1), Literal("int", 2)))
    assert tree("{}") == MapLit(())
    assert tree("{'a': 1, b: c,}") == MapLit(
        ((Literal("string", "a"), Literal("int", 1)), (Ident("b"), Ident("c")))
    )
    assert error("[,]").code == "PGX001"
    assert error("[1 2]").code == "PGX001"
    assert error("{'a' 1}").code == "PGX001"
    assert error("{'a': 1 'b': 2}").code == "PGX001"


def test_a_key_given_twice_in_a_map_literal() -> None:
    problem = error("{'a': 1, \"a\": 2}")
    assert (problem.code, problem.span, problem.actual) == ("PGX001", Span(9, 12), '"a"')
    assert problem.message == 'The key "a" is given twice in the map literal.'
    assert tree("{'a': 1, a: 2}") == MapLit(
        ((Literal("string", "a"), Literal("int", 1)), (Ident("a"), Literal("int", 2)))
    )


def test_parentheses_are_not_nodes() -> None:
    assert tree("((((7))))") == Literal("int", 7)
    assert tree("((a).b + (c))") == Binary("+", Select(Ident("a"), "b"), Ident("c"))
    assert tree("((a) ? b : c)") == Conditional(Ident("a"), Ident("b"), Ident("c"))
    assert tree("((-(a)))") == Unary("-", Ident("a"))


def test_a_long_run_of_parentheses_is_read() -> None:
    run = 2000
    assert tree("(" * run + "x" + ")" * run) == Ident("x")
    assert tree("(" * run + "(x).y + 1" + ")" * run) == Binary(
        "+", Select(Ident("x"), "y"), Literal("int", 1)
    )


def test_parentheses_that_are_not_closed() -> None:
    assert error("((a)").code == "PGX003"
    assert error("((a) b)").code == "PGX001"


def test_spans_of_nodes() -> None:
    expr = parse("  a.bc[ 1 ] + f( x )  ? -y : [z]").expr
    assert isinstance(expr, Conditional)
    assert expr.span == Span(2, 32)
    condition = expr.condition
    assert isinstance(condition, Binary)
    assert (condition.span, condition.op_span) == (Span(2, 20), Span(12, 13))
    index = condition.left
    assert isinstance(index, Index)
    assert index.span == Span(2, 11)
    select = index.operand
    assert isinstance(select, Select)
    assert (select.span, select.name_span) == (Span(2, 6), Span(4, 6))
    call = condition.right
    assert isinstance(call, Call)
    assert (call.span, call.name_span) == (Span(14, 20), Span(14, 15))
    assert expr.then.span == Span(24, 26)
    assert expr.otherwise.span == Span(29, 32)
    method = parse("a .m(1)").expr
    assert isinstance(method, Call)
    assert (method.span, method.name_span) == (Span(0, 7), Span(3, 4))
    assert parse("(a)").expr.span == Span(1, 2)
    assert parse("{}").expr.span == Span(0, 2)
    assert parse("!a").expr.span == Span(0, 2)


@pytest.mark.parametrize(
    ("text", "code", "span"),
    [
        ("", "PGX003", Span(0, 0)),
        ("(1 + 2", "PGX003", Span(6, 6)),
        ("a ? 1", "PGX003", Span(5, 5)),
        ("a.", "PGX003", Span(2, 2)),
        ("f(1,", "PGX003", Span(4, 4)),
        ("a[1", "PGX003", Span(3, 3)),
        ("1 2", "PGX001", Span(2, 3)),
        ("a ? 1 2", "PGX001", Span(6, 7)),
        ("a.1", "PGX001", Span(1, 3)),
        ("a.+", "PGX001", Span(2, 3)),
        ("a.(b)", "PGX001", Span(2, 3)),
        (")", "PGX001", Span(0, 1)),
        ("a +", "PGX003", Span(3, 3)),
        ("* a", "PGX001", Span(0, 1)),
        ("f(a)(b)", "PGX001", Span(4, 5)),
        ("a}", "PGX001", Span(1, 2)),
    ],
    ids=plain,
)
def test_unexpected_tokens(text: str, code: str, span: Span) -> None:
    problem = error(text)
    assert (problem.code, problem.span) == (code, span)


def test_what_an_unexpected_token_names() -> None:
    problem = error("(1 2")
    assert problem.message == "Unexpected '2'; expected ')'."
    assert (problem.expected, problem.actual) == (["')'"], "2")
    end = error("(1")
    assert end.message == "The expression ends where ')' is required."
    assert (end.expected, end.actual) == (["')'"], ABSENT)
    assert error("1 2").expected == ["an operator", "the end of the expression"]
    assert error("1 2").message == (
        "Unexpected '2'; expected an operator or the end of the expression."
    )
    assert error("a.+").expected == ["a field name"]
    assert error("").expected == ["an operand"]


def test_reserved_words_and_keywords_as_names() -> None:
    problem = error("if")
    assert (problem.code, problem.span, problem.actual) == ("PGX004", Span(0, 2), "if")
    assert problem.message == "'if' is a reserved word and cannot be a name."
    for keyword in ("true", "false", "null", "in"):
        problem = error(f"input.{keyword}")
        assert (problem.code, problem.span, problem.actual) == (
            "PGX004",
            Span(6, 6 + len(keyword)),
            keyword,
        )
        assert problem.message == (
            f"'{keyword}' is a keyword and cannot be a field name; read the field with an index, "
            f"['{keyword}']."
        )
    assert error("a + while").code == "PGX004"


def test_names_with_a_leading_dot() -> None:
    problem = error(".input")
    assert (problem.code, problem.span, problem.actual) == ("PGX006", Span(0, 6), ".input")
    assert error(". if").actual == ".if"
    assert error(".(a)").code == "PGX001"


def test_message_construction() -> None:
    problem = error("google.type.Money{units: 1}")
    assert (problem.code, problem.span, problem.actual) == (
        "PGX006",
        Span(0, 18),
        "google.type.Money{",
    )
    assert problem.message.startswith("Message construction does not exist")
    assert error("f(){}").code == "PGX001"
    assert error("a[0]{}").code == "PGX001"


def test_optional_field_selection() -> None:
    problem = error("a.?b + 1")
    assert (problem.code, problem.span, problem.actual) == ("PGX006", Span(1, 3), ".?")
    assert problem.message == (
        "Optional field selection '.?' does not exist in this profile; test presence with has()."
    )
    assert (error("a . ??b").code, error("a . ??b").span) == ("PGX006", Span(2, 5))


@pytest.mark.parametrize(
    ("text", "accepted"),
    [
        ("9223372036854775807", True),
        ("9223372036854775808", False),
        ("-9223372036854775808", True),
        ("- 9223372036854775808", True),
        ("-9223372036854775809", False),
        ("-(9223372036854775808)", False),
        ("--9223372036854775808", True),
        ("1 - 9223372036854775808", False),
        ("!9223372036854775808", False),
    ],
    ids=plain,
)
def test_the_range_of_integer_literals(text: str, accepted: bool) -> None:
    if accepted:
        parse(text)
    else:
        problem = error(text)
        assert problem.code == "PGX009"
        assert problem.actual == problem.message.split()[3]
        assert problem.message.endswith("is outside the range of int.")


def test_the_smallest_int_is_the_negation_of_a_literal() -> None:
    assert tree("-9223372036854775808") == Unary("-", Literal("int", 2**63))
    assert tree("-1.5") == Unary("-", Literal("double", 1.5))


# --- Mistakes of other languages -----------------------------------------------------------------


def mistakes(text: str) -> list[Problem]:
    return list(parse(text).mistakes)


@pytest.mark.parametrize(
    ("text", "code", "op", "corrected", "message"),
    [
        (
            "input.status === 'open'",
            "PGX101",
            "==",
            "input.status == 'open'",
            "'===' is not an operator of CEL; equality is written '=='.",
        ),
        (
            "input.status !== 'open'",
            "PGX102",
            "!=",
            "input.status != 'open'",
            "'!==' is not an operator of CEL; inequality is written '!='.",
        ),
        (
            "input.status = 'open'",
            "PGX109",
            "==",
            "input.status == 'open'",
            "A single '=' is not a comparison; equality is written '=='.",
        ),
        (
            "input.vip and input.total > 100",
            "PGX110",
            "&&",
            "input.vip && input.total > 100",
            "'and' is not an operator of CEL; logical and is written '&&'.",
        ),
        (
            "input.vip or input.total > 100",
            "PGX110",
            "||",
            "input.vip || input.total > 100",
            "'or' is not an operator of CEL; logical or is written '||'.",
        ),
        (
            "input.vip & true",
            "PGX110",
            "&&",
            "input.vip && true",
            "'&' is not an operator of CEL; logical and is written '&&'.",
        ),
        (
            "input.vip | true",
            "PGX110",
            "||",
            "input.vip || true",
            "'|' is not an operator of CEL; logical or is written '||'.",
        ),
    ],
    ids=plain,
)
def test_a_wrong_operator_is_corrected(
    text: str, code: str, op: str, corrected: str, message: str
) -> None:
    parsed = parse(text)
    written = text.split()[1]
    assert parsed.mistakes == (
        Problem(
            code,
            Span(text.index(written), text.index(written) + len(written)),
            message,
            expected=op,
            actual=written,
            fix=f"Replace '{written}' with '{op}'.",
            replacement=corrected,
        ),
    )
    assert parsed.expr == parse(corrected).expr


def test_the_words_of_other_languages_have_their_precedence() -> None:
    assert parse("a or b and c").expr == tree("a || b && c")
    assert parse("a & b | c").expr == tree("a && b || c")
    assert parse("a = b and c").expr == tree("a == b && c")


def test_not_is_corrected() -> None:
    parsed = parse("not  input.vip || x")
    assert parsed.mistakes == (
        Problem(
            "PGX110",
            Span(0, 3),
            "'not' is not an operator of CEL; logical not is written '!'.",
            expected="!",
            actual="not",
            fix="Replace 'not' with '!'.",
            replacement="!input.vip || x",
        ),
    )
    assert parsed.expr == tree("!input.vip || x")
    assert parse("not (a)").expr == tree("!a")


@pytest.mark.parametrize(
    "operand", ["x", "1", "1.5", "'s'", "(a)", "[]", "{}", "!a", "true", "false", "null"], ids=plain
)
def test_not_before_an_operand_is_the_operator(operand: str) -> None:
    parsed = parse(f"not {operand}")
    assert [m.code for m in parsed.mistakes] == ["PGX110"]
    assert parsed.expr == tree(f"!{operand}")


@pytest.mark.parametrize("word", ["not", "typeof", "and", "or"], ids=plain)
def test_the_words_are_names_where_no_operand_follows(word: str) -> None:
    assert tree(f"{word}.x") == Select(Ident(word), "x")
    assert tree(word) == Ident(word)
    assert tree(f"f({word})") == Call("f", (Ident(word),))


def test_typeof_ends_parsing() -> None:
    problem = error("typeof input.code === 'string'")
    assert problem == Problem(
        "PGX118",
        Span(0, 6),
        "'typeof' does not exist in CEL; types are checked before the expression runs.",
        actual="typeof",
        fix="Remove the test: the checker already knows the type of input.code.",
    )


def test_a_comparison_with_undefined_is_left_to_the_checker() -> None:
    assert mistakes("input.note !== undefined") == []
    assert mistakes("input.note === undefined") == []
    assert [m.code for m in mistakes("input.note = undefined")] == ["PGX109"]
    assert [m.code for m in mistakes("undefined !== input.note")] == ["PGX102"]
    assert parse("input.note !== undefined").expr == tree("input.note != undefined")


def test_a_chained_relation_is_read_as_two() -> None:
    parsed = parse("0 < input.score < 10")
    assert parsed.mistakes == (
        Problem(
            "PGX116",
            Span(16, 17),
            "Comparisons do not chain; combine them with '&&'.",
            fix="Write 0 < input.score && input.score < 10.",
            replacement="0 < input.score && input.score < 10",
        ),
    )
    assert parsed.expr == tree("0 < input.score && input.score < 10")
    longer = parse("a == b != c in d")
    assert [m.code for m in longer.mistakes] == ["PGX116", "PGX116"]
    assert longer.expr == tree("(a == b && b != c) && c in d")


def test_a_relation_in_parentheses_does_not_chain() -> None:
    assert tree("(a < b) < c") == Binary("<", Binary("<", Ident("a"), Ident("b")), Ident("c"))
    assert tree("a < b && c < d") == Binary(
        "&&", Binary("<", Ident("a"), Ident("b")), Binary("<", Ident("c"), Ident("d"))
    )
    assert tree("a < b + c") == Binary("<", Ident("a"), Binary("+", Ident("b"), Ident("c")))


def test_the_fix_of_a_chain_inside_a_longer_expression() -> None:
    parsed = parse("x || 1 < a.b <= 3")
    assert parsed.mistakes[0].fix == "Write 1 < a.b && a.b <= 3."
    assert parsed.mistakes[0].replacement == "x || 1 < a.b && a.b <= 3"


def test_an_arrow_function_is_read_as_a_macro() -> None:
    parsed = parse("input.items.filter(i => i.qty > 1)")
    assert parsed.mistakes == (
        Problem(
            "PGX106",
            Span(21, 23),
            "Arrow functions do not exist in CEL; a macro takes the variable as its first "
            "argument.",
            actual="=>",
            fix="Write input.items.filter(i, i.qty > 1).",
            replacement="input.items.filter(i, i.qty > 1)",
        ),
    )
    assert parsed.expr == tree("input.items.filter(i, i.qty > 1)")
    nested = parse("x + f(i=>i, j  =>  j)")
    assert [m.code for m in nested.mistakes] == ["PGX106"]
    assert nested.mistakes[0].replacement == "x + f(i,i, j  =>  j)"
    assert nested.mistakes[0].fix == "Write f(i,i, j  =>  j)."
    assert nested.expr == tree("x + f(i, i, j, j)")


def test_an_arrow_outside_a_call_is_unexpected() -> None:
    assert error("i => i").code == "PGX001"


def test_optional_chaining_ends_parsing() -> None:
    problem = error("input.customer?.email")
    assert problem == Problem(
        "PGX103",
        Span(14, 16),
        "Optional chaining '?.' does not exist in CEL; test presence with has().",
        actual="?.",
        fix="Write has(input.customer) ? input.customer.email : <default>.",
    )
    assert error("a?.if").fix == "Write has(a) ? a.if : <default>."
    assert error("a?.(b)").fix == "Write has(a) ? a.<field> : <default>."


def test_a_backtick_ends_parsing() -> None:
    problem = error("`Order ${input.id}`")
    assert (problem.code, problem.span, problem.actual) == ("PGX107", Span(0, 1), "`")
    assert problem.message == "Backtick template literals do not exist in CEL."
    assert problem.fix is not None


# --- Limits --------------------------------------------------------------------------------------


def sum_of(count: int) -> str:
    return " + ".join(["1"] * count)


def test_the_limits_are_those_of_the_profile() -> None:
    assert (MAX_DEPTH, MAX_LENGTH) == (32, 4096)


def test_a_chain_at_the_depth_limit_is_accepted() -> None:
    assert depth(tree(sum_of(32))) == 32


def test_a_chain_over_the_depth_limit_is_rejected() -> None:
    problem = error(sum_of(33))
    assert (problem.code, problem.expected, problem.actual) == ("PGX005", 32, 33)
    assert problem.span == Span(0, len(sum_of(33)))
    assert problem.message == "The expression is nested 33 deep; at most 32 levels are allowed."


def test_a_very_long_chain_is_rejected_without_recursion() -> None:
    text = sum_of(2000)
    assert error(text).actual == 2000


NESTINGS: list[tuple[Callable[[int], str], int]] = [
    (lambda n: "[" * n + "1" + "]" * n, 31),
    (lambda n: "-(" * n + "1" + ")" * n, 31),
    (lambda n: "!" * n + "a", 31),
    (lambda n: "f(" * n + "1" + ")" * n, 31),
    (lambda n: "a[" * n + "1" + "]" * n, 31),
    (lambda n: "{1: " * n + "1" + "}" * n, 31),
    (lambda n: "1 + (" * n + "1" + ")" * n, 31),
    (lambda n: "a ? b : " * n + "c", 31),
    (lambda n: "a ? (" * n + "b" + ") : c" * n, 31),
    (lambda n: "not " * n + "a", 31),
]


@pytest.mark.parametrize(("make", "limit"), NESTINGS, ids=plain)
def test_nesting_up_to_the_limit(make: Callable[[int], str], limit: int) -> None:
    assert depth(parse(make(limit)).expr) == 32
    problem = error(make(limit + 1))
    assert (problem.code, problem.expected) == ("PGX005", 32)


def test_nesting_is_stopped_where_it_goes_too_deep() -> None:
    problem = error("[" * 40 + "]" * 40)
    assert (problem.code, problem.span, problem.actual) == ("PGX005", Span(31, 32), 33)
    assert problem.message == (
        "The expression is nested more than 32 deep; at most 32 levels are allowed."
    )


EMPTY_INNERMOST: list[Callable[[int], str]] = [
    lambda n: "[" * n + "]" * n,
    lambda n: "{'a': " * (n - 1) + "{}" + "}" * (n - 1),
    lambda n: "[" * (n - 1) + "{}" + "]" * (n - 1),
    lambda n: "f(" * (n - 1) + "g()" + ")" * (n - 1),
]


@pytest.mark.parametrize("make", EMPTY_INNERMOST, ids=plain)
def test_an_empty_literal_or_call_at_the_limit_has_the_depth_1(make: Callable[[int], str]) -> None:
    assert depth(parse(make(32)).expr) == 32
    problem = error(make(33))
    assert (problem.code, problem.expected, problem.actual) == ("PGX005", 32, 33)
    assert problem.message == (
        "The expression is nested more than 32 deep; at most 32 levels are allowed."
    )


def test_a_node_with_parts_at_the_limit_is_stopped_with_the_depth_it_proves() -> None:
    problem = error("a[" * 32 + "1" + "]" * 32)
    assert (problem.code, problem.span, problem.actual) == ("PGX005", Span(63, 64), 33)
    assert depth(parse("a[" * 31 + "1" + "]" * 31).expr) == 32
    call = error("f(" * 31 + "g(1)" + ")" * 31)
    assert (call.code, call.span, call.actual) == ("PGX005", Span(62, 63), 33)
    member = error("x.f(" * 31 + "x.g()" + ")" * 31)
    assert (member.code, member.span, member.actual) == ("PGX005", Span(126, 127), 33)
    assert member.message == call.message == problem.message
    assert problem.message == (
        "The expression is nested more than 32 deep; at most 32 levels are allowed."
    )
    for opening, closing in (("{'a': ", "}"), ("[", "]")):
        literal = error(opening * 32 + "1" + closing * 32)
        assert (literal.code, literal.actual) == ("PGX005", 33)
        assert literal.span == Span(len(opening) * 31, len(opening) * 31 + 1)
        assert literal.message == problem.message


def test_the_depth_of_a_tree() -> None:
    assert depth(Ident("a")) == 1
    assert depth(Unary("-", Literal("int", 1))) == 2
    assert depth(ListLit(())) == 1
    assert depth(MapLit(((Ident("k"), ListLit((Ident("v"),))),))) == 3
    assert depth(Call("f", (Ident("a"), Unary("!", Ident("b"))), Ident("t"))) == 3
    assert depth(Conditional(Ident("a"), Ident("b"), Index(Ident("c"), Ident("d")))) == 3
    assert depth(tree("1 + 2 * 3")) == 3


def test_the_parts_of_a_node_in_order() -> None:
    a, b, c = Ident("a"), Ident("b"), Ident("c")
    assert parts(a) == ()
    assert parts(Literal("null", None)) == ()
    assert parts(Select(a, "f")) == (a,)
    assert parts(Index(a, b)) == (a, b)
    assert parts(Call("f", (a, b))) == (a, b)
    assert parts(Call("f", (b,), a)) == (a, b)
    assert parts(Unary("!", a)) == (a,)
    assert parts(Binary("+", a, b)) == (a, b)
    assert parts(Conditional(a, b, c)) == (a, b, c)
    assert parts(ListLit((a, b))) == (a, b)
    assert parts(MapLit(((a, b), (c, a)))) == (a, b, c, a)


def test_the_length_limit() -> None:
    at_limit = "'" + "a" * (MAX_LENGTH - 2) + "'"
    assert read(at_limit, "expression").problems == ()
    problem = problems("x" * (MAX_LENGTH + 1))[0]
    assert (problem.code, problem.span, problem.expected, problem.actual) == (
        "PGX005",
        Span(0, MAX_LENGTH + 1),
        MAX_LENGTH,
        MAX_LENGTH + 1,
    )
    assert problem.message == "The expression is 4097 code points long; at most 4096 are allowed."


def literal_of(length: int) -> str:
    """Return a string literal ``length`` code points long, its quotes included."""
    return "'" + "a" * (length - 2) + "'"


@pytest.mark.parametrize(
    ("before", "after"),
    [(" ", ""), ("", " "), ("\t", "\n"), ("  ", "  "), ("\r\n", "")],
    ids=["space-before", "space-after", "tab-and-line-feed", "spaces-around", "line-break-before"],
)
def test_the_whitespace_around_an_expression_on_its_own_counts(before: str, after: str) -> None:
    spare = MAX_LENGTH - len(before + after)
    assert read(before + literal_of(spare) + after, "expression").problems == ()
    text = before + literal_of(spare + 1) + after
    (problem,) = read(text, "expression").problems
    assert (problem.code, problem.span, problem.actual) == (
        "PGX005",
        Span(0, MAX_LENGTH + 1),
        MAX_LENGTH + 1,
    )


@pytest.mark.parametrize(
    "text", [" " * MAX_LENGTH + "1", "1" + " " * MAX_LENGTH, " " * 2048 + "1" + " " * 2048]
)
def test_whitespace_alone_takes_an_expression_on_its_own_over_the_limit(text: str) -> None:
    (problem,) = read(text, "expression").problems
    assert (problem.code, problem.span, problem.actual) == (
        "PGX005",
        Span(0, MAX_LENGTH + 1),
        MAX_LENGTH + 1,
    )
    assert read(text.replace(" ", "", 1), "expression").problems == ()


@pytest.mark.parametrize("form", ["manifest-string", "member"])
@pytest.mark.parametrize(
    ("before", "after"),
    [(" ", " "), ("\n  ", "\t"), (" " * 100, "")],
    ids=["spaces", "line-feed-and-tab", "hundred-spaces-before"],
)
def test_the_whitespace_around_an_embedded_expression_does_not_count(
    form: Form, before: str, after: str
) -> None:
    for template in ("${%s}", "x ${%s} y"):
        assert read(template % (before + literal_of(MAX_LENGTH) + after), form).problems == ()
        text = template % (before + literal_of(MAX_LENGTH + 1) + after)
        (problem,) = read(text, form).problems
        start = text.index("${") + 2 + len(before)
        assert (problem.code, problem.span, problem.actual) == (
            "PGX005",
            Span(start, start + MAX_LENGTH + 1),
            MAX_LENGTH + 1,
        )


def test_the_length_limit_counts_code_points() -> None:
    text = "'" + "😀" * (MAX_LENGTH - 2) + "'"
    assert read(text, "expression").problems == ()


def test_each_embedded_expression_has_its_own_limits() -> None:
    long = "'" + "a" * (MAX_LENGTH - 2) + "'"
    assert read(f"${{ {long} }} and ${{ {long} }}", "manifest-string").problems == ()
    problem = problems(f"x ${{ {long}a }}", "manifest-string")[0]
    assert (problem.code, problem.span) == ("PGX005", Span(5, 5 + MAX_LENGTH + 1))
    assert read(f"${{ {sum_of(32)} }} ${{ {sum_of(32)} }}", "manifest-string").problems == ()


# --- Embedding -----------------------------------------------------------------------------------


def test_an_expression_on_its_own() -> None:
    reading = read(" a + 1 ", "expression")
    assert reading == Reading(Whole(tree("a + 1")), ())
    assert read("${ a }", "expression").problems[0].code == "PGX001"


@pytest.mark.parametrize("form", ["manifest-string", "member"], ids=plain)
def test_a_whole_value(form: Form) -> None:
    reading = read("${ input.order }", form)
    assert reading.shape == Whole(Select(Ident("input"), "order"))
    whole = reading.shape
    assert isinstance(whole, Whole)
    assert whole.expr.span == Span(3, 14)
    assert read("${a}", form).shape == Whole(Ident("a"))
    assert read("${ {'a': 1}.a }", form).shape == Whole(tree("{'a': 1}.a"))
    assert read("${ '}' }", form).shape == Whole(Literal("string", "}"))
    assert read('${ "}" + r"\\" }', form).shape == Whole(tree('"}" + r"\\"'))


@pytest.mark.parametrize(
    ("text", "parts"),
    [
        (
            "Loan renewed for ${ input.memberId }",
            ("Loan renewed for ", Select(Ident("input"), "memberId")),
        ),
        (" ${ a }", (" ", Ident("a"))),
        ("${ a } ", (Ident("a"), " ")),
        ("${a}${b}", (Ident("a"), Ident("b"))),
        ("${a}}", (Ident("a"), "}")),
        ("a ${b} c ${d} e", ("a ", Ident("b"), " c ", Ident("d"), " e")),
        ("$${ x } ${ y }", ("${ x } ", Ident("y"))),
        ("$ { ${ y } $", ("$ { ", Ident("y"), " $")),
        ("${ 'a\\'}' }!", (Literal("string", "a'}"), "!")),
    ],
    ids=plain,
)
def test_templates(text: str, parts: tuple[object, ...]) -> None:
    assert read(text, "manifest-string").shape == Template(parts)  # type: ignore[arg-type]  # text and nodes


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("ready", "ready"),
        ("", ""),
        ("$${ input.id }", "${ input.id }"),
        ("a $ b {c}", "a $ b {c}"),
        ("$$${", "$${"),
        ("$$", "$$"),
    ],
    ids=plain,
)
def test_literal_strings(text: str, value: str) -> None:
    assert read(text, "member") == Reading(Text(value), ())


def test_the_spans_of_an_embedded_expression_count_from_the_start_of_the_string() -> None:
    reading = read("Total ${ 1 2 }", "manifest-string")
    assert reading.shape is None
    assert [(p.code, p.span) for p in reading.problems] == [("PGX001", Span(11, 12))]


def test_an_unclosed_embedding() -> None:
    reading = read("Sample ${ input.sampleId", "manifest-string")
    assert reading.shape is None
    assert reading.problems == (
        Problem(
            "PGX007",
            Span(7, 24),
            "'${' has no closing '}'.",
            fix="Close the expression with '}', or write '$${' for the text '${'.",
        ),
    )
    assert codes("${ {'a': 1 }", "member") == ["PGX007"]
    assert codes("${ 'a}", "member") == ["PGX007"]
    assert codes("ok ${ a } ${", "member") == ["PGX007"]


def test_a_string_literal_cut_by_a_line_break_does_not_hide_the_closing_brace() -> None:
    assert codes("${ 'a\n} }", "manifest-string") == ["PGX002"]
    assert codes("${ r'a\\' }", "manifest-string") == []
    assert read("${ xr'}' }", "manifest-string").shape is None


@pytest.mark.parametrize("text", ["${}", "${ }", "Sample ${ \t\n }"], ids=plain)
def test_an_empty_embedding(text: str) -> None:
    reading = read(text, "manifest-string")
    assert reading.shape is None
    start = text.index("${")
    assert reading.problems == (
        Problem("PGX007", Span(start, len(text)), "'${ }' holds no expression."),
    )


def test_every_embedded_expression_is_read_before_the_string_is_refused() -> None:
    reading = read("${ 1 2 } ${ } ${ a === b }", "manifest-string")
    assert reading.shape is None
    assert [p.code for p in reading.problems] == ["PGX001", "PGX007", "PGX101"]


def test_a_corrected_mistake_keeps_the_shape() -> None:
    reading = read("x ${ a === b }", "manifest-string")
    assert reading.shape == Template(("x ", tree("a == b")))
    assert [p.code for p in reading.problems] == ["PGX101"]
    assert reading.problems[0].replacement == "x ${ a == b }"
    whole = read("${ a = b }", "member")
    assert whole.shape == Whole(tree("a == b"))
    assert whole.problems[0].replacement == "${ a == b }"


# --- Printing ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "printed"),
    [
        ("a", "a"),
        ("null", "null"),
        ("true", "true"),
        ("false", "false"),
        ("1", "1"),
        ("1.5", "1.5"),
        ("1e21", "1e+21"),
        ("'it\\'s\\n'", "'it\\'s\\n'"),
        ("-9223372036854775808", "-9223372036854775808"),
        ("-a", "-(a)"),
        ("!a", "!(a)"),
        ("a.b", "(a).b"),
        ("a[1]", "(a)[1]"),
        ("f(a, b)", "f(a, b)"),
        ("a.f()", "(a).f()"),
        ("a + b", "(a) + (b)"),
        ("a ? b : c", "(a) ? (b) : (c)"),
        ("[a, b]", "[a, b]"),
        ("{a: b, 'c': d}", "{a: b, 'c': d}"),
        ("{}", "{}"),
    ],
    ids=plain,
)
def test_printing(text: str, printed: str) -> None:
    assert unparse(tree(text)) == printed
    assert tree(printed) == tree(text)


def test_quoting() -> None:
    assert quote("a\\b'c\"\r\t\n") == "'a\\\\b\\'c\"\\r\\t\\n'"
    assert quote("") == "''"


# --- Problems ------------------------------------------------------------------------------------


def test_a_problem_becomes_a_diagnostic_at_its_pointer() -> None:
    problem = Problem(
        "PGX202",
        Span(25, 31),
        "The field 'stauts' does not exist.",
        expected=["status"],
        actual="stauts",
        fix="Replace 'stauts' with 'status'.",
        replacement="${ x.status }",
    )
    diagnostic = problem.diagnostic("/spec/steps/1/when", "processes/p.yaml")
    assert diagnostic.to_json() == {
        "code": "PGX202",
        "severity": "error",
        "pointer": "/spec/steps/1/when",
        "source": "processes/p.yaml",
        "span": {"start": 25, "end": 31},
        "message": "The field 'stauts' does not exist.",
        "expected": ["status"],
        "actual": "stauts",
        "fix": {
            "description": "Replace 'stauts' with 'status'.",
            "replacement": {"pointer": "/spec/steps/1/when", "value": "${ x.status }"},
        },
    }
    assert diagnostic.fix is not None
    assert diagnostic.fix.replacement == Replacement("/spec/steps/1/when", "${ x.status }")


def test_a_problem_without_a_fix_or_a_replacement() -> None:
    bare = Problem("PGX001", Span(0, 1), "Unexpected.").diagnostic("", None)
    assert bare.to_json() == {
        "code": "PGX001",
        "severity": "error",
        "pointer": "",
        "message": "Unexpected.",
        "span": {"start": 0, "end": 1},
    }
    described = Problem("PGX001", Span(0, 1), "Unexpected.", fix="Remove it.").diagnostic("", None)
    assert described.fix is not None
    assert (described.fix.description, described.fix.replacement) == ("Remove it.", None)


def test_an_edit_replaces_a_span() -> None:
    assert edit("abcdef", Span(1, 3), "XY Z") == "aXY Zdef"
    assert edit("abc", Span(3, 3), "!") == "abc!"
    assert edit("abc", Span(0, 0), "!") == "!abc"


# --- Details that the cases above do not pin down ------------------------------------------------


def test_leaving_a_node_restores_the_level_of_its_parent() -> None:
    deep = "[" * 31 + "1" + "]" * 31
    problem = error(f"[[[1], {deep}]]")
    assert (problem.code, problem.span, problem.actual) == ("PGX005", Span(36, 37), 33)
    assert problem.message == (
        "The expression is nested more than 32 deep; at most 32 levels are allowed."
    )
    shallower = "[" * 29 + "1" + "]" * 29
    assert depth(tree(f"[[[1], {shallower}]]")) == 32


def test_a_call_too_deep_is_stopped_at_its_name() -> None:
    problem = error("x.f(" * 40 + ")" * 40)
    assert (problem.code, problem.span) == ("PGX005", Span(126, 127))
    assert ("x.f(" * 40)[126] == "f"


def test_the_spans_of_a_chained_relation() -> None:
    expr = parse("a < bb <= c").expr
    assert isinstance(expr, Binary)
    assert (expr.span, expr.op_span) == (Span(0, 11), Span(7, 9))
    first, second = expr.left, expr.right
    assert isinstance(first, Binary)
    assert isinstance(second, Binary)
    assert (first.span, first.op_span) == (Span(0, 6), Span(2, 3))
    assert (second.span, second.op_span) == (Span(4, 11), Span(7, 9))


def test_the_span_of_an_integer_out_of_range() -> None:
    problem = error("1 + 9223372036854775808")
    assert (problem.span, problem.actual) == (Span(4, 23), "9223372036854775808")
    assert problem.message == (
        "The integer literal 9223372036854775808 is outside the range of int."
    )


def test_the_span_of_a_name_with_a_leading_dot() -> None:
    problem = error(".input + 1")
    assert (problem.code, problem.span, problem.actual) == ("PGX006", Span(0, 6), ".input")
    assert problem.message == (
        "Names with a leading '.' do not exist in this profile; write the name without it."
    )


def test_an_operator_where_an_operand_is_due() -> None:
    problem = error("+")
    assert problem.message == "Unexpected '+'; expected an operand."
    assert (problem.expected, problem.actual) == (["an operand"], "+")


def test_a_syntax_problem_reads_as_its_message() -> None:
    raised = syntax("PGX001", Span(0, 1), "Unexpected.")
    assert str(raised) == "Unexpected."
    assert raised.problem == Problem("PGX001", Span(0, 1), "Unexpected.")


def test_the_messages_of_removed_literals() -> None:
    assert lex_error("0x1F").message == (
        "Hexadecimal integer literals do not exist in this profile; write the number in decimal."
    )
    unsigned = lex_error("1u + 1")
    assert (unsigned.span, unsigned.actual) == (Span(0, 2), "1u")
    assert unsigned.message == (
        "Unsigned integers do not exist in this profile; write the number without 'u'."
    )
    assert lex_error("1ux").actual == "1u"
    assert lex_error("'''a'''").message == "Triple-quoted strings do not exist in this profile."
    assert lex_error("b'x'").message == (
        "Byte strings do not exist in this profile; a manifest carries bytes as base64 text."
    )
    assert lex_error(r"'\a'").message == (
        "The escape \\a is not allowed; the escapes are \\\\, \\', \\\", \\n, \\r, \\t and \\u "
        "followed by four hexadecimal digits."
    )
    assert lex_error(r"'\ud800'").message == (
        "The escape \\ud800 denotes a surrogate code point, which is not a character."
    )
    assert lex_error("1e999").message == "The double literal 1e999 is outside the range of double."


def test_a_string_in_a_lexer_bounded_before_the_end_of_the_text() -> None:
    lexer = Lexer("r'ab' + rest", 0, 5)
    assert (lexer.next().value, lexer.next().kind) == ("ab", "end")


def test_braces_nest_inside_an_embedded_expression() -> None:
    assert read("${ {'a': {'b': 1}}.a.b }", "member").shape == Whole(tree("{'a': {'b': 1}}.a.b"))
    assert read("${ {'a': {}} } }", "manifest-string").shape == Template((tree("{'a': {}}"), " }"))


def test_only_the_whitespace_of_the_grammar_surrounds_an_embedded_expression() -> None:
    assert codes("${ \v }", "manifest-string") == ["PGX001"]
    assert codes("${\u00a0}", "manifest-string") == ["PGX001"]
    assert read("${\t\r\n a \t\r\n}", "member").shape == Whole(Ident("a"))


def test_the_length_of_an_embedded_expression_is_its_own() -> None:
    long = "x" * (MAX_LENGTH + 1)
    problem = problems(f"abc ${{  {long}  }}", "manifest-string")[0]
    assert problem.message == "The expression is 4097 code points long; at most 4096 are allowed."
    assert (problem.span, problem.actual) == (Span(8, 8 + MAX_LENGTH + 1), MAX_LENGTH + 1)


def test_the_branch_of_a_conditional_takes_every_binary_operator() -> None:
    assert tree("a ? b ?? c : d") == Conditional(
        Ident("a"), Binary("??", Ident("b"), Ident("c")), Ident("d")
    )


def test_the_messages_of_removed_syntax() -> None:
    assert error("Foo{a: 1}").message == (
        "Message construction does not exist in this profile; an object is written as a map "
        "literal, {'field': value}."
    )
    assert error("a // b").message == (
        "Comments do not exist in expressions; a manifest is YAML and has its own."
    )


def test_letters_that_do_not_begin_a_string() -> None:
    assert lexed("X'a'") == [("ident", "X"), ("string", "'a'"), ("end", "")]
    assert lexed("rX") == [("ident", "rX"), ("end", "")]
    assert lexed("X") == [("ident", "X"), ("end", "")]
    assert lex_error('br"x"').actual == "b"
    assert lex_error('Rb"x"').actual == "Rb"


def test_escaped_markers_around_an_embedded_expression() -> None:
    assert read("${a} $${b} c", "manifest-string").shape == Template((Ident("a"), " ${b} c"))
    assert read("$${a} ${b}", "manifest-string").shape == Template(("${a} ", Ident("b")))


def test_a_marker_inside_an_embedded_expression_does_not_end_the_reading() -> None:
    assert read("${ '${x}' } ${b}", "manifest-string").shape == Template(
        (Literal("string", "${x}"), " ", Ident("b"))
    )
