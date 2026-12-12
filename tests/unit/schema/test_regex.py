"""Portable regular expressions: the subset of the type profile and the meaning it gives them."""

import re

import pytest

from processgrid.core.schema.regex import (
    ANY_BUT_LINE_TERMINATORS,
    DIGITS,
    SPACE,
    WORD,
    _Parser,  # pyright: ignore[reportPrivateUsage] - the guard against a parser that is stuck
    compile_portable,
    parse_portable,
    to_python,
)
from processgrid.core.schema.regex_syntax import (
    MAX_CODE_POINT,
    Alt,
    CharSet,
    End,
    NotPortableError,
    Repeat,
    Seq,
    Start,
    complement,
)

# Each construct the profile's grammar names, written once as the subset allows it and once as it
# does not: (construct, accepted pattern, rejected pattern, offset of the rejection).
CONSTRUCTS = [
    ("literal", "abc", "a]", 1),
    ("non-ASCII literal", "é😀", "a\ud800", 1),
    ("closing brace", "a{2}", "a}", 1),
    ("dot", "a.b", "a.**", 3),
    ("alternation", "a|b|", "a|*", 2),
    ("start anchor", "^a", "^*a", 1),
    ("end anchor", "a$", "a$+", 2),
    ("anchor followed by an atom", "^$", "$?", 1),
    ("group", "(ab)+", "(ab", 0),
    ("non-capturing group", "(?:ab)+", "(?=ab)", 0),
    ("negative lookahead", "(?:a)", "(?!a)", 0),
    ("lookbehind", "(?:b)a", "(?<=b)a", 0),
    ("negative lookbehind", "(?:b)a", "(?<!b)a", 0),
    ("named group", "(a)", "(?<n>a)", 0),
    ("Python named group", "(a)", "(?P<n>a)", 0),
    ("inline flags", "(?:a)", "(?i)a", 0),
    ("closing parenthesis", "(a)", "a)", 1),
    ("star", "a*", "*a", 0),
    ("plus", "a+", "+a", 0),
    ("question mark", "a?", "?a", 0),
    ("lazy quantifier", "a*?", "a*??", 3),
    ("count", "a{3}", "a{3", 1),
    ("open count", "a{3,}", "a{,3}", 1),
    ("bounded count", "a{2,3}", "a{3,2}", 1),
    ("count of digits", "a{12}", "a{1a}", 1),
    ("lone brace", "a\\{", "{", 0),
    ("quantifier after quantifier", "a{2}b+", "a{2}+", 4),
    ("digit class escape", "\\d\\D", "\\p{Nd}", 0),
    ("word class escape", "\\w\\W", "\\P{L}", 0),
    ("space class escape", "\\s\\S", "\\bword", 0),
    ("control escapes", "\\t\\n\\v\\f\\r", "\\a", 0),
    ("hexadecimal escape", "\\x41", "\\x4", 0),
    ("hexadecimal digits", "\\xfF", "\\xg1", 0),
    ("unicode escape", "\\u00e9", "\\u00e", 0),
    ("surrogate escape", "\\uD7FF", "\\uDFFF", 0),
    ("braced unicode escape", "\\u0041{2}", "\\u{41}", 0),
    ("syntax escapes", "\\^\\$\\\\\\.\\*\\+\\?\\(\\)\\[\\]\\{\\}\\|\\/", "\\-", 0),
    ("identity escape", "\\/", "\\'", 0),
    ("backreference", "(a)a", "(a)\\1", 3),
    ("named backreference", "a", "\\k<n>", 0),
    ("string anchors of Python", "^a$", "\\Aa", 0),
    ("end of string of Python", "a$", "a\\Z", 1),
    ("null escape", "\\x00", "\\0", 0),
    ("control letter", "\\x01", "\\cA", 0),
    ("trailing backslash", "a\\\\", "a\\", 1),
    ("class", "[abc]", "[abc", 0),
    ("negated class", "[^abc]", "[^]", 0),
    ("empty class", "[a]", "[]", 0),
    ("bracket first in a class", "[\\]a]", "[]a]", 0),
    ("bracket inside a class", "[\\[a]", "[[a]]", 1),
    ("range", "[a-z]", "[z-a]", 1),
    ("range of escapes", "[\\x41-\\x5a]", "[\\x5a-\\x41]", 1),
    ("range of ASCII ends", "[!-~]", "[\u0430-\u044f]", 1),
    ("range with a class end", "[\\d-]", "[\\d-z]", 1),
    ("hyphen first", "[-a]", "[a-z-0]", 4),
    ("hyphen last", "[a-]", "[a-c-e]", 4),
    ("escaped hyphen", "[a\\-z]", "\\-", 0),
    ("class escapes in a class", "[\\d\\w\\s]", "[\\D]", 1),
    ("word complement in a class", "[\\w]", "[\\W]", 1),
    ("space complement in a class", "[\\s]", "[\\S]", 1),
    ("syntax characters in a class", "[.*+?(){}|$^/]", "[a&&b]", 2),
    ("tilde in a class", "[~a~]", "[a~~b]", 2),
    ("bar in a class", "[|a|]", "[a||b]", 2),
    ("escape in a class", "[\\t\\x41\\u00e9]", "[\\b]", 1),
    ("surrogate in a class", "[a]", "[\ud800]", 1),
]


