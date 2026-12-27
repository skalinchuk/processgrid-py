"""Aggregates of scores and the comparisons with thresholds and baselines, at their edges."""

from fractions import Fraction

import pytest

from processgrid.core.evaluation.aggregates import AGGREGATES, aggregate, fall, passes, regresses

F = Fraction


@pytest.mark.parametrize(
    ("kind", "scores", "value"),
    [
        ("mean", [F(1), F(0), F(0)], F(1, 3)),
        ("mean", [F(1, 2)], F(1, 2)),
        ("mean", [F(1), F(1, 2)], F(3, 4)),
        ("median", [F(9, 10), F(1, 10), F(1, 2)], F(1, 2)),
        ("median", [F(1), F(0), F(0), F(1)], F(1, 2)),
        ("median", [F(3, 10), F(1, 10), F(4, 10), F(2, 10)], F(1, 4)),
        ("median", [F(7, 10)], F(7, 10)),
        ("median", [F(1), F(0)], F(1, 2)),
        ("min", [F(1), F(0), F(1, 2)], F(0)),
        ("min", [F(1, 3)], F(1, 3)),
    ],
)
def test_aggregates(kind: str, scores: list[Fraction], value: Fraction) -> None:
    assert aggregate(kind, scores) == value
    assert aggregate(kind, list(reversed(scores))) == value


def test_the_aggregates() -> None:
    assert AGGREGATES == ("mean", "median", "min")


def test_no_score_has_no_aggregate() -> None:
    for kind in AGGREGATES:
        with pytest.raises(ValueError, match=r"^there is no score to aggregate$"):
            aggregate(kind, [])


def test_an_unknown_aggregate_is_refused() -> None:
    with pytest.raises(ValueError, match="not an aggregate"):
        aggregate("max", [F(1)])


def test_a_threshold_reached_exactly_passes() -> None:
    assert passes(F(1, 2), F(1, 2))
    assert passes(F(1, 2) + F(1, 10**9), F(1, 2))
    assert not passes(F(1, 2) - F(1, 10**9), F(1, 2))
    assert passes(F(0), F(0))


def test_a_fall_equal_to_max_regression_does_not_regress() -> None:
    assert not regresses(F(85, 100), F(9, 10), F(5, 100))
    assert regresses(F(85, 100) - F(1, 10**9), F(9, 10), F(5, 100))
    assert not regresses(F(9, 10), F(9, 10), F(0))
    assert regresses(F(9, 10) - F(1, 10**9), F(9, 10), F(0))
    assert not regresses(F(1), F(1, 2), F(0))


def test_fall() -> None:
    assert fall(F(1, 2), F(3, 4)) == F(1, 4)
    assert fall(F(3, 4), F(1, 2)) == 0
    assert fall(F(1, 2), F(1, 2)) == 0
