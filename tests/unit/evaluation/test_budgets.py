"""Durations, latency percentiles by the nearest rank, and cost budgets in minor units."""

import pytest

from processgrid.core.evaluation.budgets import (
    PERCENTILES,
    Latencies,
    Money,
    cost_holds,
    latencies,
    milliseconds,
    percentile,
    sums,
    within,
)


@pytest.mark.parametrize(
    ("duration", "length"),
    [
        ("1ms", 1),
        ("3s", 3000),
        ("2m", 120_000),
        ("1h", 3_600_000),
        ("1d", 86_400_000),
        ("1h30m", 5_400_000),
        ("1d2h3m4s5ms", 93_784_005),
        ("0s", 0),
        ("2500ms", 2500),
    ],
)
def test_milliseconds(duration: str, length: int) -> None:
    assert milliseconds(duration) == length


@pytest.mark.parametrize("duration", ["", "3", "1s1h", "01s", "1.5s", "s", "1 s", "1w"])
def test_a_text_that_is_no_duration_is_refused(duration: str) -> None:
    with pytest.raises(ValueError, match="not a duration"):
        milliseconds(duration)


def test_the_percentile_is_the_nearest_rank() -> None:
    twenty = list(range(100, 2100, 100))
    assert percentile(twenty, 95) == 1900
    assert percentile(twenty, 99) == 2000
    assert percentile(twenty, 50) == 1000
    assert percentile(twenty, 90) == 1800
    assert percentile([5], 50) == 5
    assert percentile([5], 99) == 5
    assert percentile([300, 100, 200], 50) == 200
    assert percentile([300, 100, 200], 1) == 100
    assert percentile([300, 100, 200], 100) == 300
    ten = list(range(1, 11))
    assert percentile(ten, 90) == 9
    assert percentile(ten, 91) == 10
    # The rank is p hundredths of the count, rounded up: the first percentile of 101 is the 2nd.
    assert percentile(list(range(101)), 1) == 1


def test_no_latency_has_no_percentile() -> None:
    with pytest.raises(ValueError, match=r"^there is no latency$"):
        percentile([], 50)


@pytest.mark.parametrize("p", [0, 101, -1])
def test_a_percentile_is_from_one_to_a_hundred(p: int) -> None:
    with pytest.raises(ValueError, match="not a percentile"):
        percentile([1], p)


def test_latencies_and_their_text() -> None:
    found = latencies([100, 300])
    assert found == Latencies(100, 300, 300, 300)
    assert found.to_json() == {"p50": "100ms", "p90": "300ms", "p95": "300ms", "p99": "300ms"}
    assert PERCENTILES == (50, 90, 95, 99)
    assert [found.at(f"p{p}") for p in PERCENTILES] == [100, 300, 300, 300]


def test_a_latency_at_its_limit_holds() -> None:
    measured = Latencies(1000, 2000, 3000, 4000)
    assert within(measured, {"p95": 3000})
    assert not within(measured, {"p95": 2999})
    assert within(measured, {})
    assert within(measured, {"p50": 1000, "p99": 4000})
    assert not within(measured, {"p50": 1000, "p99": 3999})
    assert not within(measured, {"p90": 1999})


def test_the_cost_budget_is_a_mean_compared_without_dividing() -> None:
    eur = "EUR"
    assert cost_holds([Money(2, eur), Money(1, eur)], Money(2, eur))
    assert cost_holds([Money(4, eur), Money(0, eur)], Money(2, eur))
    assert not cost_holds([Money(4, eur), Money(1, eur)], Money(2, eur))
    assert cost_holds([Money(0, eur)], Money(0, eur))
    assert not cost_holds([Money(1, eur)], Money(0, eur))


def test_a_cost_in_another_currency_breaks_the_budget() -> None:
    assert not cost_holds([Money(0, "USD")], Money(5, "EUR"))
    assert not cost_holds([Money(1, "EUR"), Money(0, "USD")], Money(5, "EUR"))


def test_sums_by_currency_in_order_of_the_code() -> None:
    found = sums([Money(2, "USD"), Money(1, "EUR"), Money(3, "USD"), Money(4, "CHF")])
    assert found == [Money(4, "CHF"), Money(1, "EUR"), Money(5, "USD")]
    assert sums([]) == []
    assert Money(4, "CHF").to_json() == {"amount": 4, "currency": "CHF"}
