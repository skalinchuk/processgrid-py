"""JSON pointers (RFC 6901): the location of a value inside JSON data.

A pointer is a string of reference tokens, each preceded by ``/``; the empty string is the whole
document. Inside a token ``~`` is written ``~0`` and ``/`` is written ``~1``.
"""

import re
from collections.abc import Iterable

_POINTER = re.compile(r"(/([^/~]|~[01])*)*")


def escape(token: str | int) -> str:
    """Return ``token`` escaped for use as one reference token of a pointer.

    An integer is an index into an array and is written in decimal.
    """
    if isinstance(token, int):
        if token < 0:
            raise ValueError(f"an array index is not negative, got {token}")
        return str(token)
    return token.replace("~", "~0").replace("/", "~1")


def unescape(token: str) -> str:
    """Return the member name or index that the escaped reference token ``token`` stands for."""
    return token.replace("~1", "/").replace("~0", "~")


def join(tokens: Iterable[str | int]) -> str:
    """Return the pointer made of ``tokens``, escaping each; no tokens is the empty pointer."""
    return "".join("/" + escape(token) for token in tokens)


def child(pointer: str, token: str | int) -> str:
    """Return the pointer of the member or item ``token`` of the value at ``pointer``."""
    return f"{pointer}/{escape(token)}"


def is_pointer(text: str) -> bool:
    """Whether ``text`` is a well-formed JSON pointer."""
    return _POINTER.fullmatch(text) is not None


def split(pointer: str) -> tuple[str, ...]:
    """Return the unescaped reference tokens of ``pointer``.

    Raises ``ValueError`` when ``pointer`` is not a well-formed JSON pointer: it does not begin
    with ``/``, or holds a ``~`` that is not followed by ``0`` or ``1``.
    """
    if not is_pointer(pointer):
        raise ValueError(f"not a JSON pointer: {pointer!r}")
    if pointer == "":
        return ()
    return tuple(unescape(token) for token in pointer[1:].split("/"))
