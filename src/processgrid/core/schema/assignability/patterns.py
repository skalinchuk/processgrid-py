"""Inclusion of the languages of two string schemas, as far as ``pattern`` and lengths go.

The language of a string schema is the set of strings in which its pattern matches some part, the
pattern being unanchored (``^`` matches only at the start of the input and ``$`` only at its end),
and whose length in code points is within its bounds. A pattern of the portable subset denotes a
regular language, so inclusion is decided exactly:

- each side is a nondeterministic automaton built from the syntax tree of its pattern, wrapped in
  loops over every code point before and after it;
- the code points are partitioned into the cells that no class of either side splits, and one
  code point of each cell stands for all of it;
- the product of the two automata is searched breadth first, each side made deterministic lazily
  by the subset construction, with a counter of the length capped above every length bound, for
  a string the source accepts and the target does not. Breadth first, the first one found is a
  shortest one.

A subset of states is an ``int`` whose bit ``i`` is state ``i``. Two limits bound the work: a
repetition count above ``MAX_REPETITION`` is not decided (``RepetitionError``), as the
specification fixes; and the number of states, of the automata and of the product, has a budget
of this engine's (``TooLargeError``).
"""

from bisect import bisect_right
from collections import deque
from dataclasses import dataclass

from processgrid.core.schema.regex_syntax import (
    MAX_CODE_POINT,
    Alt,
    CharSet,
    End,
    Intervals,
    Repeat,
    Seq,
    Start,
)
from processgrid.core.schema.regex_syntax import Node as Pattern

MAX_REPETITION = 200
"""The largest count of a repetition that is decided, the lower or the upper one."""

MAX_AUTOMATON_STATES = 20_000
"""The most states the automaton of one pattern may have."""

MAX_SEARCHED = 50_000
"""The most states of the product the search may reach."""

_EVERY: Intervals = ((0, MAX_CODE_POINT),)
# Readable code points, chosen to stand for their cell when it has one: a, A, 0, space.
_PREFERRED = (0x61, 0x41, 0x30, 0x20)


class RepetitionError(Exception):
    """A repetition counts more than ``MAX_REPETITION``: the inclusion is not decided."""

    def __init__(self, count: int) -> None:
        """Keep the count that is too large."""
        super().__init__(f"a repetition of the pattern counts {count}, more than {MAX_REPETITION}")
        self.count = count


class TooLargeError(Exception):
    """The automata or their product exceed the budget of states: no answer is given."""


@dataclass(frozen=True, slots=True)
class Language:
    """The strings a string schema admits: ``pattern`` (``None``: any) and lengths from ``least``.

    ``most`` ``None`` leaves the length unbounded above.
    """

    pattern: Pattern | None
    least: int = 0
    most: int | None = None

    def admits_length(self, length: int) -> bool:
        """Tell whether a string of ``length`` code points is within the bounds."""
        return self.least <= length and (self.most is None or length <= self.most)


def check_repetitions(pattern: Pattern) -> None:
    """Raise ``RepetitionError`` when a repetition of ``pattern`` counts more than allowed."""
    pending = [pattern]
    # The list grows as it is read: every node of the tree is read once.
    for node in pending:
        if isinstance(node, Seq):
            pending.extend(node.items)
        elif isinstance(node, Alt):
            pending.extend(node.options)
        elif isinstance(node, Repeat):
            for counted in (node.low, node.high):
                if counted is not None and counted > MAX_REPETITION:
                    raise RepetitionError(counted)
            pending.append(node.item)


