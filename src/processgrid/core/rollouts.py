"""Canaries: the assignment of a run, the windows of a canary and their verdicts.

The rules are ``H-ROLL-3`` to ``H-ROLL-7``. A run started through a channel with a canary is
**assigned to the canary** when its bucket, a whole number from 0 to 9999 computed from its
identifier alone, is less than the percentage of the canary times 100: at 0 % no run is, at 100 %
every run is. The canary is analysed in windows of the analysis in force, and each window decides
``wait``, ``promote`` or ``abort`` from the number of its runs, the failed ones, and the verdicts of
the suites run on them. Every comparison is exact.

Instants are exact numbers of seconds; a window is a length in seconds.
"""

import itertools
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction

from processgrid.core.evaluation.drift import BUCKETS, bucket_of

WAIT = "wait"
PROMOTE = "promote"
ABORT = "abort"
VERDICTS = (WAIT, PROMOTE, ABORT)
"""The verdicts of a window of a canary."""

_PERCENT = BUCKETS // 100
"""The buckets of one percent."""


def assignment_bucket(run: str) -> int:
    """Return the bucket of ``run``: the first eight bytes of the SHA-256 of its identifier."""
    return bucket_of(run, 0)


def assigned(run: str, percentage: Fraction) -> bool:
    """Whether the run ``run`` starts with the canary version of a canary at ``percentage``."""
    return assignment_bucket(run) < percentage * _PERCENT


@dataclass(frozen=True, slots=True)
class Analysis:
    """A canary analysis: its suites, its window in seconds, ``minRuns`` and ``maxErrorRate``."""

    suites: tuple[str, ...]
    window: Fraction
    max_error_rate: Fraction
    min_runs: int = 1


@dataclass(frozen=True, slots=True)
class Change:
    """A change of the analysis in force at ``at``: ``None`` when none is in force from then."""

    at: Fraction
    analysis: Analysis | None


@dataclass(frozen=True, slots=True)
class Window:
    """A window of a canary that ended: its bounds, the analysis it is analysed by, its runs.

    ``runs`` are the identifiers of its runs in ascending order of the times of their final events
    and then of their identifiers.
    """

    start: Fraction
    end: Fraction
    analysis: Analysis
    runs: tuple[str, ...]


def windows(
    moved: Fraction,
    changes: Sequence[Change],
    until: Fraction,
    runs: Sequence[tuple[str, Fraction]],
) -> list[Window]:
    """Return every window of a canary that ends at or before ``until``, in the order of their ends.

    ``moved`` is when the move that set the canary was carried out; ``changes`` the changes of the
    analysis in force, in the order of their times, none in force before the first; ``runs`` every
    run assigned to the canary, with the time of its final event. A window lasts the window of the
    analysis in force when it begins, and the next follows at once; a change ends the window that
    has not ended, unanalysed, and the next begins at the change. ``ValueError`` when the changes
    are out of order or an analysis has no window. Every window is returned: the caller stops at
    the first that promotes or aborts.
    """
    for earlier, later in itertools.pairwise(changes):
        if later.at < earlier.at:
            raise ValueError("the changes of the analysis are not in the order of their times")
    ordered = sorted(runs, key=lambda run: (run[1], run[0]))
    found: list[Window] = []
    for index, change in enumerate(changes):
        analysis = change.analysis
        if analysis is None:
            continue
        if analysis.window <= 0:
            raise ValueError("a canary analysis needs a window greater than zero")
        stop = until if index + 1 == len(changes) else min(changes[index + 1].at, until)
        first = max(change.at, moved)
        # The windows that end at or before ``stop``: none when it is not after ``first``.
        for number in range((stop - first) // analysis.window):
            start = first + number * analysis.window
            end = start + analysis.window
            held = tuple(run for run, at in ordered if start <= at < end)
            found.append(Window(start, end, analysis, held))
    return found


def verdict(analysis: Analysis, runs: int, failed: int, suites: Sequence[bool]) -> str:
    """Return the verdict of a window (``H-ROLL-7``).

    ``runs`` is the number of its runs, ``failed`` of those that failed, and ``suites`` whether
    each suite run for it passed. ``wait`` with fewer runs than ``minRuns``; ``promote`` when a
    suite was run, every suite passed and the failed runs are at most ``maxErrorRate`` times the
    runs; ``abort`` otherwise.
    """
    if runs < analysis.min_runs:
        return WAIT
    if suites and all(suites) and failed <= analysis.max_error_rate * runs:
        return PROMOTE
    return ABORT
