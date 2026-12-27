"""Canaries: the assignment vectors, the windows of an analysis and the verdict of a window."""

from fractions import Fraction

import pytest

from processgrid.core.rollouts import (
    ABORT,
    PROMOTE,
    VERDICTS,
    WAIT,
    Analysis,
    Change,
    Window,
    assigned,
    assignment_bucket,
    verdict,
    windows,
)

F = Fraction
PERCENTAGES = (F(0), F(5), F(25), F(50), F(100))

# The assignment vectors of the chapter on rollouts: the run, its bucket, and the pointer it starts
# with at 0 %, 5 %, 25 %, 50 % and 100 %.
VECTORS = [
    ("run-003617", 0, "vcccc"),
    ("run-003026", 1, "vcccc"),
    ("run-002949", 500, "vvccc"),
    ("run-000012", 535, "vvccc"),
    ("run-001846", 2500, "vvvcc"),
    ("run-000010", 2994, "vvvcc"),
    ("run-000005", 3353, "vvvcc"),
    ("run-000004", 3932, "vvvcc"),
    ("run-003743", 4999, "vvvcc"),
    ("run-003551", 5000, "vvvvc"),
    ("run-000001", 5530, "vvvvc"),
    ("run-000002", 5895, "vvvvc"),
    ("run-025350", 9999, "vvvvc"),
]


def test_thirteen_assignment_vectors() -> None:
    assert len(VECTORS) == 13
    for run, bucket, pointers in VECTORS:
        assert assignment_bucket(run) == bucket, run
        found = "".join("c" if assigned(run, p) else "v" for p in PERCENTAGES)
        assert found == pointers, run


def test_a_bucket_at_the_percentage_times_a_hundred_starts_the_version() -> None:
    assert not assigned("run-002949", F(5))
    assert assigned("run-002949", F(501, 100))
    assert not assigned("run-003551", F(50))
    assert assigned("run-003551", F(5001, 100))


def test_at_zero_percent_no_run_and_at_a_hundred_every_run_is_assigned() -> None:
    for run, _, _ in VECTORS:
        assert not assigned(run, F(0))
        assert assigned(run, F(100))


HOUR = F(3600)
ONE = Analysis(("live",), HOUR, F(1, 4), min_runs=3)
HALF = Analysis(("live",), HOUR / 2, F(1, 4))


def test_a_change_ends_the_open_window_unanalysed() -> None:
    runs = [("a", F(1200)), ("b", F(4200)), ("c", F(6000)), ("d", F(5400) + 600)]
    found = windows(F(0), [Change(F(0), ONE), Change(F(5400), HALF)], F(7200), runs)
    assert found == [
        Window(F(0), HOUR, ONE, ("a",)),
        Window(F(5400), F(7200), HALF, ("c", "d")),
    ]


def test_the_first_window_begins_at_the_later_of_the_move_and_the_analysis() -> None:
    after_move = windows(F(100), [Change(F(0), HALF)], F(100) + HOUR, [])
    assert [(w.start, w.end) for w in after_move] == [(F(100), F(1900)), (F(1900), F(3700))]
    after_analysis = windows(F(0), [Change(F(500), HALF)], F(500) + HOUR / 2, [])
    assert [(w.start, w.end) for w in after_analysis] == [(F(500), F(2300))]


def test_without_an_analysis_no_window_begins() -> None:
    found = windows(
        F(0), [Change(F(0), HALF), Change(F(900), None), Change(F(3600), HALF)], F(5400), []
    )
    assert [(w.start, w.end) for w in found] == [(F(3600), F(5400))]
    assert windows(F(0), [], F(5400), [("a", F(1))]) == []


def test_a_window_that_ends_after_until_is_not_analysed() -> None:
    assert windows(F(0), [Change(F(0), HALF)], HOUR / 2 - 1, []) == []
    assert len(windows(F(0), [Change(F(0), HALF)], HOUR / 2, [])) == 1


def test_the_runs_of_a_window_in_order_of_time_then_identifier() -> None:
    runs = [("z", F(10)), ("b", F(5)), ("a", F(10)), ("edge", HOUR / 2), ("first", F(0))]
    found = windows(F(0), [Change(F(0), HALF)], HOUR, runs)
    assert [w.runs for w in found] == [("first", "b", "a", "z"), ("edge",)]


def test_changes_out_of_order_and_a_window_of_zero_are_refused() -> None:
    with pytest.raises(
        ValueError, match=r"^the changes of the analysis are not in the order of their times$"
    ):
        windows(F(0), [Change(F(10), HALF), Change(F(5), HALF)], HOUR, [])
    with pytest.raises(ValueError, match=r"^a canary analysis needs a window greater than zero$"):
        windows(F(0), [Change(F(0), Analysis(("live",), F(0), F(0)))], HOUR, [])


def test_changes_at_one_instant_and_windows_of_a_second_or_less() -> None:
    # The later of two changes at one instant is in force: the first has no window.
    found = windows(F(0), [Change(F(0), HALF), Change(F(0), ONE)], HOUR, [])
    assert [(w.start, w.end, w.analysis) for w in found] == [(F(0), HOUR, ONE)]
    second = Analysis(("live",), F(1), F(0))
    assert [(w.start, w.end) for w in windows(F(0), [Change(F(0), second)], F(2), [])] == [
        (F(0), F(1)),
        (F(1), F(2)),
    ]
    half = Analysis(("live",), F(1, 2), F(0))
    assert [w.end for w in windows(F(0), [Change(F(0), half)], F(1), [])] == [F(1, 2), F(1)]


def test_the_verdict_of_a_window() -> None:
    assert VERDICTS == (WAIT, PROMOTE, ABORT)
    assert verdict(ONE, 2, 0, [True]) == WAIT
    assert verdict(ONE, 0, 0, []) == WAIT
    assert verdict(ONE, 3, 0, [True]) == PROMOTE
    assert verdict(ONE, 4, 1, [True, True]) == PROMOTE
    assert verdict(ONE, 4, 2, [True]) == ABORT
    assert verdict(ONE, 3, 0, [True, False]) == ABORT
    assert verdict(ONE, 3, 0, []) == ABORT
    default = Analysis(("live",), HOUR, F(0))
    assert verdict(default, 1, 0, [True]) == PROMOTE
    assert verdict(default, 1, 1, [True]) == ABORT
