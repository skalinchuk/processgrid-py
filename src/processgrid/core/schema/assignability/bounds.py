"""The numbers of a schema in exact rational arithmetic: bounds, step and lattice.

Every keyword is the exact decimal it is written with; nothing is rounded to binary floating point
or to the precision of a decimal context.
"""

import itertools
import math
from dataclasses import dataclass
from fractions import Fraction
from functools import partial

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.assignability.values import exact, is_number

MAX_ENUMERATION = 1000
"""The most values the algorithm enumerates; a larger set is compared by its bounds."""


@dataclass(frozen=True, slots=True)
class Bound:
    """A bound of a set of numbers: its value, and whether the value itself is excluded."""

    value: Fraction
    open: bool


def keyword(schema: JsonObject, name: str) -> Fraction | None:
    """Return the exact value of the numeric keyword ``name``, or ``None`` when it is absent."""
    value = schema.get(name)
    return exact(value) if is_number(value) else None


def count(schema: JsonObject, name: str) -> int | None:
    """Return the value of a keyword that counts (a length or a number of items), or ``None``."""
    value = keyword(schema, name)
    return None if value is None else math.floor(value)


def lower(schema: JsonObject) -> Bound | None:
    """Return the lower bound: ``minimum``, closed, or ``exclusiveMinimum``, open.

    With both, the greater.

    When both are equal, the open one.
    """
    closed, opened = keyword(schema, "minimum"), keyword(schema, "exclusiveMinimum")
    if opened is not None and (closed is None or opened >= closed):
        return Bound(opened, open=True)
    return None if closed is None else Bound(closed, open=False)


def upper(schema: JsonObject) -> Bound | None:
    """Return the upper bound: ``maximum``, closed, or ``exclusiveMaximum``, open.

    With both, the lesser.

    When both are equal, the open one.
    """
    closed, opened = keyword(schema, "maximum"), keyword(schema, "exclusiveMaximum")
    if opened is not None and (closed is None or opened <= closed):
        return Bound(opened, open=True)
    return None if closed is None else Bound(closed, open=False)


def lcm(left: Fraction, right: Fraction) -> Fraction:
    """Return the least common multiple of two positive rationals a/b and c/d.

    It is lcm(a, c) / gcd(b, d), the fractions in lowest terms.
    """
    return Fraction(
        math.lcm(left.numerator, right.numerator), math.gcd(left.denominator, right.denominator)
    )


def declared(schema: JsonObject) -> tuple[str, ...]:
    """Return the type names a schema declares: none, one, or two for a nullable type."""
    value: JsonValue = schema.get("type")
    if isinstance(value, str):
        return (value,)
    if isinstance(value, list):
        return tuple(name for name in value if isinstance(name, str))
    return ()


def multiple_of(schema: JsonObject) -> Fraction | None:
    """Return the exact value of ``multipleOf``, or ``None`` when it is absent."""
    return keyword(schema, "multipleOf")


def step(schema: JsonObject, *, integer: bool) -> Fraction | None:
    """Return the step: ``multipleOf``; for integers its lcm with 1, or 1 without it."""
    multiple = multiple_of(schema)
    if not integer:
        return multiple
    return Fraction(1) if multiple is None else lcm(multiple, Fraction(1))


def integral(schema: JsonObject) -> bool:
    """Tell whether every number the schema admits is an integer, by type or ``multipleOf``."""
    multiple = multiple_of(schema)
    return "integer" in declared(schema) or (multiple is not None and multiple.denominator == 1)


def first(bound: Bound | None, size: Fraction) -> Fraction | None:
    """Return the least multiple of ``size`` above a lower bound, or on it when it is closed."""
    if bound is None:
        return None
    multiple = math.floor(bound.value / size) + 1 if bound.open else math.ceil(bound.value / size)
    return multiple * size


def last(bound: Bound | None, size: Fraction) -> Fraction | None:
    """Return the greatest multiple of ``size`` below an upper bound, or on it when it is closed."""
    if bound is None:
        return None
    multiple = math.ceil(bound.value / size) - 1 if bound.open else math.floor(bound.value / size)
    return multiple * size


@dataclass(frozen=True, slots=True)
class Numbers:
    """The numbers of a source as the facet compares them.

    ``points`` lists them when there are at most ``MAX_ENUMERATION`` (an empty tuple for a source
    with no number); otherwise it is ``None`` and ``low``, ``high`` and ``step`` describe them.
    """

    low: Bound | None
    high: Bound | None
    step: Fraction | None
    points: tuple[Fraction, ...] | None