LOOKAROUND = "'(?' begins a lookaround, a named group or flags, none of them portable"

# Why each rejected pattern of CONSTRUCTS is outside the subset.
REASONS = {
    "literal": "a ']' that closes nothing",
    "non-ASCII literal": "a surrogate code point",
    "closing brace": "a '}' that closes nothing",
    "dot": "a quantifier follows another quantifier",
    "alternation": "the quantifier '*' has nothing to repeat",
    "start anchor": "a quantifier follows the anchor '^'",
    "end anchor": "a quantifier follows the anchor '$'",
    "anchor followed by an atom": "a quantifier follows the anchor '$'",
    "group": "a group is opened and never closed",
    "non-capturing group": LOOKAROUND,
    "negative lookahead": LOOKAROUND,
    "lookbehind": LOOKAROUND,
    "negative lookbehind": LOOKAROUND,
    "named group": LOOKAROUND,
    "Python named group": LOOKAROUND,
    "inline flags": LOOKAROUND,
    "closing parenthesis": "a ')' closes no group",
    "star": "the quantifier '*' has nothing to repeat",
    "plus": "the quantifier '+' has nothing to repeat",
    "question mark": "the quantifier '?' has nothing to repeat",
    "lazy quantifier": "a quantifier follows another quantifier",
    "count": "a '{' that is not a quantifier {m}, {m,} or {m,n}",
    "open count": "a '{' that is not a quantifier {m}, {m,} or {m,n}",
    "bounded count": "the quantifier asks for 3 to 2 repetitions",
    "count of digits": "a '{' that is not a quantifier {m}, {m,} or {m,n}",
    "lone brace": "a '{' that is not a quantifier after an atom",
    "quantifier after quantifier": "a quantifier follows another quantifier",
    "digit class escape": "the escape '\\p' is not portable",
    "word class escape": "the escape '\\P' is not portable",
    "space class escape": "the escape '\\b' is not portable",
    "control escapes": "the escape '\\a' is not portable",
    "hexadecimal escape": "'\\x' needs 2 hexadecimal digits",
    "hexadecimal digits": "'\\x' needs 2 hexadecimal digits",
    "unicode escape": "'\\u' needs 4 hexadecimal digits",
    "surrogate escape": "an escape of a surrogate code point",
    "braced unicode escape": "'\\u' needs 4 hexadecimal digits",
    "syntax escapes": "the escape '\\-' is not portable",
    "identity escape": "the escape '\\'' is not portable",
    "backreference": "the escape '\\1' is not portable",
    "named backreference": "the escape '\\k' is not portable",
    "string anchors of Python": "the escape '\\A' is not portable",
    "end of string of Python": "the escape '\\Z' is not portable",
    "null escape": "the escape '\\0' is not portable",
    "control letter": "the escape '\\c' is not portable",
    "trailing backslash": "the pattern ends with a lone '\\'",
    "class": "a class is opened and never closed",
    "negated class": "an empty class",
    "empty class": "an empty class",
    "bracket first in a class": "an empty class",
    "bracket inside a class": "a '[' inside a class",
    "range": "a range ends before it starts",
    "range of escapes": "a range ends before it starts",
    "range of ASCII ends": "a range has a character that is not ASCII at one end",
    "range with a class end": "a range has a class at one end",
    "hyphen first": "a '-' that forms no range is not the first or the last of its class",
    "hyphen last": "a '-' that forms no range is not the first or the last of its class",
    "escaped hyphen": "the escape '\\-' is not portable",
    "class escapes in a class": "'\\D' inside a class",
    "word complement in a class": "'\\W' inside a class",
    "space complement in a class": "'\\S' inside a class",
    "syntax characters in a class": "'&&' is reserved for operations on sets",
    "tilde in a class": "'~~' is reserved for operations on sets",
    "bar in a class": "'||' is reserved for operations on sets",
    "escape in a class": "the escape '\\b' is not portable in a class",
    "surrogate in a class": "a surrogate code point",
}


