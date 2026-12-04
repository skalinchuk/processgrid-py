import zlib

from hypothesis import given
from hypothesis import strategies as st

from processgrid.core.checksum import checksum


def _join(high: int, low: int) -> int:
    return (high << 16) | low


# A valid start value is itself a checksum: both 16-bit halves below the modulus.
halves = st.integers(min_value=0, max_value=65520)
starts = st.builds(_join, halves, halves)


@given(data=st.binary(max_size=4096), start=starts)
def test_matches_the_reference_implementation(data: bytes, start: int) -> None:
    assert checksum(data, start) == zlib.adler32(data, start)


@given(first=st.binary(max_size=1024), second=st.binary(max_size=1024))
def test_checksum_of_a_concatenation_continues_from_the_first_part(
    first: bytes, second: bytes
) -> None:
    assert checksum(first + second) == checksum(second, checksum(first))


@given(data=st.binary(max_size=1024), start=starts)
def test_result_is_a_checksum_with_both_halves_reduced(data: bytes, start: int) -> None:
    value = checksum(data, start)
    assert 0 <= value <= 0xFFFFFFFF
    assert value & 0xFFFF < 65521
    assert value >> 16 < 65521
