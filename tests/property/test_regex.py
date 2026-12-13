"""Laws of portable regular expressions."""

from hypothesis import given
from hypothesis import strategies as st

from processgrid.core.schema.regex import compile_portable, search_tree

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


def _composed(inner: st.SearchStrategy[str]) -> st.SearchStrategy[str]:
    """Patterns made of smaller ones: sequences, choices and repetitions of every form."""
    quantifiers = st.sampled_from(["*", "+", "?", "{0}", "{2}", "{0,2}", "{1,}", "{2,4}", "{3,}"])
    return (
        st.lists(inner, min_size=2, max_size=3).map("".join)
        | st.lists(inner, min_size=2, max_size=3).map(lambda options: f"({'|'.join(options)})")
        | st.tuples(inner, quantifiers).map(lambda pair: f"(?:{pair[0]}){pair[1]}")
    )


_atoms = st.sampled_from(["a", "b", ".", "[ab]", "[^a]", "\\n", "^", "$", "", "\\d"])
_patterns = st.recursive(_atoms, _composed, max_leaves=8)


@given(_patterns, st.text("ab1\n", max_size=8))
def test_the_tree_is_matched_as_re_matches_it(pattern: str, text: str) -> None:
    compiled = compile_portable(pattern)
    assert search_tree(compiled.tree, text) is compiled.search(text), (pattern, text)
