"""Reading a JSON document (RFC 8259) into JSON data with exact numbers.

JSON is a subset of YAML 1.2, so a manifest written in JSON is read by the same rules as one
written in YAML: the same diagnostics for a duplicate key and for data that is not JSON data
(the constants ``NaN``, ``Infinity`` and ``-Infinity`` that Python's parser would otherwise accept),
and the same values. Integers are ``int``; every number with a fraction or an exponent is a
``Decimal`` with the exact value of its text.
"""

import json
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, child, error
from processgrid.core.documents.result import (
    DUPLICATE_KEY,
    MAX_DEPTH,
    NOT_JSON_DATA,
    NOT_ONE_DOCUMENT,
    Parsed,
    Reading,
    Unreadable,
)
from processgrid.core.documents.text import decode, lone_surrogate


@dataclass(frozen=True, slots=True)
class _Constant:
    """A constant of Python's parser that is not JSON: ``NaN``, ``Infinity`` or ``-Infinity``."""

    text: str


@dataclass(frozen=True, slots=True)
class _NotJson:
    """Why a text is not one JSON document."""

    reason: str


@dataclass(frozen=True, slots=True)
class _Object:
    """An object as parsed: its members in order, duplicates included."""

    members: list[tuple[str, "_Raw"]]


type _Raw = bool | int | Decimal | str | list[_Raw] | _Object | _Constant | None


def _integer(text: str) -> int:
    # Through Decimal, which is exact and has no limit on the number of digits.
    return int(Decimal(text))


def _members(pairs: list[tuple[str, _Raw]]) -> _Object:
    return _Object(pairs)


type _Put = Callable[[JsonValue], None]


def _into_list(items: list[JsonValue], index: int) -> _Put:
    def put(value: JsonValue) -> None:
        items[index] = value

    return put


def _into_object(members: JsonObject, key: str) -> _Put:
    def put(value: JsonValue) -> None:
        members[key] = value

    return put


class _Converter:
    """Turns the parsed value into JSON data, collecting what is not JSON data in it.

    It works through an explicit stack, in the order of the document, so that it needs no
    recursion however deep the document is nested.
    """

    def __init__(self, source: str | None) -> None:
        self.source = source
        self.diagnostics: list[Diagnostic] = []
        # Any start at most 1 gives the same verdicts: a collection makes it at least 1.
        self.depth = 0  # pragma: no mutate
        """The deepest nesting of collections met so far."""

    def refuse(self, code: str, pointer: str, message: str) -> None:
        self.diagnostics.append(error(code, pointer, message, source=self.source))

    def convert(self, raw: _Raw) -> JsonValue:
        root: list[JsonValue] = [None]
        work: list[tuple[_Raw, str, int, _Put]] = [(raw, "", 0, _into_list(root, 0))]
        while work:
            value, pointer, depth, put = work.pop()
            put(self.one(value, pointer, depth, work))
        return root[0]

    def one(
        self, value: _Raw, pointer: str, depth: int, work: list[tuple[_Raw, str, int, _Put]]
    ) -> JsonValue:
        """Return the value of one node, with its children left as work to do."""
        if isinstance(value, _Constant):
            self.refuse(
                NOT_JSON_DATA,
                pointer,
                f"The value is not JSON data: '{value.text}' is not a number of JSON.",
            )
            return None
        if not isinstance(value, _Object | list):
            return value
        # A collection: ``depth`` collections enclose it.
        self.depth = max(self.depth, depth + 1)
        # Too deep: the document is refused, so what is inside is not converted; stopping one
        # level later ("> MAX_DEPTH") refuses it all the same.
        if depth >= MAX_DEPTH:  # pragma: no mutate
            return None
        children: list[tuple[_Raw, str, int, _Put]] = []
        if isinstance(value, _Object):
            members: JsonObject = {}
            for key, member in value.members:
                if key in members:
                    self.refuse(DUPLICATE_KEY, pointer, f"The key '{key}' appears more than once.")
                    continue
                # A placeholder that keeps the order of the members; the value replaces it.
                members[key] = None  # pragma: no mutate
                children.append(
                    (member, child(pointer, key), depth + 1, _into_object(members, key))
                )
            work.extend(reversed(children))
            return members
        items: list[JsonValue] = [None] * len(value)
        for index, item in enumerate(value):
            children.append((item, child(pointer, index), depth + 1, _into_list(items, index)))
        work.extend(reversed(children))
        return items


def _parse(text: str) -> _Raw | _NotJson:
    """Return the parsed value of ``text``, or why it is not one JSON document."""
    try:
        raw: _Raw = json.loads(
            text,
            parse_float=Decimal,
            parse_int=_integer,
            parse_constant=_Constant,
            object_pairs_hook=_members,
        )
    except json.JSONDecodeError as problem:
        where = f"line {problem.lineno}, column {problem.colno}"
        return _NotJson(f"it is not well-formed JSON: {problem.msg} ({where})")
    except RecursionError:
        return _NotJson(f"it is nested more than {MAX_DEPTH} levels deep")
    return raw


def read_json(data: bytes, *, source: str | None = None) -> Reading:
    """Read ``data`` as one JSON document; ``source`` names it in the diagnostics."""
    try:
        raw = _parse(decode(data))
    except UnicodeDecodeError as problem:
        return _not_one_document(f"the bytes are not text: {problem.reason}", source)
    if isinstance(raw, _NotJson):
        return _not_one_document(raw.reason, source)
    converter = _Converter(source)
    value = converter.convert(raw)
    if converter.depth > MAX_DEPTH:
        return _not_one_document(f"it is nested more than {MAX_DEPTH} levels deep", source)
    if _has_lone_surrogate(value):
        return _not_one_document("a string holds a lone surrogate", source)
    if converter.diagnostics:
        return Unreadable(tuple(converter.diagnostics))
    return Parsed(value)


def _has_lone_surrogate(value: JsonValue) -> bool:
    # The list grows while it is walked: each collection adds its items after it.
    work: list[JsonValue] = [value]
    for item in work:
        if isinstance(item, str):
            if lone_surrogate(item) is not None:
                return True
        elif isinstance(item, list):
            work.extend(item)
        elif isinstance(item, dict):
            work.extend(item.keys())
            work.extend(item.values())
    return False


def _not_one_document(reason: str, source: str | None) -> Unreadable:
    message = f"The file is not one YAML document: {reason}."
    return Unreadable((error(NOT_ONE_DOCUMENT, "", message, source=source),))
