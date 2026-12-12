"""Resolution of YAML scalars by the YAML 1.2 core schema (YAML 1.2.2, section 10.3).

A plain scalar without a tag is resolved by the table of the core schema: null, boolean, integer
(decimal, ``0o`` octal, ``0x`` hexadecimal), floating point, and string for anything else. A
scalar with an explicit tag of the core schema must have the form of that tag's type. Infinity and
not-a-number are floating-point values of YAML that JSON cannot hold, so they are refused here.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from processgrid.core._json import JsonValue

STR = "tag:yaml.org,2002:str"
NULL = "tag:yaml.org,2002:null"
BOOL = "tag:yaml.org,2002:bool"
INT = "tag:yaml.org,2002:int"
FLOAT = "tag:yaml.org,2002:float"
MAP = "tag:yaml.org,2002:map"
SEQ = "tag:yaml.org,2002:seq"
NON_SPECIFIC = "!"

_NULL = re.compile(r"null|Null|NULL|~|")
_TRUE = re.compile(r"true|True|TRUE")
_FALSE = re.compile(r"false|False|FALSE")
_DECIMAL = re.compile(r"[-+]?[0-9]+")
_OCTAL = re.compile(r"0o[0-7]+")
_HEXADECIMAL = re.compile(r"0x[0-9a-fA-F]+")
_FLOAT = re.compile(r"[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?")
_INFINITY = re.compile(r"[-+]?(\.inf|\.Inf|\.INF)")
_NOT_A_NUMBER = re.compile(r"\.nan|\.NaN|\.NAN")


@dataclass(frozen=True, slots=True)
class Refused:
    """A scalar that is not JSON data, and why."""

    reason: str


def _integer(text: str) -> int | None:
    if _DECIMAL.fullmatch(text):
        # Through Decimal, which is exact and has no limit on the number of digits.
        return int(Decimal(text))
    if _OCTAL.fullmatch(text):
        return int(text[2:], 8)
    if _HEXADECIMAL.fullmatch(text):
        return int(text[2:], 16)
    return None


def _non_finite(text: str) -> Refused | None:
    if _INFINITY.fullmatch(text):
        return Refused(f"'{text}' is an infinite number, which JSON cannot hold")
    if _NOT_A_NUMBER.fullmatch(text):
        return Refused(f"'{text}' is not a number, which JSON cannot hold")
    return None


def resolve_plain(text: str) -> JsonValue | Refused:
    """Return the value of the plain scalar ``text`` that has no tag."""
    for tag in (NULL, BOOL, INT, FLOAT):
        value = _TYPES[tag](text)
        if not isinstance(value, _NoForm):
            return value
    refused = _non_finite(text)
    return text if refused is None else refused


class _NoForm:
    """The marker of a scalar that does not have the form of a type."""


_NO_FORM = _NoForm()


def _null(text: str) -> _NoForm | None:
    return None if _NULL.fullmatch(text) else _NO_FORM


def _boolean(text: str) -> bool | _NoForm:
    if _TRUE.fullmatch(text):
        return True
    return False if _FALSE.fullmatch(text) else _NO_FORM


def _int(text: str) -> int | _NoForm:
    integer = _integer(text)
    return _NO_FORM if integer is None else integer


def _float(text: str) -> Decimal | _NoForm:
    return Decimal(text) if _FLOAT.fullmatch(text) else _NO_FORM


def _string(text: str) -> str:
    return text


_TYPES: dict[str, Callable[[str], JsonValue | _NoForm]] = {
    STR: _string,
    NON_SPECIFIC: _string,
    NULL: _null,
    BOOL: _boolean,
    INT: _int,
    FLOAT: _float,
}


def resolve_tagged(text: str, tag: str) -> JsonValue | Refused:
    """Return the value of the scalar ``text`` written with the explicit tag ``tag``."""
    resolve = _TYPES.get(tag)
    if resolve is None:
        if tag in (MAP, SEQ):
            return Refused(f"a scalar has the tag '{tag}' of a collection")
        return Refused(f"the tag '{tag}' is not a tag of the YAML 1.2 core schema")
    value = resolve(text)
    if not isinstance(value, _NoForm):
        return value
    refused = _non_finite(text) if tag == FLOAT else None
    return (
        Refused(f"'{text}' does not have the form of the tag '{tag}'")
        if refused is None
        else refused
    )


def collection_tag_refused(tag: str | None, own: str) -> Refused | None:
    """Return why the collection with tag ``tag`` is refused; ``own`` is the tag of its kind."""
    if tag is None or tag in (own, NON_SPECIFIC):
        return None
    if tag in (*_TYPES, MAP, SEQ):
        return Refused(f"a collection has the tag '{tag}' of another kind of node")
    return Refused(f"the tag '{tag}' is not a tag of the YAML 1.2 core schema")
