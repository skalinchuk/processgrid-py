"""The text of a document: bytes decoded by the byte order mark they begin with, UTF-8 otherwise."""

import codecs

# Longest first: the UTF-32 little-endian mark begins with the UTF-16 little-endian one.
_MARKS = (
    (codecs.BOM_UTF32_BE, "utf-32-be"),
    (codecs.BOM_UTF32_LE, "utf-32-le"),
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
)


def decode(data: bytes) -> str:
    """Return the text of ``data`` without its byte order mark.

    Raises ``UnicodeDecodeError`` when the bytes are not text in the encoding they declare.
    """
    for mark, encoding in _MARKS:
        if data.startswith(mark):
            return data[len(mark) :].decode(encoding)
    return data.decode("utf-8")  # pragma: no mutate - codec names are case-insensitive


def lone_surrogate(text: str) -> int | None:
    r"""Return the position of the first code point of ``text`` that is a lone surrogate, if any.

    A string of JSON data is a sequence of Unicode scalar values; a surrogate code point, which an
    escape such as ``\ud800`` can write, is none.
    """
    for position, character in enumerate(text):
        if "\ud800" <= character <= "\udfff":
            return position
    return None
