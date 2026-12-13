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

MAX_GROUP_DEPTH = 100
"""The deepest nesting of groups this engine reads; the profile sets no limit.

``re`` compiles a pattern by recursion, and fails on groups nested a few hundred deep; a deeper
pattern is refused with ``NotPortableError`` when it is read, rather than failing where it is used.
"""

# The largest count ``re`` takes in one quantifier: it refuses counts from 2**32 - 1 on. A larger
# count is written as nested repetitions that accept the same strings, which repeats the item.
_MAX_RE_COUNT = 2**32 - 2

# More code points than any string holds: the length of a ``str`` is at most ``sys.maxsize``, which
# is 2**63 - 1 at most. A larger count is read as this one, which no string can reach either, so
# the pattern accepts the same strings, and the nested repetitions that write it stay shallow.
_UNREACHABLE_COUNT = 2**63
_UNREACHABLE_DIGITS = len(str(_UNREACHABLE_COUNT))


def _counted(digits: str) -> int:
    """Return the count that ``digits``, without leading zeros, write, bounded as above."""
    if len(digits) > _UNREACHABLE_DIGITS:
        return _UNREACHABLE_COUNT
    return min(int(digits), _UNREACHABLE_COUNT)


def _is_surrogate(code_point: int) -> bool:
    return _SURROGATES[0] <= code_point <= _SURROGATES[1]


def _single(code_point: int) -> CharSet:
    return CharSet(((code_point, code_point),))


@dataclass(frozen=True, slots=True)
class _Atom:
    """An atom read inside a class: one code point, or a class escape (``code_point`` None)."""

    intervals: Intervals
    code_point: int | None


@dataclass(slots=True)
class _Group:
    """A group being read (``opened`` the offset of its ``(``; ``None``: the whole pattern).

    ``options`` are its alternatives read so far, ``items`` the terms of the one being read, and
    ``beyond_re`` whether it holds a repetition counted beyond ``re``.
    """

    opened: int | None
    options: list[Seq] = field(default_factory=list[Seq])
    items: list[Node] = field(default_factory=list[Node])
    beyond_re: bool = False

    def content(self) -> Node:
        """Return the tree of the group: its one alternative, or the choice of them."""
        options = [*self.options, Seq(tuple(self.items))]
        return options[0] if len(options) == 1 else Alt(tuple(options))


