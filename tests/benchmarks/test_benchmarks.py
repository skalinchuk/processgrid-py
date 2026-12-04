"""Benchmarks of the core, gated by ``scripts/verify.sh benchmark``.

Every benchmark is compared with ``calibration``, a fixed pure-Python loop of similar shape
that uses no project code: the gate compares the ratio of the two, not absolute times, so the
baseline carries over between machines of different speed.
"""

from collections.abc import Callable
from typing import Protocol

from processgrid.core.checksum import checksum

ROUNDS = 300
WARMUP_ROUNDS = 10
PAYLOAD = bytes((index * 7919) % 251 for index in range(16 * 1024))


class Benchmark(Protocol):
    """The part of pytest-benchmark's fixture used here, typed (the fixture itself is not)."""

    def pedantic(
        self,
        target: Callable[[bytes], int],
        *,
        args: tuple[bytes],
        rounds: int,
        warmup_rounds: int,
    ) -> int:
        """Run ``target(*args)`` for ``rounds`` measured rounds and return its result."""
        ...


def _calibration(data: bytes) -> int:
    total = 0
    for byte in data:
        total = (total + byte) % 65521
    return total


def test_calibration(benchmark: Benchmark) -> None:
    result = benchmark.pedantic(
        _calibration, args=(PAYLOAD,), rounds=ROUNDS, warmup_rounds=WARMUP_ROUNDS
    )
    assert result == sum(PAYLOAD) % 65521


def test_checksum_16k(benchmark: Benchmark) -> None:
    result = benchmark.pedantic(
        checksum, args=(PAYLOAD,), rounds=ROUNDS, warmup_rounds=WARMUP_ROUNDS
    )
    assert result == checksum(PAYLOAD)
