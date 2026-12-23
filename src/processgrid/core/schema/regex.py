r"""Portable regular expressions: the subset of the type profile and its meaning.

``parse_portable`` reads a pattern of the subset (the specification's
``profiles/json-schema-profile.md``, "Portable regular expressions") into the tree of
``processgrid.core.schema.regex_syntax``, and refuses anything outside the subset with
``NotPortableError`` and the code-point offset where the pattern leaves it. ``compile_portable``
gives the pattern the profile's meaning: the match is a search, unanchored; ``$`` is the end of the
input and nowhere else; ``.`` is any code point but the four line terminators; ``\d``, ``\w`` and
``\s`` are ASCII.

Whether a pattern is portable is decided by the grammar alone: ``parse_portable`` refuses no
pattern of the subset, whatever its size. A pattern is matched by a program compiled from its tree
the first time it is matched, and run over the text once, in time that grows with the length of the
text times the size of the program, so that no pattern and no text take exponential time, as they
can with the backtracking of ``re``. The size of the program is a resource of this engine, bounded
by ``MAX_PROGRAM``: matching a pattern beyond it raises ``PatternTooLargeError``, which is not a
verdict on the pattern. ``to_python`` writes the same meaning for ``re``, the reference the matcher
is tested against. No walk of the tree here uses recursion: the profile puts no limit on the
nesting.
"""

from bisect import bisect_right
from collections import deque
from dataclasses import dataclass, field

