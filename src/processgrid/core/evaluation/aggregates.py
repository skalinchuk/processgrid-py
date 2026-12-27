"""Aggregation of the scores of a metric, and its comparisons with its limits.

The rules are ``H-EVAL-7``, ``H-EVAL-8`` and ``H-EVAL-12``. Every value is exact; a value exactly at
its limit is on the side that passes: a score equal to its threshold passes, and a fall equal to
``maxRegression`` does not regress.
"""

from collections.abc import Sequence
from fractions import Fraction

AGGREGATES = ("mean", "median", "min")
"""The aggregates a metric can name; ``mean`` when it names none."""


def aggregate(kind: str, scores: Sequence[Fraction]) -> Fraction:
    """Return the aggregate ``kind`` of ``scores``; ``ValueError`` for no score or another kind.

    ``mean`` is the arithmetic mean; ``median`` the middle score in ascending order, or the mean of
    the two middle scores of an even number; ``min`` the lowest.
    """
    if kind not in AGGREGATES:
        raise ValueError(f"{kind!r} is not an aggregate")
    if not scores:
        raise ValueError("there is no score to aggregate")
    if kind == "min":
        return min(scores)
    if kind == "mean":
        total = sum(scores, Fraction(0))  # pragma: no mutate - the start of the sum only types it
        return total / len(scores)
    ordered = sorted(scores)
    middle = len(ordered) // 2
    if len(ordered) % 2:
        return ordered[middle]
    return (ordered[middle - 1] + ordered[middle]) / 2


def passes(score: Fraction, threshold: Fraction) -> bool:
    """Whether a metric passes: its score is at least its threshold."""
    return score >= threshold


def regresses(score: Fraction, baseline: Fraction, max_regression: Fraction) -> bool:
    """Whether a metric regresses: it fell below its baseline by more than ``max_regression``."""
    return baseline - score > max_regression


def fall(score: Fraction, baseline: Fraction) -> Fraction:
    """Return how far ``score`` fell below ``baseline``: 0 when it did not fall."""
    return max(baseline - score, Fraction(0))