@pytest.mark.parametrize(("construct", "accepted", "rejected", "offset"), CONSTRUCTS)
def test_each_construct_is_accepted_and_its_counterpart_rejected(
    construct: str, accepted: str, rejected: str, offset: int
) -> None:
    compile_portable(accepted)
    with pytest.raises(NotPortableError) as raised:
        parse_portable(rejected)
    assert raised.value.position == offset
    assert raised.value.reason == REASONS[construct]


def test_there_are_at_least_forty_constructs() -> None:
    assert len(CONSTRUCTS) >= 40


@pytest.mark.parametrize(
    ("pattern", "reason"),
    [
        ("(a", "never closed"),
        ("a)", "closes no group"),
        ("[a", "never closed"),
        ("[a-", "never closed"),
        ("[a\\", "lone"),
        ("*", "nothing to repeat"),
        ("a{2,1}", "2 to 1"),
        ("\\q", "'\\q' is not portable"),
        ("[\\q]", "not portable in a class"),
        ("(?i)", "lookaround"),
        ("\\u{41}", "4 hexadecimal digits"),
        ("\\x4", "2 hexadecimal digits"),
        ("[\\u00e9-\\u00ea]", "not ASCII"),
        ("[a-\\x80]", "not ASCII"),
    ],
)
def test_a_rejection_says_why(pattern: str, reason: str) -> None:
    with pytest.raises(NotPortableError, match=re.escape(reason)) as raised:
        parse_portable(pattern)
    assert raised.value.reason in str(raised.value)
    assert f"at offset {raised.value.position}" in str(raised.value)


