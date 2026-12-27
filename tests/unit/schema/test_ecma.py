"""Regular expressions of ECMA-262 with the flag ``u``: what they match, and what is not one."""

import re

import pytest

from processgrid.core.schema.ecma import (
    InvalidPatternError,
    UnsupportedPatternError,
    _Parser,  # pyright: ignore[reportPrivateUsage] - the guard against a parser that is stuck
    translate,
)

NBSP = "\u00a0"
EMOJI = "\U0001f600"


def matches(pattern: str, text: str) -> bool:
    return re.search(translate(pattern), text) is not None


@pytest.mark.parametrize(
    ("pattern", "text", "found"),
    [
        # Lookaround of every kind, at any length.
        ("^(?=a)a", "a", True),
        ("^(?=a)a", "b", False),
        ("^(?!a)", "a", False),
        ("^(?!a)", "b", True),
        ("(?<=P)a", "Paris", True),
        ("(?<=P)a", "a", False),
        ("(?<!P)a", "Paris", False),
        ("(?<!P)a", "a", True),
        # The anchors are the start and the end of the input.
        ("^a$", "a", True),
        ("^a$", "a\n", False),
        ("^a$", "b\na", False),
        ("a", "bab", True),
        ("", "", True),
        # The class escapes and the dot.
        ("^\\d$", "7", True),
        ("^\\d$", "\u0663", False),
        ("^\\D$", "\u0663", True),
        ("^\\D$", "7", False),
        ("^\\w$", "_", True),
        ("^\\w$", "\u00e9", False),
        ("^\\W$", "\u00e9", True),
        ("^\\W$", "Z", False),
        ("^\\s$", NBSP, True),
        ("^\\s$", "\u2003", True),
        ("^\\s$", "\ufeff", True),
        ("^\\s$", "\u2028", True),
        ("^\\s$", "\u0085", False),
        ("^\\S$", "\u0085", True),
        ("^\\S$", NBSP, False),
        ("^.$", EMOJI, True),
        ("^.$", "\r", False),
        ("^.$", "\u2029", False),
        ("^.$", "\u0085", True),
        ("^..$", EMOJI, False),
        # Word boundaries are ASCII.
        ("\\bcat\\b", "a cat", True),
        ("\\bcat\\b", "concatenate", False),
        ("\\Bcat\\B", "concatenate", True),
        ("\\b\u00e9", "\u00e9", False),
        # Escapes of characters.
        ("^\\f\\n\\r\\t\\v$", "\f\n\r\t\v", True),
        ("^\\cJ\\cj$", "\n\n", True),
        ("^\\0$", "\0", True),
        ("^\\x41\\x6a$", "Aj", True),
        ("^\\u0041$", "A", True),
        ("^\\u{1F600}$", EMOJI, True),
        ("^\\u{41}$", "A", True),
        ("^\\uD83D\\uDE00$", EMOJI, True),
        ("^\\uD83D$", "\ud83d", True),
        ("^\\uDE00$", "\ude00", True),
        ("^\\uD83D\\u0041$", "\ud83dA", True),
        ("^\\^\\$\\\\\\.\\*\\+\\?\\(\\)\\[\\]\\{\\}\\|\\/$", "^$\\.*+?()[]{}|/", True),
        # Classes.
        ("^[a-c]$", "b", True),
        ("^[a-c]$", "d", False),
        ("^[^a-c]$", "d", True),
        ("^[^a-c]$", "a", False),
        ("^[]$", "", False),
        ("[]", "a", False),
        ("^[^]$", "\n", True),
        ("^[\\d-]$", "-", True),
        ("^[-a]$", "-", True),
        ("^[a-]$", "-", True),
        ("^[\\-]$", "-", True),
        ("^[\\b]$", "\b", True),
        ("^[\\s\\d]+$", "1 2" + NBSP, True),
        ("^[\\S]$", NBSP, False),
        ("^[\\u{1F600}-\\u{1F601}]$", EMOJI, True),
        ("^[\\x41-\\x43]$", "B", True),
        ("^[[]$", "[", True),
        ("^[{}]+$", "{}", True),
        ("^[\\cA]$", "\x01", True),
        ("^[\\0]$", "\0", True),
        ("^[\\]]$", "]", True),
        ("^[a-a]$", "a", True),
        ("^[\\p{Lu}]$", "\u00c1", True),
        # Properties.
        ("^\\p{Lu}$", "\u00c1", True),
        ("^\\p{Lu}$", "\u00e1", False),
        ("^\\p{L}$", "\u00e1", True),
        ("^\\p{Letter}$", "\u00e1", True),
        ("^\\p{LC}$", "\u01c5", True),
        ("^\\p{Cased_Letter}$", "\u02b0", False),
        ("^\\p{gc=Nd}$", "\u0663", True),
        ("^\\p{General_Category=Decimal_Number}$", "\u0663", True),
        ("^\\p{digit}$", "7", True),
        ("^\\P{N}$", "7", False),
        ("^\\P{N}$", "x", True),
        ("^\\p{Cn}$", "\U000e0fff", True),
        ("^\\p{Co}$", "\ue000", True),
        ("^\\p{Cs}$", "\ud800", True),
        ("^\\p{Any}$", "\U0010ffff", True),
        ("^\\p{ASCII}$", "\x7f", True),
        ("^\\p{ASCII}$", "\x80", False),
        ("^\\p{Assigned}$", "a", True),
        ("^\\p{Assigned}$", "\U000e0fff", False),
        # Quantifiers.
        ("^a*$", "", True),
        ("^a+$", "", False),
        ("^a?$", "aa", False),
        ("^a{2}$", "aa", True),
        ("^a{2}$", "aaa", False),
        ("^a{2,}$", "aaaa", True),
        ("^a{2,3}$", "aaaa", False),
        ("^(?:ab)+$", "abab", True),
        ("^a+?$", "aaa", True),
        ("^(a{2,3}?)", "aaa", True),
        # Groups and backreferences.
        ("^(a)\\1$", "aa", True),
        ("^(a)\\1$", "ab", False),
        ("^(a)?b\\1$", "b", True),
        ("^\\1(a)$", "a", True),
        ("^(a\\1)$", "a", True),
        ("^(a(b)\\1\\2)$", "abb", True),
        ("^(?<o>a\\k<o>)$", "a", True),
        ("^(?<first>a)\\k<first>$", "aa", True),
        ("^(?<first>a)\\k<first>$", "ab", False),
        ("^(?<$x_\u00e9\u200d>a)\\k<$x_\u00e9\u200d>$", "aa", True),
        ("^(?<\\u0061b>a)\\k<ab>$", "aa", True),
        ("^(?<\\u{61}>a)\\k<a>$", "aa", True),
        ("^(?<a>x)(y)\\2$", "xyy", True),
        ("^a|b$", "b", True),
        ("^(?:a|)$", "", True),
        ("^(?<$>a)\\k<$>$", "aa", True),
        ("^(?<_>a)\\k<_>$", "aa", True),
        ("^(?<a\u200c\u200d>x)\\k<a\u200c\u200d>$", "xx", True),
        ("^(?<a>x)(?<b>y)\\k<b>$", "xyy", True),
        ("^(?<a>x)(?<b>y)\\k<b>$", "xyx", False),
        ("^(a)\\1:$", "aa:", True),
        ("^\\u{1f600}$", EMOJI, True),
        ("^\\uD83D\\uDE00a$", EMOJI + "a", True),
        ("^\\x6A\\x4a$", "jJ", True),
        ("^\\0a$", "\0a", True),
        ("^\\0:$", "\0:", True),
        ("^\\p{Lu}$", "\u0101", False),
        ("^\\p{Lu}$", "\u0100", True),
        ("^\\p{Lu}$", "\u0102", True),
        ("^\\p{Any}$", "\0", True),
        ("^\\p{ASCII}$", "\0", True),
        ("^\\ca\\cz\\cA\\cZ$", "\x01\x1a\x01\x1a", True),
        ("^\\0\u0663$", "\0\u0663", True),
        ("^\\xFf$", "\xff", True),
        ("^\\u{10FFFF}$", "\U0010ffff", True),
        ("^\\uDC00\\uDC00$", "\udc00\udc00", True),
        ("^\\uD83D\\uDE00$", "\ud83d\ude00", False),
        ("^(a)\\1A$", "aaA", True),
        ("^a{2,2}$", "aa", True),
        ("^a{1000000000}", "a", False),
        ("^a{0000000000002}$", "aa", True),
        ("^(?<a1>x)\\k<a1>$", "xx", True),
        ("^[^\\x00-\\u{10FFFE}]$", "\U0010ffff", True),
        ("^[^\\x00-\\u{10FFFE}]$", "a", False),
    ],
)
def test_a_pattern_matches_as_ecma_262_says(pattern: str, text: str, found: bool) -> None:
    assert matches(pattern, text) is found