class _Parser:
    """A reader of one pattern, by the grammar of the subset, with no recursion of its own."""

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

    def pattern(self) -> Node:
        """Read the whole pattern; the groups still open are kept on a stack, not in calls."""
        groups = [_Group(None)]
        while True:
            group = groups[-1]
            char = self.peek()
            if char is None:
                if group.opened is not None:
                    raise self.fail("a group is opened and never closed", group.opened)
                return group.content()
            if char == "|":
                self.at += 1
                group.options.append(Seq(tuple(group.items)))
                group.items = []
            elif char == ")":
                if group.opened is None:
                    # The only character that ends an alternative without ending the pattern.
                    raise self.fail("a ')' closes no group", self.at)
                self.at += 1
                groups.pop()
                self.term(groups[-1], group.content(), inner=group.beyond_re)
            elif char == "(":
                groups.append(self.group(len(groups)))
            elif char in "^$":
                self.anchor(group, char)
            else:
                self.term(group, self.atom(), inner=False)

    def anchor(self, group: "_Group", char: str) -> None:
        self.at += 1
        if self.peek() in _QUANTIFIERS:
            raise self.fail(f"a quantifier follows the anchor '{char}'", self.at)
        group.items.append(Start() if char == "^" else End())

    def term(self, group: "_Group", atom: Node, *, inner: bool) -> None:
        """Add ``atom`` and the quantifier after it, if any, to ``group``.

        ``inner``: the atom is a group that holds a repetition counted beyond ``re``.
        """
        if self.peek() not in _QUANTIFIERS:
            group.items.append(atom)
            group.beyond_re |= inner
            return
        quantified = self.at
        low, high = self.quantifier()
        if self.peek() in _QUANTIFIERS:
            raise self.fail("a quantifier follows another quantifier", self.at)
        beyond = (low if high is None else high) > _MAX_RE_COUNT
        if beyond and inner:
            raise self.fail(
                f"a repetition counted beyond {_MAX_RE_COUNT} repeats another one,"
                " which this engine does not support",
                quantified,
            )
        group.items.append(Repeat(atom, low, high))
        group.beyond_re |= inner or beyond

    def atom(self) -> Node:
        char = self.text[self.at]
        position = self.at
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

    def group(self, depth: int) -> "_Group":
        """Open the group at the ``(`` here, ``depth`` groups deep."""
        opened = self.at
        if depth > MAX_GROUP_DEPTH:
            raise self.fail(
                f"groups are nested more than {MAX_GROUP_DEPTH} deep,"
                " more than this engine supports",
                opened,
            )
        self.at += 1
        if self.peek() == "?":
            if self.peek(1) != ":":
                raise self.fail(
                    "'(?' begins a lookaround, a named group or flags, none of them portable",
                    opened,
                )
            self.at += 2
        return _Group(opened)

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
            high: str | None = low
            if self.peek() == ",":
                self.at += 1
                high = None if self.peek() == "}" else self.count(position)
            if self.peek() != "}":
                raise self.fail("a '{' that is not a quantifier {m}, {m,} or {m,n}", position)
            self.at += 1
            # The counts are compared as they are written, before either is bounded.
            if high is not None and (len(low), low) > (len(high), high):
                raise self.fail(f"the quantifier asks for {low} to {high} repetitions", position)
            bounds = (_counted(low), None if high is None else _counted(high))
        if self.peek() == "?":
            self.at += 1
        return bounds

    def count(self, opened: int) -> str:
        """Read a count; return its digits without leading zeros."""
        begin = self.at
        while self.peek() in _DECIMAL_DIGITS:
            self.at += 1
        if self.at == begin:
            raise self.fail("a '{' that is not a quantifier {m}, {m,} or {m,n}", opened)
        # Only digits are read: stripping other characters as well strips the same ones.
        significant = self.text[begin : self.at].lstrip("0")  # pragma: no mutate - see above
        return significant or "0"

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
    return _Parser(pattern).pattern()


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


def _repeat(node: Repeat, written: str) -> str:
    """Write the repetition of the item ``written``, once whenever ``re`` takes the counts.

    Writing the item more than once doubles the size of the pattern at each level of nesting, so
    only a count beyond ``re`` is written that way, and the parser keeps such counts from nesting.
    """
    item = f"(?:{written})"
    if node.high is None:
        if node.low <= _MAX_RE_COUNT:
            return f"{item}{{{node.low},}}"
        return _exactly(item, node.low) + f"{item}*"
    if node.high <= _MAX_RE_COUNT:
        return f"{item}{{{node.low},{node.high}}}"
    return _exactly(item, node.low) + _at_most(item, node.high - node.low)


def _parts(node: Seq | Alt | Repeat) -> "tuple[Node, ...]":
    if isinstance(node, Seq):
        return node.items
    if isinstance(node, Alt):
        return node.options
    return (node.item,)


def _joined(node: Seq | Alt | Repeat, parts: list[str]) -> str:
    if isinstance(node, Seq):
        return "".join(parts)
    if isinstance(node, Alt):
        return "(?:" + "|".join(parts) + ")"
    return _repeat(node, parts[0])


def to_python(node: Node) -> str:
    """Return a pattern that ``re.search`` matches as the profile matches ``node``.

    The tree is walked in a list, not by recursion, so its depth costs no frames.
    """
    nodes = [node]
    firsts: list[int] = []
    # The list grows as it is read: the parts of the node at each index are appended to it, in
    # order, from the index kept in ``firsts``; every part comes after the node it is part of.
    for current in nodes:
        firsts.append(len(nodes))
        if isinstance(current, Seq | Alt | Repeat):
            nodes.extend(_parts(current))
    written: dict[int, str] = {}
    for index in reversed(range(len(nodes))):
        current = nodes[index]
        if isinstance(current, CharSet):
            written[index] = _char_set(current.intervals)
        elif isinstance(current, Start):
            written[index] = "\\A"
        elif isinstance(current, End):
            written[index] = "\\Z"
        else:
            first = firsts[index]
            parts = [written[part] for part in range(first, first + len(_parts(current)))]
            written[index] = _joined(current, parts)
    return written[0]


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
