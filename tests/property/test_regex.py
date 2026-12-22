"""Laws of portable regular expressions."""

import re

from hypothesis import given, settings
from hypothesis import strategies as st

from processgrid.core.schema.regex import compile_portable

SYNTAX = frozenset("^$\\.*+?()[]{}|/")

texts = st.text(st.characters(codec="utf-8"), max_size=20)


def escaped(text: str) -> str:
    """Return a portable pattern that matches ``text`` literally."""
    return "".join("\\" + char if char in SYNTAX else char for char in text)


@given(texts, texts, texts)
def test_a_literal_pattern_is_found_wherever_it_is(before: str, text: str, after: str) -> None:
    assert compile_portable(escaped(text)).search(before + text + after)


@given(texts, texts)
def test_an_anchored_literal_matches_only_its_own_text(text: str, other: str) -> None:
    anchored = compile_portable("^" + escaped(text) + "$")
    assert anchored.search(text)
    assert anchored.search(other) is (other == text)


@given(st.text(st.characters(codec="utf-8"), max_size=20))
def test_dot_star_matches_a_text_without_line_terminators(text: str) -> None:
    whole = compile_portable("^.*$")
    assert whole.search(text) is not any(char in "\n\r\u2028\u2029" for char in text)


_QUANTIFIERS = ["*", "+", "?", "{0}", "{1}", "{2}", "{0,1}", "{0,2}", "{1,3}", "{2,}", "{0,}"]
"""Every form of quantifier: ``*``, ``+``, ``?``, ``{m}``, ``{m,}`` and ``{m,n}``."""

_ATOMS = [
    *"ab1 .",
    "",
    "^",
    "$",
    "\\.",
    "\\n",
    "\\x61",
    "\\u0062",
    "\\d",
    "\\D",
    "\\w",
    "\\W",
    "\\s",
    "\\S",
    "[ab]",
    "[^a]",
    "[a-c1]",
    "[^\\s\\d]",
    "[-a]",
    "[\\w.]",
]
"""Literals, escapes, classes and anchors: ``^`` and ``$`` are repeated only inside a group."""


_GROUPS = st.sampled_from(["(", "(?:"])
_QUANTIFIED = st.tuples(st.sampled_from(_QUANTIFIERS), st.booleans()).map(
    lambda pair: pair[0] + ("?" if pair[1] else "")
)
"""A quantifier, greedy or lazy."""


def _joined(inner: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    """Patterns made of smaller ones without a quantifier: sequences and groups of options."""
    return st.lists(inner, min_size=2, max_size=3).map("".join) | st.tuples(
        _GROUPS, st.lists(inner, min_size=2, max_size=3)
    ).map(lambda pair: f"{pair[0]}{'|'.join(pair[1])})")


def _quantified(inner: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    """``inner`` alone, or in a group with a quantifier."""
    return inner | st.tuples(_GROUPS, inner, _QUANTIFIED).map(
        lambda parts: f"{parts[0]}{parts[1]}){parts[2]}"
    )


def _nested(inner: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    """Patterns of ``inner`` joined, with one more level of quantifiers at most."""
    quantified = _quantified(inner)
    return quantified | _joined(quantified)


# Quantifiers are nested two deep at most: deeper, ``re`` can take minutes on a text of ten
# characters, while the matcher under test does not.
_patterns = _nested(_nested(st.sampled_from(_ATOMS) | _joined(st.sampled_from(_ATOMS))))
_texts = st.text(st.sampled_from("ab1 .\n\r\u2028_-"), max_size=10)


@settings(max_examples=2000)
@given(_patterns, _texts)
def test_the_program_matches_as_re_matches_the_same_meaning(pattern: str, text: str) -> None:
    # The pattern written for ``re`` from the tree is the reference of the profile's meaning; the
    # patterns and texts are small, so that ``re`` takes no long time on them.
    compiled = compile_portable(pattern)
    assert compiled.search(text) is (re.search(compiled.python, text) is not None), (pattern, text)