@pytest.mark.parametrize(
    ("pattern", "reason", "position"),
    [
        ("(", "')' is expected", 1),
        ("(?:a", "')' is expected", 4),
        ("(?=a", "')' is expected", 4),
        ("a)", "')' closes no group", 1),
        ("{", "'{' cannot stand here", 0),
        ("a{", "a '{' that is not a quantifier", 1),
        ("a{1", "a '{' that is not a quantifier", 1),
        ("a{,1}", "a '{' that is not a quantifier", 1),
        ("}", "'}' cannot stand here", 0),
        ("]", "']' cannot stand here", 0),
        ("*", "'*' cannot stand here", 0),
        ("+a", "'+' cannot stand here", 0),
        ("?", "'?' cannot stand here", 0),
        ("a**", "'*' cannot stand here", 2),
        ("a{2}{3}", "'{' cannot stand here", 4),
        ("a|*", "'*' cannot stand here", 2),
        ("^*", "an assertion cannot be repeated", 0),
        ("$+", "an assertion cannot be repeated", 0),
        ("\\b?", "an assertion cannot be repeated", 0),
        ("\\B{2}", "an assertion cannot be repeated", 0),
        ("x(?=a)*", "an assertion cannot be repeated", 1),
        ("(?!a){1,}", "an assertion cannot be repeated", 0),
        ("(?<=a)+", "an assertion cannot be repeated", 0),
        ("(?<!a)?", "an assertion cannot be repeated", 0),
        ("a{3,2}", "a quantifier whose maximum is below its minimum", 1),
        ("\\a", "the escape '\\a' is not one of ECMA-262", 0),
        ("x\\-", "the escape '\\-' is not one of ECMA-262", 1),
        ("\\e", "the escape '\\e' is not one of ECMA-262", 0),
        ("\\", "the escape '\\' is not one of ECMA-262", 0),
        ("\\00", "an octal escape", 0),
        ("\\09", "an octal escape", 0),
        ("\\01", "an octal escape", 0),
        ("\\c", "'\\c' is not followed by a letter", 0),
        ("\\c1", "'\\c' is not followed by a letter", 0),
        ("\\c[", "'\\c' is not followed by a letter", 0),
        ("\\c`", "'\\c' is not followed by a letter", 0),
        ("\\c{", "'\\c' is not followed by a letter", 0),
        ("\\c@", "'\\c' is not followed by a letter", 0),
        ("\\x4", "'\\x' needs two hexadecimal digits", 0),
        ("\\xg0", "'\\x' needs two hexadecimal digits", 0),
        ("\\u12", "'\\u' needs four hexadecimal digits or a code point in braces", 0),
        ("a\\u{}", "'\\u' needs four hexadecimal digits or a code point in braces", 1),
        ("\\u{110000}", "a code point beyond U+10FFFF", 0),
        ("\\1", "no group 1", 0),
        ("(a)\\2", "no group 2", 3),
        ("(a)\\10", "no group 10", 3),
        ("(a)\\" + "9" * 5000, "no group " + "9" * 5000, 3),
        ("\\k", "'\\k' is not followed by a group name", 0),
        ("\\k<a>", "no group is named a", 0),
        ("(?<a>x)\\k<b>", "no group is named b", 7),
        ("(?<ab>x)\\k<b>", "no group is named b", 8),
        ("(?<a>x)\\k<a", "a group name is not closed", 7),
        ("[\\p{Foo}]", "no property Foo", 1),
        ("(?<>a)", "a group name is empty", 4),
        ("(?<a", "a group name is not closed", 0),
        ("(?<1a>x)", "a group name is not an identifier", 3),
        ("(?<a-b>x)", "a group name is not an identifier", 4),
        ("(?<\u200dx>a)", "a group name is not an identifier", 3),
        ("(?<\\x61>a)", "only a Unicode escape can stand in a group name", 3),
        ("(?P<n>a)", "an unknown kind of group", 1),
        ("(?#c)", "an unknown kind of group", 1),
        ("[a", "a class is not closed", 2),
        ("[", "a class is not closed", 1),
        ("[z-a]", "a range out of order", 1),
        ("[\\d-z]", "a range of a class escape", 1),
        ("[a-\\d]", "a range of a class escape", 1),
        ("[a-\\p{L}]", "a range of a class escape", 1),
        ("[\\1]", "the escape '\\1' is not one of ECMA-262 in a class", 1),
        ("[\\k]", "the escape '\\k' is not one of ECMA-262 in a class", 1),
        ("[\\B]", "the escape '\\B' is not one of ECMA-262 in a class", 1),
        ("\\p", "a property escape is not '{name}' or '{name=value}'", 0),
        ("\\p{}", "a property escape is not '{name}' or '{name=value}'", 0),
        ("\\p{L", "a property escape is not '{name}' or '{name=value}'", 0),
        ("\\p{Foo}", "no property Foo", 0),
        ("x\\P{gc=Foo}", "no property gc=Foo", 1),
        ("\\p{Lu=Lu}", "no property Lu=Lu", 0),
        ("\\p{Script=}", "a property escape is not '{name}' or '{name=value}'", 0),
        ("[\\P{Any}-a]", "a range of a class escape", 1),
        ("[a-", "a class is not closed", 3),
        ("\\X", "the escape '\\X' is not one of ECMA-262", 0),
        ("\\\u0663", "the escape '\\\u0663' is not one of ECMA-262", 0),
        ("(?<a1>x)(?<1>y)", "a group name is not an identifier", 11),
        ("(?<a\\u0031\\u002d>x)", "a group name is not an identifier", 10),
    ],
)
def test_what_is_not_a_pattern_of_ecma_262_is_refused(
    pattern: str, reason: str, position: int
) -> None:
    with pytest.raises(InvalidPatternError) as caught:
        translate(pattern)
    assert (caught.value.reason, caught.value.position) == (reason, position)
    assert str(caught.value) == f"{reason} at {position}"


