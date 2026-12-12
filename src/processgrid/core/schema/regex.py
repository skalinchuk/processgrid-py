r"""Portable regular expressions: the subset of the type profile and its meaning in ``re``.

``parse_portable`` reads a pattern of the subset (the specification's
``profiles/json-schema-profile.md``, "Portable regular expressions") into the tree of
``processgrid.core.schema.regex_syntax``, and refuses anything outside the subset with
``NotPortableError`` and the code-point offset where the pattern leaves it. ``compile_portable``
gives the pattern the profile's meaning in ``re``: the match is a search, unanchored; ``$`` is the
end of the input and nowhere else; ``.`` is any code point but the four line terminators; ``\d``,
``\w`` and ``\s`` are ASCII. The pattern for ``re`` is written from the tree, never from the text,
so no construct keeps the meaning ``re`` would give it.
"""

import re
from dataclasses import dataclass, field

from processgrid.core.schema.regex_syntax import (
    Alt,
    CharSet,
    End,
    Intervals,
    Node,
    NotPortableError,
    Repeat,
    Seq,
    Start,
    complement,
    normalise,
)

DIGITS: Intervals = ((0x30, 0x39),)
"""``\\d``: the ASCII digits."""

WORD: Intervals = ((0x30, 0x39), (0x41, 0x5A), (0x5F, 0x5F), (0x61, 0x7A))
"""``\\w``: the ASCII letters, digits and ``_``."""

SPACE: Intervals = ((0x09, 0x0D), (0x20, 0x20))
"""``\\s``: tab, line feed, vertical tab, form feed, carriage return and space."""

LINE_TERMINATORS: Intervals = ((0x0A, 0x0A), (0x0D, 0x0D), (0x2028, 0x2029))
"""The code points ``.`` does not match."""

ANY_BUT_LINE_TERMINATORS: Intervals = complement(LINE_TERMINATORS)
"""``.``: every code point but a line terminator."""

_SYNTAX = frozenset("^$\\.*+?()[]{}|/")
_NOT_LITERAL = frozenset("^$\\.*+?()[]{}|")
_CONTROLS = {"t": 0x09, "n": 0x0A, "v": 0x0B, "f": 0x0C, "r": 0x0D}
_CLASSES: dict[str, Intervals] = {
    "d": DIGITS,
    "D": complement(DIGITS),
    "w": WORD,
    "W": complement(WORD),
    "s": SPACE,
    "S": complement(SPACE),
}
_HEX_DIGITS = frozenset("0123456789abcdefABCDEF")
_DECIMAL_DIGITS = frozenset("0123456789")
_QUANTIFIERS = frozenset("*+?{")
_RESERVED_DOUBLES = frozenset("&~|")
_SURROGATES = (0xD800, 0xDFFF)
_ASCII_END = 0x7F

# The largest count written in one quantifier for ``re``, which refuses counts from 2**32 - 1
# on. A larger count is written as nested repetitions that accept the same strings.
_MAX_RE_COUNT = 65535  # pragma: no mutate - any count re takes gives the same strings


def _is_surrogate(code_point: int) -> bool:
    return _SURROGATES[0] <= code_point <= _SURROGATES[1]


def _single(code_point: int) -> CharSet:
    return CharSet(((code_point, code_point),))


@dataclass(frozen=True, slots=True)
class _Atom:
    """An atom read inside a class: one code point, or a class escape (``code_point`` None)."""

    intervals: Intervals
    code_point: int | None


