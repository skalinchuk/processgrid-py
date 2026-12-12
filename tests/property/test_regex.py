"""Laws of portable regular expressions."""

from hypothesis import given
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