@pytest.mark.parametrize(
    ("pattern", "message"),
    [
        (
            "(?<=a|bc)x",
            "the pattern cannot be matched here: look-behind requires fixed-width pattern",
        ),
        ("\\p{Script=Greek}", "the property Script=Greek of scripts is not supported"),
        ("\\p{sc=Latn}", "the property sc=Latn of scripts is not supported"),
        (
            "\\p{Script_Extensions=Latn}",
            "the property Script_Extensions=Latn of scripts is not supported",
        ),
        ("\\p{scx=Latn}", "the property scx=Latn of scripts is not supported"),
        ("\\p{Alphabetic}", "the binary property Alphabetic is not supported"),
        ("\\P{White_Space}", "the binary property White_Space is not supported"),
        ("(?<a>x)|(?<a>y)", "the group name a is used twice"),
        ("(?i:a)", "a group with modifiers of flags is not supported"),
        ("(?-i:a)", "a group with modifiers of flags is not supported"),
        ("(?ims-ims:a)", "a group with modifiers of flags is not supported"),
        ("a{4294967295}", "a count beyond what this engine repeats"),
        ("a{1,4294967295}", "a count beyond what this engine repeats"),
        ("a{" + "1" * 5000 + "}", "a count beyond what this engine repeats"),
        ("a{1," + "1" * 5000 + "}", "a count beyond what this engine repeats"),
    ],
)
def test_a_valid_pattern_this_engine_cannot_match_is_unsupported(
    pattern: str, message: str
) -> None:
    with pytest.raises(UnsupportedPatternError) as caught:
        translate(pattern)
    assert str(caught.value) == message