# (pattern, string, whether the profile's search matches), each by the profile's table of meanings.
TRIPLES = [
    # The match is a search: any part of the string will do.
    ("[0-9]", "a1b", True),
    ("[0-9]", "ab", False),
    ("", "", True),
    ("", "abc", True),
    ("b", "abc", True),
    ("abc", "ab", False),
    # ^ is the start of the input, $ its end and nowhere else.
    ("^abc$", "abc", True),
    ("^abc$", "abc\n", False),
    ("abc$", "abc\n", False),
    ("abc$", "xabc", True),
    ("^abc", "xabc", False),
    ("^abc", "abc\nx", True),
    ("^b", "a\nb", False),
    ("a$", "a\nb", False),
    ("a$", "a\r\n", False),
    ("a^b", "a^b", False),
    ("^$", "", True),
    ("^$", "\n", False),
    # . is every code point but U+000A, U+000D, U+2028 and U+2029.
    ("^a.b$", "axb", True),
    ("^a.b$", "a\nb", False),
    ("^a.b$", "a\rb", False),
    ("^a.b$", "a\u2028b", False),
    ("^a.b$", "a\u2029b", False),
    ("^a.b$", "a\u0085b", True),
    ("^a.b$", "a\tb", True),
    ("^.$", "😀", True),
    ("^.$", "é", True),
    ("^..$", "😀", False),
    # \d, \w and \s are ASCII.
    ("^\\d+$", "0123456789", True),
    ("^\\d+$", "١٢٣", False),
    ("^\\d$", "٣", False),
    ("^\\d$", "²", False),
    ("^\\D$", "٣", True),
    ("^\\w+$", "a_Z9", True),
    ("^\\w+$", "é", False),
    ("^\\w$", "ß", False),
    ("^\\W$", "é", True),
    ("\\s", "a b", True),
    ("\\s", "a\u00a0b", False),
    ("\\s", "a\u2003b", False),
    ("\\s", "a\vb", True),
    ("\\s", "a\fb", True),
    ("^\\S$", "\u00a0", True),
    # Classes, ranges and escapes.
    ("^[^a]$", "😀", True),
    ("^[^a]$", "a", False),
    ("^[^a]$", "\n", True),
    ("^[a-c]+$", "abc", True),
    ("^[a-c]+$", "abd", False),
    ("^[ac]$", "X", False),
    ("^[ac]$", "c", True),
    ("^[-a]+$", "-a-", True),
    ("^[a\\-z]+$", "b", False),
    ("^[\\d\\s]+$", "1 2", True),
    ("^[\\]\\\\]+$", "]\\", True),
    ("^\\x41\\u00e9$", "Aé", True),
    ("^\\t\\n\\v\\f\\r$", "\t\n\v\f\r", True),
    ("^\\.\\*$", ".*", True),
    ("^\\.\\*$", "ab", False),
    ("^\\/$", "/", True),
    ("[.]", "a", False),
    ("[$]", "$", True),
    # Literals are case-sensitive code points.
    ("^a$", "A", False),
    ("^é$", "é", False),
    # Groups, alternation and repetition; lazy and greedy accept the same strings.
    ("^(ab|cd)+$", "abcdab", True),
    ("^(ab|cd)+$", "abc", False),
    ("^(?:ab)*$", "", True),
    ("^a|b$", "ac", True),
    ("^a|b$", "cb", True),
    ("^a|b$", "ca", False),
    ("^a{2,3}$", "a", False),
    ("^a{2,3}$", "aa", True),
    ("^a{2,3}$", "aaa", True),
    ("^a{2,3}$", "aaaa", False),
    ("^a{2,}$", "aaaaa", True),
    ("^a{2}?$", "aa", True),
    ("^a+?$", "aaa", True),
    ("^a??b$", "b", True),
    ("^a*?$", "", True),
    ("^a{0}$", "", True),
    ("^a{0}$", "a", False),
    ("^()*$", "", True),
    ("^a|$", "", True),
]


@pytest.mark.parametrize(("pattern", "text", "matches"), TRIPLES)
def test_the_profile_meaning(pattern: str, text: str, matches: bool) -> None:
    assert compile_portable(pattern).search(text) is matches


def test_there_are_at_least_sixty_triples() -> None:
    assert len(TRIPLES) >= 60


def test_the_tree_of_a_pattern() -> None:
    assert parse_portable("^a(?:b|c)*$") == Seq(
        (
            Start(),
            CharSet(((0x61, 0x61),)),
            Repeat(
                Alt((Seq((CharSet(((0x62, 0x62),)),)), Seq((CharSet(((0x63, 0x63),)),)))), 0, None
            ),
            End(),
        )
    )
    assert parse_portable("") == Seq(())
    assert parse_portable("a|") == Alt((Seq((CharSet(((0x61, 0x61),)),)), Seq(())))
    assert parse_portable("a+?") == Seq((Repeat(CharSet(((0x61, 0x61),)), 1, None),))
    assert parse_portable("a?") == Seq((Repeat(CharSet(((0x61, 0x61),)), 0, 1),))
    assert parse_portable("a{2,}") == Seq((Repeat(CharSet(((0x61, 0x61),)), 2, None),))
    assert parse_portable("a{2,5}") == Seq((Repeat(CharSet(((0x61, 0x61),)), 2, 5),))


