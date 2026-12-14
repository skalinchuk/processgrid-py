"""Laws of versions and version ranges."""

from hypothesis import given
from hypothesis import strategies as st

from processgrid.core.validator.versions import Version, parse_range

numbers = st.integers(min_value=0, max_value=3)
identifiers = st.one_of(numbers, st.sampled_from(["a", "b", "rc", "x-1"]))
versions = st.builds(
    Version,
    numbers,
    numbers,
    numbers,
    st.lists(identifiers, max_size=3).map(tuple),
    st.sampled_from(["", "b.1"]),
)
operators = st.sampled_from(["", "=", ">=", "<=", ">", "<", "~", "^"])


@st.composite
def comparators(draw: st.DrawFn) -> str:
    operator = draw(operators)
    version = draw(versions)
    if not operator:
        return str(Version(*version.release, version.pre))
    parts = draw(st.integers(min_value=1, max_value=3))
    text = ".".join(map(str, version.release[:parts]))
    if parts == 3 and version.pre:
        text += "-" + ".".join(map(str, version.pre))
    return operator + text


ranges = st.lists(comparators(), min_size=1, max_size=3).map(" ".join)


@given(versions)
def test_a_version_reads_back_as_it_is_written(version: Version) -> None:
    assert Version.parse(str(version)) == version


@given(versions, versions)
def test_precedence_is_the_order_of_the_keys_and_ignores_build_metadata(
    first: Version, second: Version
) -> None:
    same = first.release == second.release and first.pre == second.pre
    assert (first.key() == second.key()) is same


@given(ranges, st.lists(versions, max_size=20))
def test_an_empty_range_admits_no_version(text: str, candidates: list[Version]) -> None:
    interval = parse_range(text)
    assert interval is not None
    if interval.is_empty():
        assert not any(interval.admits(version) for version in candidates)
    admitted = [version for version in candidates if interval.admits(version)]
    if admitted:
        assert not interval.is_empty()