class _Parser:
    """A recursive-descent reader of one pattern, by the grammar of the subset."""

    def __init__(self, pattern: str) -> None:
        self.text = pattern
        self.at = 0
        # Every loop of the parser looks ahead before it goes on, and no correct parse looks
        # ahead more than a few times for each character: a parser that stops making progress
        # (a defect) is stopped here instead of running for ever.
        self.looks = 0  # pragma: no mutate - see above: no correct parse reaches the budget
        self.budget = 16 * len(pattern) + 64  # pragma: no mutate - see above

    def peek(self, ahead: int = 0) -> str | None:
        self.looks += 1  # pragma: no mutate - see the budget in __init__
        if self.looks > self.budget:  # pragma: no mutate - see the budget in __init__
            raise RuntimeError("the parser of patterns makes no progress")
        index = self.at + ahead
        return self.text[index] if index < len(self.text) else None

    def fail(self, reason: str, position: int) -> NotPortableError:
        return NotPortableError(reason, position)

    def pattern(self, group: int | None) -> Node:
        """Read alternatives up to a ``)`` of the group opened at ``group``, or the end."""
        options = [self.alternative()]
        while self.peek() == "|":
            self.at += 1
            options.append(self.alternative())
        char = self.peek()
        if char is None:
            if group is not None:
                raise self.fail("a group is opened and never closed", group)
        elif group is None:
            # The only character that ends an alternative without ending the pattern is ")".
            raise self.fail("a ')' closes no group", self.at)
        return options[0] if len(options) == 1 else Alt(tuple(options))

    def alternative(self) -> Seq:
        items: list[Node] = []
        while (char := self.peek()) is not None and char not in "|)":
            items.append(self.term())
        return Seq(tuple(items))

    def term(self) -> Node:
        char = self.text[self.at]
        if char in "^$":
            self.at += 1
            if self.peek() in _QUANTIFIERS:
                raise self.fail(f"a quantifier follows the anchor '{char}'", self.at)
            return Start() if char == "^" else End()
        atom = self.atom()
        if self.peek() not in _QUANTIFIERS:
            return atom
        low, high = self.quantifier()
        if self.peek() in _QUANTIFIERS:
            raise self.fail("a quantifier follows another quantifier", self.at)
        return Repeat(atom, low, high)

    def atom(self) -> Node:
        char = self.text[self.at]
        position = self.at
        if char == "(":
            return self.group()
        if char == "[":
            return self.char_class()
        if char == ".":
            self.at += 1
            return CharSet(ANY_BUT_LINE_TERMINATORS)
        if char == "\\":
            return self.escape()
        if char in "*+?":
            raise self.fail(f"the quantifier '{char}' has nothing to repeat", position)
        if char == "{":
            raise self.fail("a '{' that is not a quantifier after an atom", position)
        if char in "]}":
            raise self.fail(f"a '{char}' that closes nothing", position)
        if _is_surrogate(ord(char)):
            raise self.fail("a surrogate code point", position)
        self.at += 1
        return _single(ord(char))

    def group(self) -> Node:
        opened = self.at
        self.at += 1
        if self.peek() == "?":
            if self.peek(1) != ":":
                raise self.fail(
                    "'(?' begins a lookaround, a named group or flags, none of them portable",
                    opened,
                )
            self.at += 2
        content = self.pattern(opened)
        self.at += 1
        return content

    def quantifier(self) -> tuple[int, int | None]:
        char = self.text[self.at]
        position = self.at
        self.at += 1
        bounds: tuple[int, int | None]
        if char == "*":
            bounds = (0, None)
        elif char == "+":
            bounds = (1, None)
        elif char == "?":
            bounds = (0, 1)
        else:
            low = self.count(position)
            high: int | None = low
            if self.peek() == ",":
                self.at += 1
                high = None if self.peek() == "}" else self.count(position)
            if self.peek() != "}":
                raise self.fail("a '{' that is not a quantifier {m}, {m,} or {m,n}", position)
            self.at += 1
            if high is not None and low > high:
                raise self.fail(f"the quantifier asks for {low} to {high} repetitions", position)
            bounds = (low, high)
        if self.peek() == "?":
            self.at += 1
        return bounds

    def count(self, opened: int) -> int:
        begin = self.at
        while self.peek() in _DECIMAL_DIGITS:
            self.at += 1
        if self.at == begin:
            raise self.fail("a '{' that is not a quantifier {m}, {m,} or {m,n}", opened)
        return int(self.text[begin : self.at])

    def code_point_escape(self, letter: str, position: int) -> int | None:
        r"""Read the rest of a control, ``\x`` or ``\u`` escape; ``None`` if it is none of them."""
        if letter in _CONTROLS:
            self.at += 2
            return _CONTROLS[letter]
        if letter not in "xu":
            return None
        width = 2 if letter == "x" else 4
        digits = self.text[self.at + 2 : self.at + 2 + width]
        if len(digits) != width or not all(digit in _HEX_DIGITS for digit in digits):
            raise self.fail(f"'\\{letter}' needs {width} hexadecimal digits", position)
        value = int(digits, 16)
        if _is_surrogate(value):
            raise self.fail("an escape of a surrogate code point", position)
        self.at += 2 + width
        return value

    def escape(self) -> Node:
        position = self.at
        letter = self.peek(1)
        if letter is None:
            raise self.fail("the pattern ends with a lone '\\'", position)
        if letter in _CLASSES:
            self.at += 2
            return CharSet(_CLASSES[letter])
        if letter in _SYNTAX:
            self.at += 2
            return _single(ord(letter))
        value = self.code_point_escape(letter, position)
        if value is None:
            raise self.fail(f"the escape '\\{letter}' is not portable", position)
        return _single(value)

    def class_atom(self) -> _Atom:
        position = self.at
        char = self.text[self.at]
        if char == "[":
            raise self.fail("a '[' inside a class", position)
        if char != "\\":
            if _is_surrogate(ord(char)):
                raise self.fail("a surrogate code point", position)
            self.at += 1
            if char in _RESERVED_DOUBLES and self.peek() == char:
                raise self.fail(f"'{char}{char}' is reserved for operations on sets", position)
            return _Atom(((ord(char), ord(char)),), ord(char))
        letter = self.peek(1)
        if letter is None:
            raise self.fail("the pattern ends with a lone '\\'", position)
        if letter in "dws":
            self.at += 2
            return _Atom(_CLASSES[letter], None)
        if letter in "DWS":
            raise self.fail(f"'\\{letter}' inside a class", position)
        if letter in _SYNTAX or letter == "-":
            self.at += 2
            return _Atom(((ord(letter), ord(letter)),), ord(letter))
        value = self.code_point_escape(letter, position)
        if value is None:
            raise self.fail(f"the escape '\\{letter}' is not portable in a class", position)
        return _Atom(((value, value),), value)

    def char_class(self) -> CharSet:
        opened = self.at
        self.at += 1
        negated = self.peek() == "^"
        if negated:
            self.at += 1
        intervals: list[tuple[int, int]] = []
        start = self.at
        while (char := self.peek()) != "]":
            if char is None:
                raise self.fail("a class is opened and never closed", opened)
            position = self.at
            atom = self.class_atom()
            if self.peek() == "-" and self.peek(1) not in (None, "]"):
                intervals.append(self.class_range(atom, position))
            else:
                hyphen = self.text[position] == "-"
                if hyphen and position != start and self.peek() not in (None, "]"):
                    raise self.fail(
                        "a '-' that forms no range is not the first or the last of its class",
                        position,
                    )
                intervals.extend(atom.intervals)
        if self.at == start:
            raise self.fail("an empty class", opened)
        self.at += 1
        merged = normalise(intervals)
        return CharSet(complement(merged) if negated else merged)

    def class_range(self, low: _Atom, position: int) -> tuple[int, int]:
        self.at += 1
        high = self.class_atom()
        if low.code_point is None or high.code_point is None:
            raise self.fail("a range has a class at one end", position)
        if low.code_point > _ASCII_END or high.code_point > _ASCII_END:
            raise self.fail("a range has a character that is not ASCII at one end", position)
        if low.code_point > high.code_point:
            raise self.fail("a range ends before it starts", position)
        return (low.code_point, high.code_point)


