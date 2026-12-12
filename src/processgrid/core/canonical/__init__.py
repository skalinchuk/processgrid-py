"""Canonical JSON (RFC 8785) of documents and values.

The JSON Canonicalization Scheme writes a JSON value without whitespace, with the members of every
object sorted by their names as sequences of UTF-16 code units, strings with only the escapes it
names, and every number as ECMAScript writes the IEEE 754 double nearest to it.

A value of the core keeps every number exactly, so a number that does not survive that round
trip (the value of the text written for it differs from its own) has no canonical form: the value
is refused with a diagnostic ``PGV058`` at each such number, as the specification's chapter on
versions requires, so that two different values never share a canonical form.
"""

import math
from dataclasses import dataclass
from decimal import Decimal

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import Diagnostic, Fix, child

NUMBER_NOT_EXACT = "PGV058"
"""A number does not survive the round trip of canonical JSON. Reported at the number."""

# The largest exponent n (value = 0.d1d2... * 10**n) still written without an exponent.
_PLAIN_LIMIT = 21
# The smallest such exponent written as 0.000ddd.
_SMALL_LIMIT = -6

_ESCAPES = {
    '"': '\\"',
    "\\": "\\\\",
    "\b": "\\b",
    "\t": "\\t",
    "\n": "\\n",
    "\f": "\\f",
    "\r": "\\r",
}


@dataclass(frozen=True, slots=True)
class Canonical:
    """The canonical form of a value: UTF-8 bytes, without a byte order mark or final newline."""

    data: bytes


@dataclass(frozen=True, slots=True)
class NotCanonical:
    """A value without a canonical form: a diagnostic at each number that does not survive."""

    diagnostics: tuple[Diagnostic, ...]


def number_text(value: float) -> str:
    """Return the text ECMAScript's ``Number.prototype.toString`` gives the finite double ``value``.

    The digits are the shortest that read back as ``value`` (Python's ``repr`` gives the same
    ones); where they go, and whether an exponent is written, follow ECMA-262, as RFC 8785 says.
    """
    if not math.isfinite(value):
        raise ValueError(f"{value} has no text in JSON")
    if value == 0:
        return "0"
    if value < 0:  # pragma: no mutate - zero has returned already, so "<=" is the same
        return "-" + number_text(-value)
    # The shortest digits that read back as the value (repr writes them without leading zeros),
    # taken from the digits and exponent of the exact decimal, not by arithmetic, which would
    # round under the caller's decimal context.
    _, digit_tuple, exponent = Decimal(repr(value)).as_tuple()
    written = "".join(map(str, digit_tuple))
    digits = written.rstrip("0")  # pragma: no mutate - "XX0XX" strips the same from digits
    count = len(digits)
    # value = 0.<digits> * 10**point; the exponent of a finite value is an int.
    point = len(written) + int(exponent)
    if point > _PLAIN_LIMIT or point <= _SMALL_LIMIT:
        head = digits[0] + ("." + digits[1:] if count > 1 else "")
        return f"{head}e{point - 1:+d}"
    if point >= count:
        return digits + "0" * (point - count)
    if point > 0:
        return digits[:point] + "." + digits[point:]
    return "0." + "0" * -point + digits


def exact_number_text(value: int | Decimal) -> str | None:
    """Return the canonical text of ``value``, or ``None`` when it does not survive the round trip.

    A number survives when the value of the text written for the double nearest to it is the
    number itself: ``0.1`` and ``9007199254740992`` survive, ``9007199254740993`` does not.
    """
    if isinstance(value, Decimal) and not value.is_finite():
        return None
    try:
        nearest = float(value)
    except OverflowError:
        return None
    if not math.isfinite(nearest):
        return None
    text = number_text(nearest)
    return text if Decimal(text) == Decimal(value) else None


def string_text(value: str) -> str:
    """Return ``value`` as a JSON string with exactly the escapes of RFC 8785."""
    out = ['"']
    for character in value:
        escaped = _ESCAPES.get(character)
        if escaped is not None:
            out.append(escaped)
        elif character < " ":
            out.append(f"\\u{ord(character):04x}")
        else:
            out.append(character)
    out.append('"')
    return "".join(out)


