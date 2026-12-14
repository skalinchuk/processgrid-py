"""Versions, their precedence, and version ranges as "Version ranges" defines them."""

import pytest

from processgrid.core.validator.versions import Bound, Comparator, Range, Version, parse_range


def v(text: str) -> Version:
    version = Version.parse(text)
    assert version is not None
    return version


def r(text: str) -> Range:
    interval = parse_range(text)
    assert interval is not None
    return interval


@pytest.mark.parametrize(
    "text", ["1.4.0", "2.0.0-rc.1", "0.3.12-beta.2+bench.7", "1.0.0-0.a-b.10", "0.0.0+x"]
)
def test_a_version_is_written_as_it_was_read(text: str) -> None:
    assert str(v(text)) == text


@pytest.mark.parametrize("text", ["01.4.0", "1.4", "v1.4.0", "1.4.0-01", "1.4.0-", "1.4.0+", ""])
def test_what_is_not_a_version_is_refused(text: str) -> None:
    assert Version.parse(text) is None


def test_the_parts_of_a_version() -> None:
    version = v("1.2.3-rc.10+b")
    assert version.release == (1, 2, 3)
    assert version.pre == ("rc", 10)
    assert version.build == "b"


def test_precedence_follows_semantic_versioning() -> None:
    ordered = [
        "1.0.0-0",
        "1.0.0-0.0",
        "1.0.0-1",
        "1.0.0-2",
        "1.0.0-10",
        "1.0.0-alpha",
        "1.0.0-alpha.1",
        "1.0.0-alpha.beta",
        "1.0.0-beta",
        "1.0.0",
        "1.0.1",
        "1.1.0",
        "1.10.0",
        "2.0.0",
    ]
    keys = [v(text).key() for text in ordered]
    assert keys == sorted(keys)
    assert len(set(keys)) == len(keys)


def test_build_metadata_takes_no_part_in_precedence() -> None:
    assert v("1.4.0+a").key() == v("1.4.0+b").key() == v("1.4.0").key()


@pytest.mark.parametrize(
    ("text", "admitted", "refused"),
    [
        ("1.4.0", ["1.4.0", "1.4.0+x"], ["1.4.1", "1.3.9"]),
        ("=1.4.0", ["1.4.0"], ["1.4.1"]),
        ("=1", ["1.0.0", "1.9.9"], ["2.0.0", "0.9.9"]),
        ("=1.2", ["1.2.0", "1.2.9"], ["1.3.0", "1.1.9"]),
        (">=1.2", ["1.2.0", "5.0.0"], ["1.1.9"]),
        ("<1.2", ["1.1.9"], ["1.2.0"]),
        (">1.2.3", ["1.2.4"], ["1.2.3"]),
        (">1", ["2.0.0"], ["1.9.9"]),
        (">1.2", ["1.3.0"], ["1.2.9"]),
        ("<=1.2.3", ["1.2.3"], ["1.2.4"]),
        ("<=1", ["1.9.9"], ["2.0.0"]),
        ("<=1.2", ["1.2.9"], ["1.3.0"]),
        ("~1", ["1.0.0", "1.9.0"], ["2.0.0", "0.9.0"]),
        ("~1.2", ["1.2.0", "1.2.9"], ["1.3.0", "1.1.0"]),
        ("~1.2.3", ["1.2.3", "1.2.9"], ["1.2.2", "1.3.0"]),
        ("^1.2", ["1.2.0", "1.9.0"], ["2.0.0", "1.1.9"]),
        ("^0.3.1", ["0.3.1", "0.3.9"], ["0.4.0", "0.3.0"]),
        ("^0.0.3", ["0.0.3"], ["0.0.4", "0.0.2"]),
        ("^0", ["0.0.0", "0.9.9"], ["1.0.0"]),
        ("^0.0", ["0.0.0", "0.0.9"], ["0.1.0"]),
        ("^2.0.0-rc.1", ["2.0.0-rc.1", "2.0.0-rc.2", "2.5.0"], ["2.0.0-rc.0", "3.0.0"]),
        (">=2.0.0-rc.1 <2.0.0", ["2.0.0-rc.2"], ["2.0.0", "1.9.9"]),
        ("^1.2", [], ["1.3.0-beta.1"]),
        (">=1.0.0 <3.0.0", ["2.0.0"], ["3.0.0", "2.0.0-rc.1"]),
        # A full version is an exact bound: the pre-releases after it are not within it.
        ("=1.2.3-rc.1", ["1.2.3-rc.1"], ["1.2.3-rc.2", "1.2.3"]),
        ("<=1.2.3-rc.1", ["1.2.3-rc.0", "1.0.0"], ["1.2.3-rc.2", "1.2.3"]),
        ("<1.2.3", ["1.2.2"], ["1.2.3"]),
        ("~1.2.3", [], ["1.3.0"]),
    ],
)
def test_a_range_admits_what_its_comparators_and_the_rule_of_pre_releases_admit(
    text: str, admitted: list[str], refused: list[str]
) -> None:
    interval = r(text)
    assert interval.text == text
    assert [interval.admits(v(item)) for item in admitted] == [True] * len(admitted)
    assert [interval.admits(v(item)) for item in refused] == [False] * len(refused)