def parse_portable(pattern: str) -> Node:
    """Return the tree of ``pattern``; raise ``NotPortableError`` when it is outside the subset."""
    return _Parser(pattern).pattern(None)


def _code_point(value: int) -> str:
    return f"\\U{value:08x}"


def _char_set(intervals: Intervals) -> str:
    if not intervals:
        return "(?!)"
    ranges = "".join(
        _code_point(low) if low == high else f"{_code_point(low)}-{_code_point(high)}"
        for low, high in intervals
    )
    return f"[{ranges}]"


def _exactly(item: str, count: int) -> str:
    """``item`` exactly ``count`` times, ``item`` being a group or a class."""
    if count <= _MAX_RE_COUNT:  # pragma: no mutate - at the limit both ways give the count
        return f"{item}{{{count}}}"
    times, rest = divmod(count, _MAX_RE_COUNT)
    return _exactly(f"(?:{item}{{{_MAX_RE_COUNT}}})", times) + f"{item}{{{rest}}}"


def _at_most(item: str, count: int) -> str:
    """``item`` from zero to ``count`` times."""
    if count <= _MAX_RE_COUNT:  # pragma: no mutate - at the limit both ways give the count
        return f"{item}{{0,{count}}}"
    times, rest = divmod(count, _MAX_RE_COUNT)
    return _at_most(f"(?:{item}{{0,{_MAX_RE_COUNT}}})", times) + f"{item}{{0,{rest}}}"


def _repeat(node: Repeat) -> str:
    item = f"(?:{to_python(node.item)})"
    if node.high is None:
        return _exactly(item, node.low) + f"{item}*"
    return _exactly(item, node.low) + _at_most(item, node.high - node.low)


def to_python(node: Node) -> str:
    """Return a pattern that ``re.search`` matches as the profile matches ``node``."""
    if isinstance(node, CharSet):
        return _char_set(node.intervals)
    if isinstance(node, Start):
        return "\\A"
    if isinstance(node, End):
        return "\\Z"
    if isinstance(node, Seq):
        return "".join(to_python(item) for item in node.items)
    if isinstance(node, Alt):
        return "(?:" + "|".join(to_python(option) for option in node.options) + ")"
    return _repeat(node)


@dataclass(frozen=True, slots=True)
class PortablePattern:
    """A pattern of the subset, compiled with the profile's meaning."""

    source: str
    tree: Node
    python: str
    _compiled: "re.Pattern[str]" = field(repr=False, compare=False)

    def search(self, text: str) -> bool:
        """Whether the pattern matches some part of ``text``: the profile's unanchored match."""
        return self._compiled.search(text) is not None


def compile_portable(pattern: str) -> PortablePattern:
    """Return ``pattern`` compiled; raise ``NotPortableError`` when it is outside the subset."""
    tree = parse_portable(pattern)
    python = to_python(tree)
    return PortablePattern(pattern, tree, python, re.compile(python))