def test_the_sets_of_the_class_escapes() -> None:
    assert parse_portable("\\d") == Seq((CharSet(DIGITS),))
    assert parse_portable("\\W") == Seq((CharSet(complement(WORD)),))
    assert parse_portable("\\s") == Seq((CharSet(SPACE),))
    assert parse_portable(".") == Seq((CharSet(ANY_BUT_LINE_TERMINATORS),))
    assert ANY_BUT_LINE_TERMINATORS == (
        (0, 9),
        (11, 12),
        (14, 0x2027),
        (0x202A, MAX_CODE_POINT),
    )
    assert parse_portable("[^\\d]") == Seq((CharSet(complement(DIGITS)),))
    assert parse_portable("[a-cb-d\\x41]") == Seq((CharSet(((0x41, 0x41), (0x61, 0x64))),))
    assert parse_portable("[--/]") == Seq((CharSet(((0x2D, 0x2F),)),))


def test_an_empty_set_matches_nothing() -> None:
    assert to_python(CharSet(())) == "(?!)"
    assert re.search(to_python(Seq((CharSet(()),))), "abc") is None


def test_a_count_beyond_the_limit_of_re_is_kept_exactly() -> None:
    exact = compile_portable("^(?:ab){70000}$")
    assert exact.search("ab" * 70000)
    assert not exact.search("ab" * 69999)
    assert not exact.search("ab" * 70001)
    at_most = compile_portable("^a{0,70000}$")
    assert at_most.search("a" * 70000)
    assert at_most.search("")
    assert not at_most.search("a" * 70001)
    assert compile_portable("^a{65535}$").search("a" * 65535)
    huge = compile_portable("a{4294967296}")
    assert not huge.search("a" * 10)
    assert compile_portable("^a{65536,}$").search("a" * 65536)
    assert not compile_portable("^a{65536,}$").search("a" * 65535)


def test_a_compiled_pattern_keeps_its_source_and_tree() -> None:
    compiled = compile_portable("^a$")
    assert compiled.source == "^a$"
    assert compiled.tree == parse_portable("^a$")
    assert compiled.python == "\\A[\\U00000061]\\Z"
    assert compiled == compile_portable("^a$")


@pytest.mark.parametrize(
    ("pattern", "offset", "reason"),
    [
        ("\\X0041", 0, "the escape '\\X' is not portable"),
        ("[\\X]", 1, "the escape '\\X' is not portable in a class"),
        ("[\\D]", 1, "'\\D' inside a class"),
        ("[\\x4]", 1, "'\\x' needs 2 hexadecimal digits"),
        ("[a\\uD800]", 2, "an escape of a surrogate code point"),
        ("a{2,x}", 1, "a '{' that is not a quantifier {m}, {m,} or {m,n}"),
        ("a{2,3", 1, "a '{' that is not a quantifier {m}, {m,} or {m,n}"),
        ("ab{,}", 2, "a '{' that is not a quantifier {m}, {m,} or {m,n}"),
        ("(a|b", 0, "a group is opened and never closed"),
        ("((a)", 0, "a group is opened and never closed"),
        ("(?:a", 0, "a group is opened and never closed"),
        ("(?", 0, "'(?' begins a lookaround, a named group or flags, none of them portable"),
        ("a|b)", 3, "a ')' closes no group"),
        ("[\\x80-\\x81]", 1, "a range has a character that is not ASCII at one end"),
        ("[a-\\d]", 1, "a range has a class at one end"),
        ("ab\\", 2, "the pattern ends with a lone '\\'"),
        ("[ab-", 0, "a class is opened and never closed"),
        ("[^", 0, "a class is opened and never closed"),
        ("[a-b", 0, "a class is opened and never closed"),
        ("[a\\", 2, "the pattern ends with a lone '\\'"),
    ],
)
def test_a_rejection_names_its_place(pattern: str, offset: int, reason: str) -> None:
    with pytest.raises(NotPortableError) as raised:
        parse_portable(pattern)
    assert (raised.value.position, raised.value.reason) == (offset, reason)


