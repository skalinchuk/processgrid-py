"""The syntax tree of a portable regular expression (the type profile's portable subset).

``processgrid.core.schema.regex`` parses a pattern into this tree and compiles it to a program
that matches it; pattern inclusion builds automata from it. Every construct of the subset reduces
to these nodes: a literal, ``.``, an escape and a class are each one ``CharSet``; a group is its
content; every quantifier, lazy or greedy, is a ``Repeat``, since both forms accept the same
strings.
"""

from dataclasses import dataclass

MAX_CODE_POINT = 0x10FFFF
"""The largest Unicode code point."""

type Intervals = tuple[tuple[int, int], ...]
"""A set of code points: sorted, disjoint, non-adjacent, inclusive intervals."""


class NotPortableError(ValueError):
    """A pattern outside the portable subset, with the code-point offset where it goes wrong."""

    def __init__(self, reason: str, position: int) -> None:
        """Keep ``reason``, one sentence, and ``position``, an offset into the pattern."""
        super().__init__(f"{reason} (at offset {position})")
        self.reason = reason
        self.position = position


@dataclass(frozen=True, slots=True)
class CharSet:
    """One code point out of a set."""

    intervals: Intervals


@dataclass(frozen=True, slots=True)
class Start:
    """``^``: the start of the input."""


@dataclass(frozen=True, slots=True)
class End:
    """``$``: the end of the input, and nowhere else."""


@dataclass(frozen=True, slots=True)
class Seq:
    """The items one after another; no items is the empty string."""

    items: "tuple[Node, ...]"


@dataclass(frozen=True, slots=True)
class Alt:
    """One of the options."""

    options: "tuple[Node, ...]"


@dataclass(frozen=True, slots=True)
class Repeat:
    """``item`` at least ``low`` and at most ``high`` times; ``high`` ``None`` is unbounded."""

    item: "Node"
    low: int
    high: int | None


type Node = CharSet | Start | End | Seq | Alt | Repeat
"""A node of the tree."""


def normalise(intervals: list[tuple[int, int]]) -> Intervals:
    """Return the set of the given inclusive intervals, sorted and merged."""
    merged: list[tuple[int, int]] = []
    for low, high in sorted(intervals):
        if merged and low <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], high))
        else:
            merged.append((low, high))
    return tuple(merged)


def complement(intervals: Intervals) -> Intervals:
    """Return the code points from 0 to ``MAX_CODE_POINT`` that are not in ``intervals``."""
    result: list[tuple[int, int]] = []
    next_low = 0
    for low, high in intervals:
        if low > next_low:
            result.append((next_low, low - 1))
        next_low = high + 1
    if next_low <= MAX_CODE_POINT:
        result.append((next_low, MAX_CODE_POINT))
    return tuple(result)
