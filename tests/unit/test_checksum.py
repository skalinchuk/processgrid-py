import re
import zlib

import pytest

from processgrid.core.checksum import MODULUS, checksum


def test_empty_input_is_the_start_value() -> None:
    assert checksum(b"") == 1
    assert checksum(b"", 0x12345678) == 0x12345678


def test_known_vector() -> None:
    assert checksum(b"Wikipedia") == 0x11E60398


def test_modulus_is_the_largest_prime_below_two_to_the_sixteen() -> None:
    assert MODULUS == 65521


def test_sums_wrap_at_the_modulus() -> None:
    data = b"\xff" * 6000
    assert checksum(data) == zlib.adler32(data)


def test_continues_from_a_start_value() -> None:
    first, second = b"hello, ", b"world"
    assert checksum(second, checksum(first)) == checksum(first + second)
    assert checksum(second, 0xABCD1234) == zlib.adler32(second, 0xABCD1234)


LARGEST_START = (65520 << 16) | 65520


@pytest.mark.parametrize("start", [0, 65520, 65520 << 16, LARGEST_START])
def test_accepts_the_bounds_of_the_start_value(start: int) -> None:
    assert checksum(b"x", start) == zlib.adler32(b"x", start)


@pytest.mark.parametrize("start", [-1, -(1 << 16), 65521, 65521 << 16, 1 << 32, 0xFFFFFFFF])
def test_rejects_a_start_value_that_is_not_a_checksum(start: int) -> None:
    with pytest.raises(
        ValueError, match=f"^{re.escape(f'start must be an Adler-32 value, got {start}')}$"
    ):
        checksum(b"x", start)