def test_the_largest_count_is_repeated() -> None:
    assert translate("a{4294967294}") == "(?a)(?:[\\U00000061]){4294967294}"
    assert translate("a{0,4294967294}?") == "(?a)(?:[\\U00000061]){0,4294967294}?"


@pytest.mark.parametrize(
    ("pattern", "written"),
    [
        ("a", "(?a)[\\U00000061]"),
        ("[a-cd]", "(?a)[\\U00000061-\\U00000064]"),
        ("[a-ce-f]", "(?a)[\\U00000061-\\U00000063\\U00000065-\\U00000066]"),
        ("[b-ca-d]", "(?a)[\\U00000061-\\U00000064]"),
        ("[ac]", "(?a)[\\U00000061\\U00000063]"),
        ("[^\\x00-\\u{10FFFF}]", "(?a)(?!)"),
        ("[^b-\\u{10FFFF}]", "(?a)[\\U00000000-\\U00000061]"),
        ("[^\\x00-a]", "(?a)[\\U00000062-\\U0010ffff]"),
        ("[^]", "(?a)[\\U00000000-\\U0010ffff]"),
        ("[]", "(?a)(?!)"),
        ("\\d", "(?a)[\\U00000030-\\U00000039]"),
        ("^$", "(?a)\\A\\Z"),
        ("a*?", "(?a)(?:[\\U00000061])*?"),
        ("(a)", "(?a)([\\U00000061])"),
        ("(?:a)", "(?a)(?:[\\U00000061])"),
        ("(?<n>a)\\k<n>", "(?a)([\\U00000061])(?(1)(?:\\1)|)"),
        ("a|b", "(?a)[\\U00000061]|[\\U00000062]"),
        ("ab^", "(?a)[\\U00000061][\\U00000062]\\A"),
        (
            "\\p{Zs}",
            "(?a)[\\U00000020\\U000000a0\\U00001680\\U00002000-\\U0000200a\\U0000202f\\U0000205f\\U00003000]",
        ),
        ("\\p{Zl}", "(?a)[\\U00002028]"),
        ("\\uD800\\uDFFF", "(?a)[\\U000103ff]"),
        ("\\udbff\\udc00", "(?a)[\\U0010fc00]"),
        ("\\uDBFF\\uDBFF", "(?a)[\\U0000dbff][\\U0000dbff]"),
        ("\\uD7FF\\uDC00", "(?a)[\\U0000d7ff][\\U0000dc00]"),
        ("\\uDC00\\uDC00", "(?a)[\\U0000dc00][\\U0000dc00]"),
        ("\\uD800\\uE000", "(?a)[\\U0000d800][\\U0000e000]"),
        ("(a)(b)\\2\\1", "(?a)([\\U00000061])([\\U00000062])(?(2)(?:\\2)|)(?(1)(?:\\1)|)"),
        ("\\1(a)", "(?a)(?:)([\\U00000061])"),
    ],
)
def test_the_translation(pattern: str, written: str) -> None:
    assert translate(pattern) == written


def test_a_parser_that_makes_no_progress_is_stopped() -> None:
    parser = _Parser("")
    parser.looks = 64
    with pytest.raises(RuntimeError, match=r"^the parser of patterns makes no progress$"):
        parser.peek()
