"""The bytes of a document are decoded by their byte order mark, as UTF-8 without one."""

import codecs

import pytest

from processgrid.core.documents.text import decode, lone_surrogate


@pytest.mark.parametrize(
    ("mark", "encoding"),
    [
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF32_BE, "utf-32-be"),
        (codecs.BOM_UTF32_LE, "utf-32-le"),
    ],
)
def test_a_byte_order_mark_names_the_encoding_and_is_removed(mark: bytes, encoding: str) -> None:
    assert decode(mark + "a: é😀".encode(encoding)) == "a: é😀"


def test_without_a_mark_the_text_is_utf_8() -> None:
    assert decode("a: é".encode()) == "a: é"
    assert decode(b"") == ""


def test_a_utf_32_little_endian_mark_is_not_taken_for_utf_16() -> None:
    # The UTF-32 LE mark begins with the UTF-16 LE mark.
    assert decode(codecs.BOM_UTF32_LE + "ab".encode("utf-32-le")) == "ab"


@pytest.mark.parametrize(
    "data",
    [b"\xff\xfe\xfd", b"\xc3", codecs.BOM_UTF16_LE + b"a", codecs.BOM_UTF8 + b"\x80"],
)
def test_bytes_that_are_not_text_in_their_encoding_are_refused(data: bytes) -> None:
    with pytest.raises(UnicodeDecodeError):
        decode(data)


def test_a_lone_surrogate_is_found() -> None:
    assert lone_surrogate("ab\ud800c") == 2
    assert lone_surrogate("\udfff") == 0
    assert lone_surrogate("") is None
    assert lone_surrogate("ab퟿😀") is None