def numbers(schema: JsonObject, *, integer: bool) -> Numbers:
    """Return the numbers a source schema admits, of the type ``integer`` or ``number``."""
    low, high, size = lower(schema), upper(schema), step(schema, integer=integer)
    if size is not None:
        start, end = first(low, size), last(high, size)
        low = None if start is None else Bound(start, open=False)
        high = None if end is None else Bound(end, open=False)
        if start is not None and end is not None:
            if start > end:
                return Numbers(low, high, size, ())
            total = (end - start) / size + 1
            if total <= MAX_ENUMERATION:
                points = tuple(start + index * size for index in range(int(total)))
                return Numbers(low, high, size, points)
        return Numbers(low, high, size, None)
    if low is not None and high is not None:
        if low.value > high.value or (low.value == high.value and (low.open or high.open)):
            return Numbers(low, high, None, ())
        if low.value == high.value:
            return Numbers(low, high, None, (low.value,))
    return Numbers(low, high, None, None)


# Counterexamples: numbers of a source that a target rejects. Each function takes the numbers of a
# source that are not listed (``points`` is ``None``), as the facet compares them: a lattice has a
# closed bound at each end it has, and an interval has two distinct ends or fewer.


def _negated(bound: Bound | None) -> Bound | None:
    return None if bound is None else Bound(-bound.value, bound.open)


def mirrored(found: Numbers) -> Numbers:
    """Return the negations of the numbers ``found``: the lower bound becomes the upper."""
    return Numbers(_negated(found.high), _negated(found.low), found.step, None)


def below(found: Numbers, limit: Fraction) -> Fraction:
    """Return a number of ``found`` below ``limit``, or ``limit`` when it is the closed lower end.

    The source must have one: its lower end is below ``limit``, or on it and closed, or it has
    none. A target whose lower bound is ``limit`` rejects that number, open or closed.
    """
    low, high = found.low, found.high
    if low is not None and not low.open:
        return low.value
    ceiling = limit if high is None else min(limit, high.value)
    if low is not None:
        return (low.value + ceiling) / 2
    if found.step is not None:
        return (math.ceil(ceiling / found.step) - 1) * found.step
    return ceiling - 1


def above(found: Numbers, limit: Fraction) -> Fraction:
    """Return a number of ``found`` above ``limit``, or ``limit`` as the closed upper end."""
    return -below(mirrored(found), -limit)


def off_step(found: Numbers, size: Fraction) -> Fraction:
    """Return a number of ``found`` that is not a multiple of ``size``.

    The source must have one: it has no step, or its step is not a multiple of ``size``. Two
    numbers of the source closer than ``size`` and apart from each other are not both multiples.
    """
    low, high = found.low, found.high
    if low is None and high is not None:
        return -off_step(mirrored(found), size)
    base = Fraction(0) if low is None else low.value
    if found.step is not None:
        candidates = (base, base + found.step)
    else:
        # Inside an interval: from above its lower end, two numbers less than ``size`` apart.
        width = size if high is None else min(size, high.value - base)
        candidates = (base + width / 4, base + width / 2)
    near, far = candidates
    return near if (near / size).denominator != 1 else far


def _nth(found: Numbers, index: int) -> Fraction:
    """Return the number ``index`` of ``found``, counted from an end: they are all distinct.

    A lattice counts its points from its lower end, from its upper end without one, and from 0
    without either; an interval counts inwards from an end, or the integers from 0 without one.
    """
    low, high, size = found.low, found.high, found.step
    if size is not None:
        if low is None and high is not None:
            return high.value - index * size
        return (Fraction(0) if low is None else low.value) + index * size
    if low is not None and high is not None:
        return low.value + (high.value - low.value) / (1 << (index + 1))
    if low is not None:
        return low.value + index + 1
    if high is not None:
        return high.value - index - 1
    return Fraction(index)


def unlisted(found: Numbers, listed: set[Fraction]) -> Fraction | None:
    """Return a number of ``found`` that is not in ``listed``, or ``None`` when there is none.

    The numbers are tried in turn from an end of the source; one of the first ``len(listed) + 1``
    is not listed, unless a lattice with both ends runs out of points first.
    """
    # Only a lattice with both ends runs out of numbers: the others never pass the upper end.
    end = found.high
    sequence = map(partial(_nth, found), itertools.count())
    within = itertools.takewhile(lambda value: end is None or value <= end.value, sequence)
    return next((value for value in within if value not in listed), None)