def _name_order(name: object) -> bytes:
    """Return a key that orders member names as sequences of UTF-16 code units."""
    if not isinstance(name, str):
        raise TypeError(f"not JSON data: a member name is a {type(name).__name__}")
    # Big-endian code units compare as byte strings in the order of the code units.
    # A lone surrogate raises UnicodeEncodeError, a ValueError: it is no JSON data.
    codec = "utf-16-be"  # pragma: no mutate - codec names are case-insensitive
    return name.encode(codec)


@dataclass(frozen=True, slots=True)
class _Text:
    """Text to write as it is."""

    text: str


type _Work = _Text | tuple[JsonValue, str]


def canonical(value: JsonValue, *, source: str | None = None) -> Canonical | NotCanonical:
    """Return the canonical JSON of ``value``, or the diagnostics of the numbers that prevent it.

    ``source`` names the document in the diagnostics. A value that is not JSON data (a float, a
    tuple, a key that is not a string) or a string with a lone surrogate is a defect of the caller
    and raises ``TypeError`` or ``ValueError``.
    """
    out: list[str] = []
    diagnostics: list[Diagnostic] = []
    work: list[_Work] = [(value, "")]
    while work:
        item = work.pop()
        if isinstance(item, _Text):
            out.append(item.text)
            continue
        node, pointer = item
        if isinstance(node, list):
            _open(work, [(entry, child(pointer, index)) for index, entry in enumerate(node)], "]")
            out.append("[")
        elif isinstance(node, dict):
            members: list[_Work] = []
            for name in sorted(node, key=_name_order):
                members.append(_Text(string_text(name) + ":"))
                members.append((node[name], child(pointer, name)))
            _open(work, members, "}", per_item=2)
            out.append("{")
        elif isinstance(node, int | Decimal) and not isinstance(node, bool):
            text = exact_number_text(node)
            if text is None:
                diagnostics.append(_not_exact(node, pointer, source))
            else:
                out.append(text)
        else:
            out.append(_literal(node, pointer))
    if diagnostics:
        return NotCanonical(tuple(diagnostics))
    return Canonical("".join(out).encode("utf-8"))  # pragma: no mutate - case-insensitive codec


def _literal(node: object, pointer: str) -> str:
    """Return the text of a string, a boolean or null."""
    if isinstance(node, str):
        return string_text(node)
    if node is None:
        return "null"
    if isinstance(node, bool):
        return "true" if node else "false"
    raise TypeError(f"not JSON data: {type(node).__name__} at {pointer!r}")


def _open(
    work: list[_Work],
    children: list[_Work] | list[tuple[JsonValue, str]],
    close: str,
    *,
    per_item: int = 1,
) -> None:
    """Leave the children of a collection as work, separated by commas, then its closing bracket.

    ``per_item`` entries of ``children`` make one item: two for a member, its name and its value.
    """
    ordered: list[_Work] = []
    for index, entry in enumerate(children):
        if index and index % per_item == 0:
            ordered.append(_Text(","))
        ordered.append(entry)
    ordered.append(_Text(close))
    work.extend(reversed(ordered))


# The most digits a number is written with in full: the interpreter's default limit on writing an
# int, beyond which str() raises. Beyond it, its first _LEADING digits and its exponent are given.
_LONGEST = 4300
_LEADING = 17


def _number_words(number: int | Decimal) -> str:
    """Return the text of ``number`` for a message, shortened when it has too many digits.

    The digits come from the exact decimal of the number, never from writing an int, which the
    interpreter refuses beyond its limit.
    """
    exact = Decimal(number)
    sign, digits, exponent = exact.as_tuple()
    if len(digits) <= _LONGEST:
        return str(exact)
    # A number of so many digits is finite: its exponent is an int.
    point = len(digits) - 1 + int(exponent)
    leading = "".join(map(str, digits[:_LEADING]))
    return f"{'-' if sign else ''}{leading[0]}.{leading[1:]}\u2026e{point:+d}"


def _not_exact(number: int | Decimal, pointer: str, source: str | None) -> Diagnostic:
    return Diagnostic(
        code=NUMBER_NOT_EXACT,
        severity="error",
        pointer=pointer,
        source=source,
        message=f"The number {_number_words(number)} cannot be written exactly in canonical JSON.",
        fix=Fix(
            "Write the number so that it is an IEEE 754 double exactly, "
            "or as an integer of minor units."
        ),
    )


__all__ = [
    "NUMBER_NOT_EXACT",
    "Canonical",
    "NotCanonical",
    "canonical",
    "exact_number_text",
    "number_text",
    "string_text",
]
