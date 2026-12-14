"""Writing diagnostics: one line each for a reader, or a JSON array of the diagnostic format.

A line for a reader names the source, the position (the JSON pointer after ``#``, and the code
points of a span in brackets), the code, the severity and the message::

    skills/quote.yaml#/spec/steps/price[4:9]: PGV031 error: the message

A diagnostic without a source is written with ``-`` in its place. The JSON form is an array whose
every item is the diagnostic's ``to_json``, valid under the specification's
``diagnostic.schema.json``; numbers keep the exact value they were read with.

Both forms write text through ``printable``: the name of a file that is not UTF-8 holds the bytes
it cannot decode as lone surrogates, which no output can encode, so each is written as an escape,
the same in both forms.
"""

import json
import re
from collections.abc import Sequence
from decimal import Decimal

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import SEVERITIES, Diagnostic

_SURROGATE = re.compile("[\ud800-\udfff]")

_UNDECODED = range(0xDC80, 0xDD00)
"""The surrogates that stand for the bytes 0x80 to 0xFF a file name could not decode."""


def _escape(match: re.Match[str]) -> str:
    code = ord(match.group())
    if code in _UNDECODED:
        return f"\\x{code - 0xDC00:02x}"
    return f"\\u{code:04x}"


def printable(text: str) -> str:
    r"""Return ``text`` with every lone surrogate written as an escape, so that any output takes it.

    A byte that a file name could not decode, read as a surrogate from U+DC80 to U+DCFF, is written
    ``\xNN`` with the byte in hexadecimal, as Python writes bytes; any other surrogate
    ``\uNNNN``. Every other character is kept.
    """
    return _SURROGATE.sub(_escape, text)


def line(diagnostic: Diagnostic) -> str:
    """Return the line that tells a reader about ``diagnostic``."""
    span = diagnostic.span
    where = "" if span is None else f"[{span.start}:{span.end}]"
    source = diagnostic.source or "-"
    return printable(
        f"{source}#{diagnostic.pointer}{where}: "
        f"{diagnostic.code} {diagnostic.severity}: {diagnostic.message}"
    )


def summary(diagnostics: Sequence[Diagnostic], documents: int) -> str:
    """Return the closing line for a reader: the documents read and the findings by severity.

    For example ``documents 3, errors 1, warnings 0, infos 2``.
    """
    counts = [
        f"{severity}s {sum(d.severity == severity for d in diagnostics)}" for severity in SEVERITIES
    ]
    return f"documents {documents}, " + ", ".join(counts)


def dump_json(value: JsonValue) -> str:
    """Return JSON data as JSON text on one line; a number keeps its exact value."""
    if isinstance(value, dict):
        return "{" + ", ".join(f"{dump_json(k)}: {dump_json(v)}" for k, v in value.items()) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(dump_json(item) for item in value) + "]"
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, str):
        # Text is written as it is, not escaped to ASCII, but for its lone surrogates.
        return json.dumps(
            printable(value), ensure_ascii=False
        )  # pragma: no mutate - None is false, as False is
    # null, booleans and integers, as the standard library writes them.
    return json.dumps(value)


def as_json(diagnostics: Sequence[Diagnostic]) -> str:
    """Return the diagnostics as a JSON array, one diagnostic to a line."""
    if not diagnostics:
        return "[]"
    items = ",\n".join("  " + dump_json(d.to_json()) for d in diagnostics)
    return "[\n" + items + "\n]"