def test_the_releases_a_range_names_with_pre_releases() -> None:
    assert r(">=2.0.0-rc.1 <3.0.0-a ^1.0.0").named() == frozenset({(2, 0, 0), (3, 0, 0)})


@pytest.mark.parametrize(
    "text",
    [
        "",
        "1.2",
        "1.x",
        "*",
        "1.2.0 - 2.0.0",
        ">= 1.0.0",
        ">=1.0.0  <2.0.0",
        "^1.2.3+b",
        "^01",
        "1||2",
    ],
)
def test_what_is_not_in_the_grammar_is_refused(text: str) -> None:
    assert parse_range(text) is None


@pytest.mark.parametrize(
    ("text", "empty"),
    [
        (">=2.0.0 <1.0.0", True),
        ("<0.0.0", True),
        ("<0.0.1", False),
        (">1.0.0 <1.0.1", True),
        (">1.0.0 <=1.0.1", False),
        (">=1.0.0 <1.0.1", False),
        ("^1", False),
        (">=1.0.0 <1.0.0", True),
        (">=1.0.0 <=1.0.0", False),
        (">1.0.0 >=1.0.0 <=1.0.0", True),
        (">=1.0.0 >1.0.0 <=1.0.0", True),
        ("<1.0.0 <=1.0.0 >=1.0.0", True),
        ("<=1.0.0 <1.0.0 >=1.0.0", True),
        ("<0.0.0-0", True),
        ("<=0.0.0-0", False),
        (">1.0.0-rc.1 <1.0.0-rc.1.0", True),
        (">1.0.0-rc.1 <=1.0.0-rc.1.0", False),
        (">=1.0.0-rc.1 <=1.0.0-rc.1", False),
        (">=1.0.0-rc.1 <1.0.0-rc.1", True),
        # Named, but the bounds lie above every pre-release of 1.0.0.
        (">=1.0.0-rc.1 >1.0.0 <1.0.1", True),
        # The lower bound is a pre-release of another release than the one named.
        (">0.9.0-a <1.0.0-b <1.0.0", False),
        (">2.0.0-a <2.0.0 <1.0.0-b", True),
        # A pre-release as the lower bound: the release itself lies above it.
        (">1.0.0-rc.1 <=1.0.0", False),
        (">1.0.0-rc.1 <1.0.0", False),
        (">1.0.0 <2.0.0-0", False),
        (">1.0.0-0 <1.0.0-0.0", True),
    ],
)
def test_a_range_is_empty_when_no_version_satisfies_it(text: str, empty: bool) -> None:
    assert r(text).is_empty() is empty


def test_bounds_compare_inclusively_or_not() -> None:
    one = v("1.0.0")
    assert Bound(one, inclusive=True).admits_from_below(one)
    assert not Bound(one, inclusive=False).admits_from_below(one)
    assert Bound(one, inclusive=True).admits_from_above(one)
    assert not Bound(one, inclusive=False).admits_from_above(one)
    assert Comparator(None, None, None).admits(one)
