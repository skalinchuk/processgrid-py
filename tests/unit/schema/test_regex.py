"""Portable regular expressions: the subset of the type profile and the meaning it gives them."""

import re

import pytest

from processgrid.core.schema.regex import (
    ANY_BUT_LINE_TERMINATORS,
    DIGITS,
    MAX_PROGRAM,
    SPACE,
    WORD,
    PatternTooLargeError,
    PortablePattern,
    _Parser,  # pyright: ignore[reportPrivateUsage] - the guard against a parser that is stuck
    _sizes,  # pyright: ignore[reportPrivateUsage] - the sizes the bound is checked by, unwritten
    compile_portable,
    compile_program,
    parse_portable,
    to_python,
)
from processgrid.core.schema.regex_syntax import (
    MAX_CODE_POINT,
    Alt,
    CharSet,
    End,
    Node,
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
    assert (
        to_python(CharSet(((0x61, 0x62), (0x64, 0x64)))) == "[\\U00000061-\\U00000062\\U00000064]"
    )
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
        # A group of one item only groups it, and leaves nothing in the tree.
        ("(a)", Seq((CharSet(((0x61, 0x61),)),))),
        ("((ab))", Seq((Seq((CharSet(((0x61, 0x61),)), CharSet(((0x62, 0x62),)))),))),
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
        ("(a)?b", Seq((Repeat(CharSet(((0x61, 0x61),)), 0, 1), CharSet(((0x62, 0x62),))))),
        ("(a|)", Seq((Alt((Seq((CharSet(((0x61, 0x61),)),)), Seq(()))),))),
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


# --- Nesting and counts: no pattern makes the reader or the compiler fail ------------------------

NESTINGS = {
    "plain": ("(", "a", ")"),
    "non-capturing": ("(?:", "a", ")"),
    "repeated": ("(?:", "a", ")*"),
    "optional": ("(", "a", ")?"),
    "alternatives": ("(a|", "b", ")"),
    "repeated alternatives": ("(?:a|", "b", "){1,3}"),
}


def nested(kind: str, depth: int) -> str:
    opening, middle, closing = NESTINGS[kind]
    return opening * depth + middle + closing * depth


def size(compiled: PortablePattern) -> int:
    """Return the number of instructions of the program of a pattern, the final match left out."""
    return len(compiled.program.ops) - 1


@pytest.mark.parametrize("kind", sorted(NESTINGS))
@pytest.mark.parametrize("deep", [100, 101, 1000, 10_000])
def test_groups_nested_to_any_depth_are_read_and_matched(kind: str, deep: int) -> None:
    if kind == "repeated alternatives":
        # Counted repetitions nested in one another multiply the program: the pattern is portable,
        # and only matching it meets the bound of the engine.
        too_large = compile_portable("^" + nested(kind, deep) + "$")
        with pytest.raises(PatternTooLargeError, match=f"more than {MAX_PROGRAM} instructions"):
            too_large.search("b")
        return
    compiled = compile_portable("^" + nested(kind, deep) + "$")
    assert compiled.search("b" if kind.endswith("alternatives") else "a")
    assert not compiled.search("x")
    assert compiled.search("") is (kind in ("repeated", "optional"))


@pytest.mark.parametrize("deep", [1, 101, 1000, 10_000, 100_000])
def test_groups_that_only_group_leave_nothing_in_the_tree(deep: int) -> None:
    letter = CharSet(((0x61, 0x61),))
    assert parse_portable(nested("plain", deep)) == Seq((letter,))
    assert parse_portable(nested("non-capturing", deep) + "b") == Seq(
        (letter, CharSet(((0x62, 0x62),)))
    )
    compiled = compile_portable(nested("plain", deep))
    assert size(compiled) == 1
    assert compiled.search("xa")
    assert not compiled.search("x")


def test_the_program_grows_with_the_nesting() -> None:
    # A repetition of a class is one instruction; each level above it adds the same instructions,
    # none written twice: ``*`` a split and a jump, ``?`` a split, a choice a split and a jump.
    for kind, step in [("alternatives", 3), ("plain", 0), ("repeated", 2), ("optional", 1)]:
        sizes = [size(compile_portable(nested(kind, deep))) for deep in (1, 2, 51)]
        assert sizes[1] - sizes[0] == step, kind
        assert sizes[2] == sizes[0] + 50 * step, kind
    # ``{1,3}`` writes its item, a choice of 3 instructions more, three times, the last two behind
    # a split each: nested, it multiplies.
    sizes = [size(compile_portable(nested("repeated alternatives", deep))) for deep in (1, 2, 3)]
    assert sizes == [14, 3 * (14 + 3) + 2, 3 * (53 + 3) + 2]


def test_a_side_by_side_pattern_is_matched() -> None:
    side_by_side = "(a|b)" * 101
    assert compile_portable(side_by_side).search("a" * 101)
    assert not compile_portable(side_by_side).search("a" * 100)
    closed_then_nested = "(a)" + nested("alternatives", 100)
    assert compile_portable(closed_then_nested).search("ab")


def choices(deep: int) -> str:
    """``(a|(b|(c|…)))``, ``deep`` choices deep, the letters taken in turn."""
    letters = [chr(0x61 + index % 26) for index in range(deep + 1)]
    return "(" + "|(".join(letters[:-1]) + "|" + letters[-1] + ")" * deep


def steps(deep: int) -> str:
    """``(x|y(x|y(…)))``: a choice inside a sequence inside a choice, ``deep`` times."""
    return "(x|y" * deep + ")" * deep


def test_a_deep_choice_is_matched_by_its_tree() -> None:
    compiled = compile_portable("^" + choices(1000) + "$")
    assert compiled.search("a")
    assert compiled.search("l")
    assert not compiled.search("ab")
    walk = compile_portable("^" + steps(300) + "$")
    assert walk.search("y" * 299 + "x")
    assert walk.search("y" * 300)
    assert not walk.search("y" * 301)
    assert not walk.search("y" * 10 + "xy")


def test_the_python_pattern_grows_with_the_pattern_not_with_its_nesting() -> None:
    for kind in NESTINGS:
        short = len(compile_portable(nested(kind, 4)).python)
        long = len(compile_portable(nested(kind, 8)).python)
        assert long - short == short - len(compile_portable(nested(kind, 0)).python), kind
    assert to_python(Repeat(CharSet(((0x61, 0x61),)), 0, None)) == "(?:[\\U00000061]){0,}"
    assert to_python(Repeat(CharSet(((0x61, 0x61),)), 2, 7)) == "(?:[\\U00000061]){2,7}"
    a, b = CharSet(((0x61, 0x61),)), CharSet(((0x62, 0x62),))
    assert to_python(Alt((Seq((a, b)), Seq(()), b))) == (
        "(?:[\\U00000061][\\U00000062]||[\\U00000062])"
    )
    assert to_python(Seq((Start(), Alt((a,)), End()))) == "\\A(?:[\\U00000061])\\Z"
    # The pattern of a deep tree is written in time and length that grow with the tree only.
    deep: Node = CharSet(((0x62, 0x62),))
    for _ in range(10_000):
        deep = Repeat(Alt((a, deep)), 1, 3)
    assert len(to_python(deep)) < 10**6


# The tree is matched as ``re`` matches the pattern written from it.
TREE_TRIPLES = [
    ("^a{5}$", "aaaaa", True),
    ("^a{5}$", "aaaa", False),
    ("^a{5}$", "aaaaaa", False),
    ("^a{2,3}$", "a", False),
    ("^a{2,3}$", "aaa", True),
    ("^a{2,3}$", "aaaa", False),
    ("^a{2,}$", "aaaaaaa", True),
    ("^(ab)*$", "abab", True),
    ("^(ab)*$", "aba", False),
    ("^(a|)*$", "", True),
    ("^(a|){3}b$", "ab", True),
    ("^(a|){0}b$", "ab", False),
    ("(^|$)*x", "x", True),
    ("^$", "", True),
    ("^$", "a", False),
    ("a$", "ba", True),
    ("a$", "ab", False),
    ("^b", "ab", False),
    ("b^a", "ab", False),
    ("(^|b)a", "ba", True),
    ("(^|b)a", "ca", False),
    ("a(b|$)", "ac", False),
    ("a(b|$)", "ca", True),
    ("b", "ab", True),
    ("", "", True),
    ("[^a]", "a", False),
    ("[^a]", "", False),
    ("\\u00e9.", "\u00e9\n", False),
    ("\\u00e9.", "\u00e9\u00e9", True),
    ("^(a{4294967296}|b)$", "b", True),
    ("^(a{4294967296}|b)$", "aaaa", False),
    ("^a{0,4294967296}$", "aaaa", True),
    ("^a{4294967296,}$", "aaaa", False),
    ("^(a*)*b{1,2}$", "aaabb", True),
    ("^(a*)*b{1,2}$", "aaabbb", False),
]


@pytest.mark.parametrize(("pattern", "text", "matches"), TREE_TRIPLES)
def test_the_tree_is_matched_as_re_matches_it(pattern: str, text: str, matches: bool) -> None:
    compiled = compile_portable(pattern)
    assert compiled.search(text) is matches
    assert (re.search(compiled.python, text) is not None) is matches


def test_a_pattern_is_searched_by_its_program() -> None:
    compiled = compile_portable("a")
    # Stand-in for the program, which the tree of "a" does not match: the one used.
    other = PortablePattern(
        compiled.source, compiled.tree, compile_program(Seq((CharSet(((0x62, 0x62),)),)))
    )
    assert other.search("b")
    assert not other.search("a")


def test_a_pattern_is_compiled_when_it_is_first_matched() -> None:
    compiled = compile_portable("^a+$")
    before = compiled.compiled
    assert compiled.search("aa")
    program = compiled.compiled
    assert before is None
    assert program is not None
    assert not compiled.search("ab")
    assert compiled.program is program


@pytest.mark.parametrize(("pattern", "text", "matches"), TREE_TRIPLES)
def test_a_deep_tree_is_matched_by_the_same_rules(pattern: str, text: str, matches: bool) -> None:
    # The pattern inside choices deeper than re takes, each with an option no text matches.
    deep = compile_portable("(?:Z|" * 101 + pattern + ")" * 101)
    assert deep.search(text) is matches


BEYOND_RE = 4294967295
"""The first count Python's ``re`` refuses in one quantifier."""


def test_a_count_up_to_the_limit_of_re_is_written_once() -> None:
    assert compile_portable(f"a{{{BEYOND_RE - 1}}}").python.count("U00000061") == 1
    assert compile_portable(f"a{{{BEYOND_RE - 1},}}").python.count("U00000061") == 1
    assert compile_portable(f"a{{0,{BEYOND_RE - 1}}}").python.count("U00000061") == 1
    assert compile_portable(f"^a{{{BEYOND_RE}}}$").python.count("U00000061") == 3
    assert not compile_portable(f"a{{{BEYOND_RE}}}").search("aaa")
    assert compile_portable(f"^a{{0,{BEYOND_RE}}}$").search("aaa")
    assert not compile_portable(f"^a{{{BEYOND_RE},}}$").search("aaa")
    item = "(?:[\\U00000061])"
    most = BEYOND_RE - 1
    assert compile_portable(f"a{{{BEYOND_RE},}}").python == (
        f"(?:{item}{{{most}}}){{1}}{item}{{1}}{item}*"
    )
    assert compile_portable(f"a{{2,{BEYOND_RE}}}").python == (
        f"{item}{{2}}{item}{{0,{BEYOND_RE - 2}}}"
    )


@pytest.mark.parametrize(
    "pattern",
    [
        f"(a{{{BEYOND_RE}}}){{{BEYOND_RE}}}",
        f"(a{{{BEYOND_RE},}}){{2,{BEYOND_RE}}}",
        f"((a{{{BEYOND_RE}}})b){{{BEYOND_RE},}}",
        f"((a{{{BEYOND_RE}}})b*){{{BEYOND_RE}}}",
        f"((a{{{BEYOND_RE}}}|c)b?){{{BEYOND_RE}}}",
        f"(a{{{BEYOND_RE - 1}}}){{{BEYOND_RE}}}",
        f"(a{{{BEYOND_RE}}}){{{BEYOND_RE - 1}}}",
        f"(a{{{BEYOND_RE - 1},}}){{{BEYOND_RE}}}",
        "(" * 60 + f"a{{{BEYOND_RE}}}" + f"){{{BEYOND_RE}}}" * 60,
    ],
)
def test_a_count_beyond_re_that_repeats_another_is_portable(pattern: str) -> None:
    # A count beyond ``re`` of anything but a class writes more instructions than the bound: the
    # pattern is read, and only matching it, or writing it for ``re``, meets the bound.
    compiled = compile_portable(pattern)
    assert compiled.tree == parse_portable(pattern)
    with pytest.raises(PatternTooLargeError) as raised:
        compiled.search("a")
    assert raised.value.limit == MAX_PROGRAM
    with pytest.raises(PatternTooLargeError):
        assert compiled.python


def test_only_a_class_is_written_for_re_with_a_count_beyond_it() -> None:
    a = CharSet(((0x61, 0x61),))
    assert to_python(Repeat(a, BEYOND_RE, None)).count("U00000061") == 3
    items: list[Node] = [Seq((a, a)), Repeat(a, 2, 2), Alt((a, Seq(())))]
    for item in items:
        with pytest.raises(PatternTooLargeError) as raised:
            to_python(Repeat(item, BEYOND_RE, None))
        assert raised.value.limit == MAX_PROGRAM
        with pytest.raises(PatternTooLargeError):
            to_python(Seq((a, Repeat(item, 0, BEYOND_RE))))
        assert to_python(Repeat(item, 0, BEYOND_RE - 1))


def test_counts_beyond_re_side_by_side_are_written_for_re() -> None:
    pattern = f"((a{{0,{BEYOND_RE}}})|b)c{{0}}(d){{{BEYOND_RE}}}(e{{{BEYOND_RE}}})+"
    compiled = compile_portable(pattern)
    assert compiled.python.count("U00000064") == 3
    assert not compiled.search("bd")


@pytest.mark.parametrize(
    ("count", "read"),
    [
        ("0", 0),
        ("000", 0),
        ("007", 7),
        ("1" + "0" * 18, 10**18),
        (str(2**63 - 1), 2**63 - 1),
        (str(2**63), 2**63),
        (str(2**63 + 1), 2**63),
        ("9" * 19, 2**63),
        ("1" + "0" * 19, 2**63),
        ("9" * 5000, 2**63),
    ],
)
def test_a_count_no_string_can_reach_is_bounded(count: str, read: int) -> None:
    assert parse_portable(f"a{{{count}}}") == Seq((Repeat(CharSet(((0x61, 0x61),)), read, read),))
    assert parse_portable(f"a{{0,{count}}}") == Seq((Repeat(CharSet(((0x61, 0x61),)), 0, read),))
    assert not compile_portable(f"^a{{{count}}}$").search("a" * 8) or read == 8


@pytest.mark.parametrize(
    ("bounds", "reason"),
    [
        ("05,3", "the quantifier asks for 5 to 3 repetitions"),
        (
            "1" + "0" * 20 + "," + "9" * 20,
            "the quantifier asks for 1" + "0" * 20 + " to " + "9" * 20 + " repetitions",
        ),
        ("9" * 30 + "," + "9" * 29 + "8", None),
        ("19,2", None),
    ],
)
def test_counts_are_compared_as_written(bounds: str, reason: str | None) -> None:
    low, high = bounds.split(",")
    if reason is None:
        reason = f"the quantifier asks for {low.lstrip('0')} to {high} repetitions"
    with pytest.raises(NotPortableError) as raised:
        parse_portable(f"a{{{bounds}}}")
    assert (raised.value.position, raised.value.reason) == (1, reason)


@pytest.mark.parametrize(
    "bounds", ["0005,5", "9" * 30 + "," + "9" * 30, "2,19", "1" + "0" * 20 + "," + "2" + "0" * 20]
)
def test_counts_in_order_are_accepted(bounds: str) -> None:
    assert parse_portable(f"a{{{bounds}}}") is not None


# --- The program and its bound ------------------------------------------------------------------

TOO_LARGE = (
    f"the pattern needs more than {MAX_PROGRAM} instructions to be matched, the most this engine"
    " compiles"
)
"""How matching a pattern beyond the bound fails."""


@pytest.mark.parametrize(
    ("pattern", "instructions"),
    [
        ("", 0),
        ("ab", 2),
        ("^a$", 3),
        ("a|b|c", 7),
        ("(?:a|)", 3),
        # Empty alternatives: a split and a jump for each option before the last.
        ("a|", 3),
        ("|", 2),
        ("a||", 5),
        ("(?:|)", 2),
        ("a{0}", 1),
        ("[ab]{2,9}", 1),
        ("a{4294967296}", 1),
        ("(?:ab)*", 4),
        ("(?:ab){0,}", 4),
        ("(?:ab)+", 3),
        ("(?:ab){3,}", 7),
        ("(?:ab)?", 3),
        ("(?:ab){2}", 4),
        ("(?:ab){1,3}", 8),
        ("(?:ab){0}", 0),
        ("(^)*", 3),
        # An item of no instructions matches the empty string only, and so does its repetition.
        ("(?:){5}", 0),
        ("(?:)*", 0),
        ("(?:)+", 0),
        ("(?:){0,2}", 0),
        ("(?:(?:){5})*a", 1),
    ],
)
def test_the_size_of_a_program(pattern: str, instructions: int) -> None:
    assert size(compile_portable(pattern)) == instructions
    # The bound is checked by the sizes worked out from the tree: they are those written.
    tree = parse_portable(pattern)
    assert _sizes(tree)[id(tree)] == instructions


HALF = MAX_PROGRAM // 2


@pytest.mark.parametrize(
    ("accepted", "beyond"),
    [
        # A repetition at the bound, and one past it.
        (f"(?:ab){{{HALF}}}", f"(?:ab){{{HALF + 1}}}"),
        (f"(?:ab){{0,{MAX_PROGRAM // 3}}}", f"(?:ab){{0,{MAX_PROGRAM // 3 + 1}}}"),
        (f"(?:ab){{{HALF - 1},}}", f"(?:ab){{{HALF},}}"),
        # The loop of an unbounded repetition: one instruction after its copies, two with none.
        (f"(?:ab){{{HALF - 1},}}a", f"(?:ab){{{HALF - 1},}}ab"),
        (f"(?:ab){{{HALF - 2}}}(?:ab)*", f"(?:ab){{{HALF - 2}}}(?:ab)*a"),
        # A term after a repetition: a class, an anchor, a group.
        (f"(?:ab){{{HALF - 1}}}ab", f"(?:ab){{{HALF - 1}}}abc"),
        (f"(?:ab){{{HALF - 1}}}a$", f"(?:ab){{{HALF - 1}}}a^$"),
        (f"(?:ab){{{HALF - 1}}}(?:ab)", f"(?:ab){{{HALF - 1}}}(?:abc)"),
        # An option after one at the bound: the split and the jump count too.
        (f"(?:ab){{{HALF - 1}}}|", f"(?:ab){{{HALF - 1}}}|a"),
        (f"(?:(?:ab){{{HALF - 2}}}|ab)", f"(?:(?:ab){{{HALF - 2}}}|abc)"),
        # Empty options at the end of the pattern or of a group, one or more: each counts two.
        (f"(?:ab){{{HALF - 1}}}|", f"(?:ab){{{HALF - 1}}}a|"),
        (f"(?:ab){{{HALF - 2}}}||", f"(?:ab){{{HALF - 2}}}a||"),
        (f"(?:ab){{{HALF - 2}}}||", f"(?:ab){{{HALF - 2}}}|||"),
        (f"(?:ab){{{HALF - 1}}}(?:|)", f"(?:ab){{{HALF - 1}}}(?:||)"),
        (f"(?:ab){{{HALF - 1}}}(?:)(?:|)", f"(?:ab){{{HALF - 1}}}(?:a|)"),
        # A repetition of a class is one instruction.
        (f"(?:ab){{{HALF - 1}}}a*b", f"(?:ab){{{HALF - 1}}}a*bc"),
        # The options so far all count.
        (f"(?:ab){{{HALF - 3}}}|a|a", f"(?:ab){{{HALF - 3}}}|a|ab"),
        # A loop over a large item counts the item.
        (f"(?:(?:ab){{{HALF - 1}}})*", f"(?:(?:ab){{{HALF - 1}}})*a"),
        (
            f"(?:(?:(?:ab){{{MAX_PROGRAM // 4 - 2}}})*){{2}}",
            f"(?:(?:(?:ab){{{MAX_PROGRAM // 4}}})*){{2}}",
        ),
        # Nested repetitions multiply.
        ("(?:(?:ab){400}){250}", "(?:(?:ab){400}){251}"),
    ],
)
def test_a_program_beyond_the_bound_is_portable_and_not_matched(accepted: str, beyond: str) -> None:
    within = compile_portable(accepted)
    assert size(within) <= MAX_PROGRAM
    assert _sizes(within.tree)[id(within.tree)] == size(within)
    beyond_tree = parse_portable(beyond)
    assert _sizes(beyond_tree)[id(beyond_tree)] == MAX_PROGRAM + 1
    # Past the bound, the pattern is read as any other: only matching it fails, with the bound.
    compiled = compile_portable(beyond)
    assert compiled.tree == parse_portable(beyond)
    with pytest.raises(PatternTooLargeError) as raised:
        compiled.search("ab")
    assert str(raised.value) == TOO_LARGE
    assert raised.value.limit == MAX_PROGRAM
    assert not isinstance(raised.value, NotPortableError)
    with pytest.raises(PatternTooLargeError):
        compile_program(compiled.tree)
    with pytest.raises(PatternTooLargeError):
        assert compiled.python
    assert within.python


def test_a_repetition_of_an_empty_item_needs_no_instruction_whatever_its_count() -> None:
    for pattern in [f"^(?:){{{MAX_PROGRAM + 1}}}$", f"^(?:(?:){{300}}){{{MAX_PROGRAM + 1}}}$"]:
        compiled = compile_portable(pattern)
        assert size(compiled) == 2
        assert compiled.search("")
        assert not compiled.search("a")


def test_the_instructions_of_a_program() -> None:
    char, run, split, jump, start, end, match = range(7)
    a, b = ((0x61, 0x61),), ((0x62, 0x62),)
    program = compile_program(parse_portable("^(?:a|b)+a{2,}$"))
    assert program.ops == (start, split, char, jump, char, split, run, end, match)
    assert program.targets == (0, 4, 0, 5, 0, 1, 0, 0, 0)
    assert program.sets == ((), (), a, (), b, (), a, (), ())
    assert program.lows == (0, 0, 0, 0, 0, 0, 2, 0, 0)
    assert program.highs == (None, None, None, None, None, None, None, None, None)
    counted = compile_program(parse_portable("(?:ab){1,2}a{3}"))
    assert counted.ops == (char, char, split, char, char, run, match)
    assert counted.targets == (0, 0, 5, 0, 0, 0, 0)
    assert (counted.lows[5], counted.highs[5]) == (3, 3)
    star = compile_program(parse_portable("(?:ab)*"))
    assert star.ops == (split, char, char, jump, match)
    assert star.targets == (4, 0, 0, 0, 0)


@pytest.mark.parametrize(
    ("pattern", "matching", "not_matching"),
    [
        # Counts beyond the most are dropped; at the most, nothing is.
        ("^a{2,4}$", ["aa", "aaa", "aaaa"], ["", "a", "aaaaa", "aaaaaaaa"]),
        ("^a{2,4}b", ["aab", "aaaab"], ["ab", "aaaaab"]),
        ("^a{0}b", ["b"], ["ab"]),
        ("^a{1}b", ["ab"], ["b", "aab"]),
        # Counts from the least on are kept as one, and go on alike.
        ("^a{2,}b", ["aab", "aaab", "a" * 40 + "b"], ["b", "ab", "aa"]),
        ("^a{3,}$", ["aaa", "a" * 9], ["aa"]),
        ("^a{0,}b", ["b", "aaab"], ["aaa"]),
        ("^.{1,}$", ["a", "abc"], ["", "a\n"]),
        # A run that a thread reaches again at the same position, with other counts.
        ("a+b", ["ab", "xaab"], ["a", "b"]),
        ("a{2}b", ["aab", "aaab"], ["ab", "aba"]),
        ("(?:a|b)c{2,3}", ["acc", "bccc", "xbcc"], ["ac", "bcbc"]),
        ("^(?:ab?){2}$", ["aa", "aba", "abab"], ["a", "abb"]),
        # Large counts on long texts: the oldest thread reaches the most, and is dropped beyond.
        ("^a{2,5000}$", ["a" * 5000, "aa"], ["a" * 5001, "a"]),
        ("^a{4999,5000}b", ["a" * 4999 + "b", "a" * 5000 + "b"], ["a" * 4998 + "b"]),
        ("a{4999,5000}b", ["a" * 6000 + "b"], ["a" * 4998 + "b", "a" * 6000]),
        ("^(?:a{1,5000}b)+$", ["ab" * 300, "a" * 5000 + "b" + "ab"], ["a" * 5001 + "b", "b"]),
        ("^a{0,5000}a{2,}$", ["aa", "a" * 9000], ["a"]),
        # Runs side by side, unbounded and bounded, in either order: each is kept to its own count.
        ("^(?:a*b|a{1}c)", ["ac", "aab", "b"], ["aac", "c"]),
        ("^(?:a{1}c|a*b)", ["ac", "aab", "b"], ["aac", "c"]),
        ("^(?:a*b|x{2}c)", ["xxc", "aab"], ["xxxc", "xac"]),
        ("^(?:x{2}c|a*b)", ["xxc", "aab"], ["xxxc", "xac"]),
        # A count no text reaches.
        (f"a{{{2**63}}}", [], ["a" * 100]),
        (f"^a{{0,{2**63}}}$", ["", "a" * 100], ["b"]),
        # Anchors at the start, at the end, and both on an empty text.
        ("^|$", ["", "ab"], []),
        ("$", ["", "a"], []),
        ("a^", [], ["a", "aa"]),
        ("$a", [], ["a"]),
        ("^$", [""], ["a"]),
        ("a$|^b", ["ba", "bc", "ca"], ["ab", "cb"]),
        ("a*b", ["b", "aab"], ["a", ""]),
    ],
)
def test_the_program_reads_runs_and_anchors(
    pattern: str, matching: list[str], not_matching: list[str]
) -> None:
    compiled = compile_portable(pattern)
    for text in matching:
        assert compiled.search(text), text
        assert re.search(compiled.python, text), text
    for text in not_matching:
        assert not compiled.search(text), text
        assert not re.search(compiled.python, text), text


@pytest.mark.parametrize(
    ("pattern", "text", "matches"),
    [
        ("^a{3}$", "aaa", True),
        ("^a{3}$", "aa", False),
        ("^a{3}$", "aaaa", False),
        ("^a{0,2}b", "aab", True),
        ("^a{0,2}b", "aaab", False),
        ("^a{2,}b", "ab", False),
        ("^a{2,}b", "aaaaab", True),
        ("^(?:a{2}b)*$", "aabaab", True),
        ("^(?:a{2}b)*$", "aabab", False),
        ("^(?:a{1,2}|b)+$", "abaab", True),
        ("x[^a]{0,1}y", "xay", False),
        ("x[^a]{0,1}y", "xby", True),
        ("^(?:a|ab)(?:c|bcd)$", "abcd", True),
        ("^(?:a|ab)(?:c|bcd)$", "abc", True),
        ("^(?:a|ab)(?:c|bcd)$", "abd", False),
        ("a(?:b{0}|c)", "ab", True),
        ("^a{0}$", "a", False),
        ("^a{2}?$", "", False),
    ],
)
def test_the_program_matches_counts_and_choices(pattern: str, text: str, matches: bool) -> None:
    assert compile_portable(pattern).search(text) is matches
    assert (re.search(to_python(parse_portable(pattern)), text) is not None) is matches


def test_a_pattern_that_re_backtracks_on_is_matched_at_once() -> None:
    # ``re`` takes tens of seconds on the first: every way of leaving out 30 optional letters.
    assert compile_portable("^(?:a?){30}a{30}$").search("a" * 30)
    assert not compile_portable("^(?:a?){30}a{30}$").search("a" * 29)
    assert compile_portable("^(?:a?){30}a{30}$").search("a" * 60)
    assert not compile_portable("^(?:a?){30}a{30}$").search("a" * 61)