class _Automaton:
    """The automaton of one side; ``begin`` and ``final`` loop over every code point.

    Edges carry a set of code points, or nothing (``empty``), or one of the assertions ``^``
    (``at_start``) and ``$`` (``at_end``), which hold only at the start and at the end of the input.
    """

    def __init__(self, pattern: Pattern | None) -> None:
        """Build the automaton of ``pattern``; ``None`` accepts every string."""
        self.moves: list[list[tuple[Intervals, int]]] = []
        self.empty: list[list[int]] = []
        self.at_start: list[list[int]] = []
        self.at_end: list[list[int]] = []
        # The final state is state 0: a subset that has state 0 accepts.
        self.final, self.begin = self._state(), self._state()
        self.moves[self.begin].append((_EVERY, self.begin))
        self.moves[self.final].append((_EVERY, self.final))
        if pattern is None:
            self.empty[self.begin].append(self.final)
        else:
            self._build(pattern, self.begin, self.final)
        self._closures: dict[tuple[int, bool, bool], int] = {}
        self._steps: dict[tuple[int, int], int] = {}
        self._reaches: dict[tuple[int, int], int] = {}

    def _state(self) -> int:
        if len(self.moves) == MAX_AUTOMATON_STATES:
            raise TooLargeError
        for edges in (self.moves, self.empty, self.at_start, self.at_end):
            edges.append([])
        return len(self.moves) - 1

    def _build(self, pattern: Pattern, start: int, end: int) -> None:
        """Add the edges that read ``pattern`` from ``start`` to ``end``."""
        if isinstance(pattern, CharSet):
            self.moves[start].append((pattern.intervals, end))
        elif isinstance(pattern, Start):
            self.at_start[start].append(end)
        elif isinstance(pattern, End):
            self.at_end[start].append(end)
        elif isinstance(pattern, Seq):
            self._chain(pattern.items, start, end)
        elif isinstance(pattern, Alt):
            for option in pattern.options:
                self._build(option, start, end)
        else:
            self._repeat(pattern, start, end)

    def _chain(self, items: tuple[Pattern, ...], start: int, end: int) -> None:
        """Add the edges that read ``items`` one after another from ``start`` to ``end``."""
        current = start
        for item in items:
            following = self._state()
            self._build(item, current, following)
            current = following
        self.empty[current].append(end)

    def _repeat(self, pattern: Repeat, start: int, end: int) -> None:
        current = self._state()
        self._chain((pattern.item,) * pattern.low, start, current)
        if pattern.high is None:
            loop = self._state()
            self._build(pattern.item, current, loop)
            self.empty[loop].append(current)
        else:
            for _ in range(pattern.high - pattern.low):
                following = self._state()
                self.empty[current].append(end)
                self._build(pattern.item, current, following)
                current = following
        self.empty[current].append(end)

    def closure(self, states: int, *, first: bool = False, last: bool = False) -> int:
        """Return ``states`` with every state they reach by empty edges and assertions that hold.

        ``first``: the input is at its start; ``last``: at its end.
        """
        key = (states, first, last)
        if key not in self._closures:
            self._closures[key] = self._close(states, first=first, last=last)
        return self._closures[key]

    def _close(self, states: int, *, first: bool, last: bool) -> int:
        found = states
        # Each round adds a state or ends: there are no more rounds than states.
        for _ in self.moves:  # pragma: no branch - a round ends it first
            grown = found
            for state in _members(found):
                targets = self.empty[state]
                if first:
                    targets = targets + self.at_start[state]
                if last:
                    targets = targets + self.at_end[state]
                for target in targets:
                    grown |= 1 << target
            if grown == found:
                break
            found = grown
        return found

    def initial(self) -> int:
        """Return the states before the first code point."""
        return self.closure(1 << self.begin, first=True)

    def accepts(self, states: int, *, first: bool) -> bool:
        """Tell whether the input read so far, ending here, is accepted."""
        # The final state is state 0.
        return self.closure(states, first=first, last=True) & 1 == 1

    def step(self, states: int, cell: int, code_point: int) -> int:
        """Return the states after reading ``code_point``, which stands for the cell ``cell``."""
        key = (states, cell)
        if key not in self._steps:
            found = 0
            for state in _members(states):
                found |= self._reach(state, cell, code_point)
            self._steps[key] = found
        return self._steps[key]

    def _reach(self, state: int, cell: int, code_point: int) -> int:
        """Return the states one state reaches by reading ``code_point``, of the cell ``cell``."""
        key = (state, cell)
        if key not in self._reaches:
            found = 0
            for intervals, target in self.moves[state]:
                if _contains(intervals, code_point):
                    found |= self.closure(1 << target)
            self._reaches[key] = found
        return self._reaches[key]

    def boundaries(self) -> set[int]:
        """Return the code points where a class of the automaton starts or ends."""
        found: set[int] = set()
        for edges in self.moves:
            for intervals, _ in edges:
                for low, high in intervals:
                    found.update((low, high + 1))
        return found


def _members(states: int) -> list[int]:
    """Return the states of a subset."""
    return [index for index, bit in enumerate(reversed(bin(states))) if bit == "1"]


def _contains(intervals: Intervals, code_point: int) -> bool:
    index = bisect_right(intervals, (code_point, MAX_CODE_POINT)) - 1
    return index >= 0 and code_point <= intervals[index][1]


def representatives(boundaries: set[int]) -> list[int]:
    """Return a code point of each cell that ``boundaries`` cut, a readable one where it can."""
    starts = sorted(b for b in boundaries | {0} if b <= MAX_CODE_POINT)
    chosen = list(starts)
    # The readable code points in the reverse of their preference: the preferred one is put last.
    for point in reversed(_PREFERRED):
        chosen[bisect_right(starts, point) - 1] = point
    return chosen


type _Searched = tuple[int, int, int]


def counterexample(source: Language, target: Language) -> str | None:
    """Return a shortest string that ``source`` admits and ``target`` does not, or ``None``.

    Raise ``TooLargeError`` beyond the budget of states. The limit of repetitions is the
    caller's to check, by ``check_repetitions``: the automata themselves are built for any count.
    """
    left, right = _Automaton(source.pattern), _Automaton(target.pattern)
    # Every length above the largest bound is in or out of each side alike.
    cap = max(b for b in (source.least, source.most, target.least, target.most) if b is not None)
    cap += 1
    points = representatives(left.boundaries() | right.boundaries())
    start: _Searched = (left.initial(), right.initial(), 0)
    parents: dict[_Searched, tuple[_Searched, int] | None] = {start: None}
    queue: deque[_Searched] = deque([start])
    while queue:
        searched = queue.popleft()
        mine, theirs, length = searched
        first = length == 0
        if (
            source.admits_length(length)
            and left.accepts(mine, first=first)
            and not (target.admits_length(length) and right.accepts(theirs, first=first))
        ):
            return _path(parents, searched)
        if source.most is not None and length >= source.most:
            continue
        for cell, point in enumerate(points):
            following = (
                left.step(mine, cell, point),
                right.step(theirs, cell, point),
                min(length + 1, cap),
            )
            if following not in parents:
                if len(parents) == MAX_SEARCHED:
                    raise TooLargeError
                parents[following] = (searched, point)
                queue.append(following)
    return None


def _path(parents: dict[_Searched, tuple[_Searched, int] | None], searched: _Searched) -> str:
    """Return the string read on the way from the start of the search to ``searched``."""
    read: list[str] = []
    entry = parents[searched]
    while entry is not None:
        previous, point = entry
        read.append(chr(point))
        entry = parents[previous]
    return "".join(reversed(read))