from processgrid.core.schema.regex_syntax import (
    MAX_CODE_POINT,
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

MAX_PROGRAM = 200_000
"""The most instructions the program of a pattern may have: a limit of this engine, not the subset.

A pattern is matched by a program of instructions, in time that grows with the length of the text
times the number of instructions. A repetition of a single class is one instruction, whatever its
count; any other repetition writes the instructions of its item as many times as its count says,
so counts nested in one another multiply. The bound keeps the size of the program, and with it the
time and the memory of a match, within reach. A pattern beyond it is portable all the same: only
matching it raises ``PatternTooLargeError``.
"""


class PatternTooLargeError(Exception):
    """A portable pattern whose program would exceed ``MAX_PROGRAM``, when it is to be matched.

    This is a limit of the engine's resources, not a fault of the pattern: the pattern is in the
    subset, and validation accepts it. ``limit`` is the bound that was exceeded.
    """

    def __init__(self, limit: int) -> None:
        """Name the ``limit`` in the message."""
        super().__init__(
            f"the pattern needs more than {limit} instructions to be matched, the most this engine"
            " compiles"
        )
        self.limit = limit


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

    ``options`` are its alternatives read so far, ``items`` the terms of the one being read.
    """

    opened: int | None
    options: list[Seq] = field(default_factory=list[Seq])
    items: list[Node] = field(default_factory=list[Node])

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
                content = group.content()
                # A group of one item only groups it: the item stands for the group.
                if isinstance(content, Seq) and len(content.items) == 1:
                    content = content.items[0]
                self.term(groups[-1], content)
            elif char == "(":
                groups.append(self.group())
            elif char in "^$":
                self.anchor(group, char)
            else:
                self.term(group, self.atom())

    def anchor(self, group: "_Group", char: str) -> None:
        self.at += 1
        if self.peek() in _QUANTIFIERS:
            raise self.fail(f"a quantifier follows the anchor '{char}'", self.at)
        group.items.append(Start() if char == "^" else End())

    def term(self, group: "_Group", atom: Node) -> None:
        """Add ``atom`` and its quantifier, if one follows, to ``group``."""
        if self.peek() not in _QUANTIFIERS:
            group.items.append(atom)
            return
        low, high = self.quantifier()
        if self.peek() in _QUANTIFIERS:
            raise self.fail("a quantifier follows another quantifier", self.at)
        group.items.append(Repeat(atom, low, high))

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

    def group(self) -> "_Group":
        """Open the group at the ``(`` here."""
        opened = self.at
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
    """Write the repetition of the class ``written`` whose count is beyond ``re``.

    The class is written more than once, so only such a count is written this way. A tree within
    ``MAX_PROGRAM`` repeats nothing but a class so many times: a count beyond ``re`` of anything
    else writes more instructions than the bound.
    """
    item = f"(?:{written})"
    if node.high is None:
        return _exactly(item, node.low) + f"{item}*"
    return _exactly(item, node.low) + _at_most(item, node.high - node.low)


def to_python(node: Node) -> str:
    """Return a pattern that ``re.search`` matches as the profile matches ``node``.

    The pattern is written piece by piece from a stack, not by recursion and not by nesting
    strings, so neither the depth of the tree nor its size costs more than its own length. A count
    beyond ``re`` is written by repeating its item (``_repeat``), which only a class may be: any
    other item raises ``PatternTooLargeError``, since its program is beyond ``MAX_PROGRAM``.
    """
    pieces: list[str] = []
    pending: list[Node | str] = [node]
    while pending:
        current = pending.pop()
        if isinstance(current, str):
            pieces.append(current)
        elif isinstance(current, CharSet):
            pieces.append(_char_set(current.intervals))
        elif isinstance(current, Start):
            pieces.append("\\A")
        elif isinstance(current, End):
            pieces.append("\\Z")
        elif isinstance(current, Seq):
            pending.extend(reversed(current.items))
        elif isinstance(current, Alt):
            pending.append(")")
            for index, option in enumerate(reversed(current.options)):
                pending.extend(("|", option) if index else (option,))
            pending.append("(?:")
        elif max(current.low, current.high or current.low) > _MAX_RE_COUNT:
            if not isinstance(current.item, CharSet):
                # Its program is beyond the bound (``_repeat``), and repeating the item written
                # out would double the pattern at each such count it holds.
                raise PatternTooLargeError(MAX_PROGRAM)
            pieces.append(_repeat(current, _char_set(current.item.intervals)))
        else:
            high = "" if current.high is None else str(current.high)
            pending.extend((f"){{{current.low},{high}}}", current.item, "(?:"))
    return "".join(pieces)


def _repeated_size(size: int, low: int, high: int | None) -> int:
    """Return the instructions of an item of ``size`` instructions, ``low`` to ``high`` times.

    The item is written ``low`` times, or ``high - low`` times more, each behind an instruction that
    may skip it. When ``high`` is ``None``, the last copy loops back with one more instruction, and
    with no copy the item is written once in a loop of two. An item that writes no instruction
    matches only the empty string, and so does its repetition, which writes none either.
    """
    if not size:
        return 0
    if high is None:
        return low * size + 1 if low else size + 2
    return low * size + (high - low) * (size + 1)


_BEYOND = MAX_PROGRAM + 1
"""What a size beyond the bound is counted as, so that nested counts keep the sizes small."""


def _parts(node: Node) -> tuple[Node, ...]:
    """Return the nodes whose instructions those of ``node`` are made of."""
    if isinstance(node, Seq):
        return node.items
    if isinstance(node, Alt):
        return node.options
    if isinstance(node, Repeat) and not isinstance(node.item, CharSet):
        return (node.item,)
    return ()


def _sizes(tree: Node) -> dict[int, int]:
    """Return the instructions that the program of each node of ``tree`` has, by the node's ``id``.

    A size beyond ``MAX_PROGRAM`` is counted as ``_BEYOND``. The sizes are those ``compile_program``
    writes, worked out from the tree alone, without writing any instruction, and without recursion:
    the nodes are listed parents first, then summed from the last, each after its parts.
    """
    listed: list[Node] = []
    pending = [tree]
    while pending:
        node = pending.pop()
        listed.append(node)
        pending.extend(_parts(node))
    sizes: dict[int, int] = {}
    for node in reversed(listed):
        found = [sizes[id(part)] for part in _parts(node)]
        if isinstance(node, Seq):
            total = sum(found)
        elif isinstance(node, Alt):
            total = sum(found) + 2 * (len(found) - 1)
        elif isinstance(node, Repeat) and found:
            total = _repeated_size(found[0], node.low, node.high)
        else:
            # A class, an anchor, or a repetition of a class: one instruction.
            total = 1
        sizes[id(node)] = min(total, _BEYOND)
    return sizes


# --- Matching ---------------------------------------------------------------------------------
#
# A pattern is matched by a program, in the manner of Thompson and Pike: the program is a list of
# instructions, and the text is read once, from left to right, while the set of instructions that
# wait for the next code point is kept. No instruction enters the set twice at one position, so
# the work at each position is bounded by the size of the program, and a match takes time that
# grows with the length of the text times the size of the program, never exponentially.
#
# A repetition of one class is the single instruction ``_RUN``, which keeps the threads inside it as
# the positions where they entered it, the oldest first, so that the count of each is the distance
# from there and nothing is written as the counts grow. At each position a run takes in one thread
# at most, and drops those that have read more than the most from the front, so its work is bounded
# by a constant, whatever its counts and the length of the text. It keeps one thread for each
# position since the most (or, unbounded, the least) was last reached, at most one for each code
# point of the text: the memory of a match grows with the length of the text times the number of
# runs, and its time with the length of the text times the size of the program.

_CHAR = 0
"""One code point of ``sets[pc]``, then on to ``pc + 1``."""
_RUN = 1
"""Code points of ``sets[pc]``, from ``lows[pc]`` to ``highs[pc]`` of them, then ``pc + 1``."""
_SPLIT = 2
"""On to ``pc + 1`` and to ``targets[pc]``, both."""
_JUMP = 3
"""On to ``targets[pc]``."""
_START = 4
"""On to ``pc + 1`` at the start of the text only."""
_END = 5
"""On to ``pc + 1`` at the end of the text only."""
_MATCH = 6
"""The pattern has matched."""


@dataclass(frozen=True, slots=True)
class _Label:
    """Where the next instruction written is: the target ``number`` names."""

    number: int


@dataclass(frozen=True, slots=True)
class _Split:
    """Write a ``_SPLIT`` to the label ``number``."""

    number: int


@dataclass(frozen=True, slots=True)
class _Jump:
    """Write a ``_JUMP`` to the label ``number``."""

    number: int


@dataclass(frozen=True, slots=True)
class _Copies:
    """Write ``item`` ``count`` times, each behind a ``_SPLIT`` that may skip it when ``optional``.

    The copies are written one at a time, so that no list of them is ever made: however large the
    count, writing it costs no more than the instructions that it writes.
    """

    item: Node
    count: int
    optional: bool = False


type _Task = Node | _Label | _Split | _Jump | _Copies


def _expansion(node: Seq | Alt | Repeat | _Copies, labels: list[int]) -> list[_Task]:
    """Return the tasks that write ``node``, in order; ``labels`` holds the next label's number.

    A repetition of anything but a class repeats its item: ``low`` copies, then a loop when it is
    unbounded, or ``high - low`` copies more, each of which may be skipped (``_Copies``). Copies
    are written one, then the rest.
    """
    if isinstance(node, _Copies):
        return _copy(node, labels)
    if isinstance(node, Seq):
        return list(node.items)
    if isinstance(node, Alt):
        end = _fresh(labels)
        tasks: list[_Task] = []
        for option in node.options[:-1]:
            following = _fresh(labels)
            tasks.extend((_Split(following), option, _Jump(end), _Label(following)))
        tasks.extend((node.options[-1], _Label(end)))
        return tasks
    item, low, high = node.item, node.low, node.high
    if high is None:
        loop = _fresh(labels)
        if low:
            # The last copy loops back to itself.
            return [_Copies(item, low - 1), _Label(loop), item, _Split(loop)]
        out = _fresh(labels)
        return [_Label(loop), _Split(out), item, _Jump(loop), _Label(out)]
    return [_Copies(item, low), _Copies(item, high - low, optional=True)]


def _copy(copies: _Copies, labels: list[int]) -> list[_Task]:
    """Return the tasks that write the first of ``copies``, then the rest of them."""
    if copies.count <= 0:
        return []
    rest = _Copies(copies.item, copies.count - 1, optional=copies.optional)
    if not copies.optional:
        return [copies.item, rest]
    skip = _fresh(labels)
    return [_Split(skip), copies.item, _Label(skip), rest]


def _fresh(labels: list[int]) -> int:
    # Any step gives labels that differ from one another and from 0, which marks no label.
    labels[0] += 1  # pragma: no mutate - see above
    return labels[0]


@dataclass(frozen=True, slots=True)
class _Program:
    """The instructions of a pattern; the instruction at ``pc`` is ``ops[pc]`` with its operands.

    ``sets`` are the code points of a ``_CHAR`` or a ``_RUN``, ``lows`` and ``highs`` the counts of
    a ``_RUN``, ``targets`` where a ``_SPLIT`` or a ``_JUMP`` goes; each is empty or 0 elsewhere.
    """

    ops: tuple[int, ...]
    sets: tuple[Intervals, ...]
    targets: tuple[int, ...]
    lows: tuple[int, ...]
    highs: tuple[int | None, ...]

    def search(self, text: str) -> bool:  # noqa: PLR0912, PLR0915 - one loop: no call at each step
        """Whether the program matches some part of ``text``.

        A thread is an instruction, or, inside a ``_RUN``, the position where it entered the run. A
        thread starts at the first instruction at each position, so the match is unanchored. At each
        position the threads are followed to the instructions that wait for a code point (each
        instruction once), then each of those reads the code point or drops its threads. The loop
        calls no function of this module, so that a match costs no more than its own steps.
        """
        ops, sets, targets, lows, highs = self.ops, self.sets, self.targets, self.lows, self.highs
        end = len(text)
        stepped: list[int] = []
        # The threads inside each run, by the position where each entered it, the oldest first:
        # ``position - entered`` is the count of the class it has read.
        runs: dict[int, deque[int]] = {}
        # The loop ends at the ``break`` at the end of the text, whatever the range says beyond it.
        for position in range(end + 1):  # pragma: no mutate - see above
            threads = [*stepped, 0]
            # A run may end where its oldest thread has read the least of its count: the others
            # have read fewer, and none has read more than the most (they are dropped before).
            threads.extend(
                pc + 1 for pc, entered in runs.items() if position - entered[0] >= lows[pc]
            )
            waiting: list[int] = []
            seen: set[int] = set()
            # Each instruction is followed once and pushes two threads at most: a closure that
            # takes longer (a defect) is stopped here.
            budget = len(threads) + 3 * len(ops)  # pragma: no mutate - see above
            while threads:
                budget -= 1  # pragma: no mutate - see the budget above
                if budget < 0:  # pragma: no mutate - see the budget above
                    raise RuntimeError("no progress")  # pragma: no mutate - see the budget above
                pc = threads.pop()
                if pc in seen:
                    continue
                seen.add(pc)
                op = ops[pc]
                if op == _MATCH:
                    return True
                if op == _CHAR:
                    waiting.append(pc)
                elif op == _RUN:
                    # A thread enters the run here, with a count of 0: it may end at once when
                    # the least is 0.
                    runs.setdefault(pc, deque()).append(position)
                    if not lows[pc]:
                        threads.append(pc + 1)
                elif op == _SPLIT:
                    threads.extend((pc + 1, targets[pc]))
                elif op == _JUMP:
                    threads.append(targets[pc])
                elif (op == _START and position == 0) or (op == _END and position == end):
                    threads.append(pc + 1)
            if position == end:
                break
            code_point = ord(text[position])
            after = position + 1
            stepped = []
            for pc in waiting:
                index = bisect_right(sets[pc], (code_point, MAX_CODE_POINT)) - 1
                if index >= 0 and code_point <= sets[pc][index][1]:
                    stepped.append(pc + 1)
            for pc in list(runs):
                index = bisect_right(sets[pc], (code_point, MAX_CODE_POINT)) - 1
                if index < 0 or code_point > sets[pc][index][1]:
                    # Not of the class: every thread of the run is dropped.
                    del runs[pc]
                    continue
                # One more of the class: every count grows by one, with nothing to write, since
                # the counts are kept as the positions where they began. A thread that has read
                # more than the most is dropped, from the oldest on. In an unbounded run, a count
                # from the least on can do whatever a larger one can: one such thread is kept.
                # Each thread enters once and leaves once, so the work at each position is bounded
                # by the number of runs, whatever the counts and the length of the text.
                kept = runs[pc]
                high = highs[pc]
                if high is None:
                    # Only memory: threads left in the run give the same answers.
                    least = lows[pc]
                    while len(kept) > 1 and after - kept[1] >= least:  # pragma: no mutate - memory
                        kept.popleft()
                    continue
                while kept and after - kept[0] > high:
                    kept.popleft()
                if not kept:
                    del runs[pc]
        return False


def compile_program(tree: Node) -> _Program:
    """Return the program of ``tree``, written from a list of tasks, without recursion.

    Raise ``PatternTooLargeError`` before writing anything when the program would have more than
    ``MAX_PROGRAM`` instructions. The bound is checked again at each instruction written, so that
    no way of expanding the tree can write more, whatever ``_sizes`` says.
    """
    sizes = _sizes(tree)
    if sizes[id(tree)] > MAX_PROGRAM:
        raise PatternTooLargeError(MAX_PROGRAM)
    ops: list[int] = []
    sets: list[Intervals] = []
    goes: list[int] = []
    lows: list[int] = []
    highs: list[int | None] = []
    where: dict[int, int] = {}
    labels = [0]  # pragma: no mutate - labels count up from it; any start but -1 gives no 0
    pending: list[_Task] = [tree]
    while pending:
        task = pending.pop()
        if isinstance(task, _Label):
            where[task.number] = len(ops)
            continue
        intervals: Intervals = ()
        high: int | None = None
        op, label, low = _CHAR, 0, 0
        if isinstance(task, _Split | _Jump):
            op, label = (_SPLIT if isinstance(task, _Split) else _JUMP), task.number
        elif isinstance(task, Start | End):
            op = _START if isinstance(task, Start) else _END
        elif isinstance(task, CharSet):
            intervals = task.intervals
        elif isinstance(task, Repeat) and isinstance(task.item, CharSet):
            op, intervals, low, high = _RUN, task.item.intervals, task.low, task.high
        elif isinstance(task, Repeat) and not sizes[id(task.item)]:
            # A repetition of an item that writes nothing writes nothing (``_repeated_size``).
            continue
        else:
            pending.extend(reversed(_expansion(task, labels)))
            continue
        ops.append(op)
        if len(ops) > MAX_PROGRAM:
            # Never with the sizes above, which are exact: a defect of theirs stops here.
            raise PatternTooLargeError(MAX_PROGRAM)  # pragma: no mutate - see above
        sets.append(intervals)
        goes.append(label)
        lows.append(low)
        highs.append(high)
    ops.append(_MATCH)
    sets.append(())
    goes.append(0)  # pragma: no mutate - no label: any false value reads as none
    lows.append(0)
    highs.append(None)
    targets = tuple(where[label] if label else 0 for label in goes)
    return _Program(tuple(ops), tuple(sets), targets, tuple(lows), tuple(highs))


@dataclass(slots=True)
class PortablePattern:
    """A pattern of the subset, with the profile's meaning; its program is written when first used.

    ``program`` matches it: it is compiled the first time it is asked for, so that a pattern that is
    only checked, never matched, costs no more than its tree. ``python`` is the same pattern written
    for ``re``: the reference of its meaning, against which the tests compare the program; it is
    never used to match, since ``re`` takes exponential time on some patterns. Both raise
    ``PatternTooLargeError`` for a pattern beyond ``MAX_PROGRAM``, and so does ``search``.
    """

    source: str
    tree: Node
    compiled: _Program | None = field(default=None, repr=False, compare=False)

    @property
    def program(self) -> _Program:
        """The program of the pattern, compiled once."""
        if self.compiled is None:
            self.compiled = compile_program(self.tree)
        return self.compiled

    @property
    def python(self) -> str:
        """The pattern written for ``re``; only for a pattern within ``MAX_PROGRAM``.

        The program is compiled first, which checks the bound at each instruction it writes: a tree
        beyond it, which may nest counts beyond ``re``, is never written out.
        """
        if self.program.ops:
            return to_python(self.tree)
        raise AssertionError  # pragma: no mutate - unreachable: a program ends with its match

    def search(self, text: str) -> bool:
        """Whether the pattern matches some part of ``text``: the profile's unanchored match."""
        return self.program.search(text)


def compile_portable(pattern: str) -> PortablePattern:
    """Return ``pattern`` read; raise ``NotPortableError`` when it is outside the subset.

    Its program is compiled when it is first matched, and only then can the bound of this engine,
    ``PatternTooLargeError``, be met.
    """
    return PortablePattern(pattern, parse_portable(pattern))