@pytest.mark.parametrize(
    ("pattern", "intervals"),
    [
        ("[\\x00-\\x7f]", ((0, 0x7F),)),
        ("[\\x7f-\\x7f]", ((0x7F, 0x7F),)),
        ("[a-a]", ((0x61, 0x61),)),
        ("[\\(-\\+]", ((0x28, 0x2B),)),
        ("[\\t-\\r]", ((9, 13),)),
        ("[\\x21-\\u0023]", ((0x21, 0x23),)),
        ("[\\--\\/]", ((0x2D, 0x2F),)),
        ("[a\\-]", ((0x2D, 0x2D), (0x61, 0x61))),
        ("[\\-a]", ((0x2D, 0x2D), (0x61, 0x61))),
        ("[^-]", ((0, 0x2C), (0x2E, MAX_CODE_POINT))),
        ("[-]", ((0x2D, 0x2D),)),
        ("[a-c-]", ((0x2D, 0x2D), (0x61, 0x63))),
        ("[\\w-]", ((0x2D, 0x2D), *WORD)),
        ("[^\\s\\d]", complement(((9, 13), (32, 32), (48, 57)))),
        ("[é]", ((0xE9, 0xE9),)),
        ("[\\u00e9]", ((0xE9, 0xE9),)),
        ("[^]a]", None),
    ],
)
def test_the_set_of_a_class(pattern: str, intervals: tuple[tuple[int, int], ...] | None) -> None:
    if intervals is None:
        with pytest.raises(NotPortableError):
            parse_portable(pattern)
        return
    assert parse_portable(pattern) == Seq((CharSet(intervals),))


@pytest.mark.parametrize(
    ("pattern", "tree"),
    [
        ("\\x41", Seq((CharSet(((0x41, 0x41),)),))),
        ("\\u00E9", Seq((CharSet(((0xE9, 0xE9),)),))),
        ("\\t\\v", Seq((CharSet(((9, 9),)), CharSet(((11, 11),))))),
        ("\\$", Seq((CharSet(((0x24, 0x24),)),))),
        ("^$", Seq((Start(), End()))),
        ("(a)", Seq((Seq((CharSet(((0x61, 0x61),)),)),))),
        (
            "(?:a|b)c",
            Seq(
                (
                    Alt((Seq((CharSet(((0x61, 0x61),)),)), Seq((CharSet(((0x62, 0x62),)),)))),
                    CharSet(((0x63, 0x63),)),
                )
            ),
        ),
        ("a{12,345}?", Seq((Repeat(CharSet(((0x61, 0x61),)), 12, 345),))),
        ("a{0}", Seq((Repeat(CharSet(((0x61, 0x61),)), 0, 0),))),
        ("a*", Seq((Repeat(CharSet(((0x61, 0x61),)), 0, None),))),
        ("(a)?b", Seq((Repeat(Seq((CharSet(((0x61, 0x61),)),)), 0, 1), CharSet(((0x62, 0x62),))))),
    ],
)
def test_the_tree_of_each_construct(pattern: str, tree: object) -> None:
    assert parse_portable(pattern) == tree


@pytest.mark.parametrize(
    "piece",
    ["a", "[a-b]", "(?:a{2,3}?)", "\\u00e9", "\\x41", "[^\\d-]", "a|", "(a)*", "^$", "."],
)
def test_a_long_pattern_parses(piece: str) -> None:
    assert parse_portable(piece * 2000) is not None


def test_a_parser_that_makes_no_progress_is_stopped() -> None:
    parser = _Parser("a")
    parser.budget = 2
    parser.peek()
    parser.peek()
    with pytest.raises(RuntimeError, match=r"^the parser of patterns makes no progress$"):
        parser.peek()
