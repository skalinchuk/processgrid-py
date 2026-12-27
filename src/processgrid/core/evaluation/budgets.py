"""Latencies, costs and their budgets (``H-EVAL-9``, ``H-EVAL-10``).

Latencies are whole milliseconds; a duration of a budget is its length in milliseconds. The
percentile *p* of *N* latencies is the latency at position ceil(*p* * *N* / 100) of the latencies in
ascending order, counting from 1: the nearest rank. Amounts of money are integers of the minor unit
of their currency, never converted and never divided.
"""

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

PERCENTILES = (50, 90, 95, 99)
"""The percentiles a latency budget and a score record give, as ``p50`` to ``p99``."""

_DURATION = re.compile(
    r"(?:(0|[1-9][0-9]*)d)?(?:(0|[1-9][0-9]*)h)?(?:(0|[1-9][0-9]*)m)?"
    r"(?:(0|[1-9][0-9]*)s)?(?:(0|[1-9][0-9]*)ms)?"
)
_UNITS = (86_400_000, 3_600_000, 60_000, 1000, 1)
"""The milliseconds of a day, an hour, a minute, a second and a millisecond."""


def milliseconds(duration: str) -> int:
    """Return the length of a duration such as ``1h30m`` in milliseconds; else ``ValueError``."""
    found = _DURATION.fullmatch(duration)
    if not duration or found is None:
        raise ValueError(f"{duration!r} is not a duration")
    # The pattern has a group for each unit: ``strict`` changes nothing.
    pairs = zip(found.groups(), _UNITS, strict=True)  # pragma: no mutate
    return sum(int(n) * unit for n, unit in pairs if n)


def percentile(latencies: Sequence[int], p: int) -> int:
    """Return the percentile ``p`` of ``latencies`` by the nearest rank; ``ValueError`` for none."""
    if not latencies:
        raise ValueError("there is no latency")
    if not 1 <= p <= 100:
        raise ValueError(f"{p} is not a percentile from 1 to 100")
    rank = -(-p * len(latencies) // 100)
    return sorted(latencies)[rank - 1]


@dataclass(frozen=True, slots=True)
class Latencies:
    """The latencies at ``p50``, ``p90``, ``p95`` and ``p99``, in milliseconds."""

    p50: int
    p90: int
    p95: int
    p99: int

    def at(self, name: str) -> int:
        """Return the latency at the percentile named ``p50`` to ``p99``."""
        values = {"p50": self.p50, "p90": self.p90, "p95": self.p95, "p99": self.p99}
        return values[name]

    def to_json(self) -> dict[str, str]:
        """Return the latencies as a score record writes them, such as ``2210ms``."""
        return {f"p{p}": f"{self.at(f'p{p}')}ms" for p in PERCENTILES}


def latencies(values: Sequence[int]) -> Latencies:
    """Return the four percentiles of ``values``; ``ValueError`` for no value."""
    p50, p90, p95, p99 = (percentile(values, p) for p in PERCENTILES)
    return Latencies(p50, p90, p95, p99)


def within(measured: Latencies, limits: Mapping[str, int]) -> bool:
    """Whether every percentile ``limits`` gives, in milliseconds, holds: a latency at it holds."""
    return all(measured.at(name) <= limit for name, limit in limits.items())


@dataclass(frozen=True, slots=True)
class Money:
    """An amount, an integer of the minor unit, in a currency."""

    amount: int
    currency: str

    def to_json(self) -> dict[str, int | str]:
        """Return the amount as the data writes it."""
        return {"amount": self.amount, "currency": self.currency}


def cost_holds(costs: Sequence[Money], per_case: Money) -> bool:
    """Whether the cost budget holds: every cost in its currency, and the sum at most its share.

    The sum is compared with ``per_case`` times the number of costs, so nothing is divided; a cost
    in another currency is not converted, and the budget then does not hold.
    """
    if any(cost.currency != per_case.currency for cost in costs):
        return False
    return sum(cost.amount for cost in costs) <= per_case.amount * len(costs)


def sums(costs: Iterable[Money]) -> list[Money]:
    """Return the sum of the costs in each currency, in ascending order of the code."""
    totals: dict[str, int] = {}
    for cost in costs:
        totals[cost.currency] = totals.get(cost.currency, 0) + cost.amount
    return [Money(amount, currency) for currency, amount in sorted(totals.items())]
