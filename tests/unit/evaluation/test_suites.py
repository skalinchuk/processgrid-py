"""One run of a suite: its score record, its verdict, and the runs that fail it."""

from fractions import Fraction

import pytest

from processgrid.core.evaluation.answers import OUTPUT_INVALID, Answered, CaseScore, MetricFailed
from processgrid.core.evaluation.budgets import Latencies, Money
from processgrid.core.evaluation.suites import (
    Baseline,
    Failed,
    Metric,
    MetricResult,
    Run,
    ScoreRecord,
    Suite,
    reevaluation_scores,
    run_suite,
)

F = Fraction
EUR = "EUR"
ACCURACY = Suite((Metric("accuracy", F(1, 2)),))


def run(latency: int = 1000, amount: int = 1, *, failed: bool = False) -> Run:
    return Run(failed, latency, Money(amount, EUR))


def answered(score: Fraction) -> Answered:
    return Answered(score, {"score": 1})


def scored(metric: str, **scores: CaseScore) -> dict[tuple[str, str], CaseScore]:
    return {(metric, record): found for record, found in scores.items()}


def record_of(found: ScoreRecord | Failed) -> ScoreRecord:
    assert isinstance(found, ScoreRecord), found
    return found


def test_a_suite_whose_metric_reaches_its_threshold_exactly_passes() -> None:
    found = record_of(
        run_suite(
            ACCURACY,
            ["a", "b"],
            {"a": run(100), "b": run(300, 2)},
            scored("accuracy", a=answered(F(1)), b=MetricFailed({"type": "unavailable"})),
        )
    )
    assert found.passed
    assert found.metrics == {"accuracy": MetricResult(F(1, 2), passed=True)}
    assert found.latency == Latencies(100, 300, 300, 300)
    assert found.runs == 2
    assert found.failed_runs == 0
    assert found.budgets == {}
    assert found.costs == (Money(3, EUR),)
    assert found.scores() == {"accuracy": F(1, 2)}
    assert found.to_json() == {
        "cases": [
            {
                "id": "a",
                "outcome": "completed",
                "latency": 100,
                "cost": {"amount": 1, "currency": EUR},
                "scores": {
                    "accuracy": {"outcome": "answered", "score": "1", "output": {"score": 1}}
                },
            },
            {
                "id": "b",
                "outcome": "completed",
                "latency": 300,
                "cost": {"amount": 2, "currency": EUR},
                "scores": {
                    "accuracy": {
                        "outcome": "failed",
                        "score": "0",
                        "error": {"type": "unavailable"},
                    }
                },
            },
        ],
        "metrics": {"accuracy": {"score": "0.5", "passed": True}},
        "latency": {"p50": "100ms", "p90": "300ms", "p95": "300ms", "p99": "300ms"},
        "costs": [{"amount": 3, "currency": EUR}],
        "runs": 2,
        "failedRuns": 0,
        "budgets": {},
        "passed": True,
    }


def test_a_metric_below_its_threshold_fails_the_suite() -> None:
    found = record_of(
        run_suite(ACCURACY, ["a"], {"a": run()}, scored("accuracy", a=answered(F(499, 1000))))
    )
    assert not found.passed
    assert found.metrics["accuracy"].to_json() == {"score": "0.499", "passed": False}


def test_a_failed_run_is_scored_and_counted() -> None:
    found = record_of(
        run_suite(
            ACCURACY,
            ["a", "b"],
            {"a": run(failed=True), "b": run()},
            scored("accuracy", a=answered(F(1)), b=answered(F(1))),
        )
    )
    assert found.failed_runs == 1
    assert found.passed
    assert found.cases[0].to_json()["outcome"] == "failed"
    assert found.cases[1].to_json()["outcome"] == "completed"


def test_budgets_hold_at_their_limits_and_one_breaks_the_verdict() -> None:
    suite = Suite(ACCURACY.metrics, {"p95": 300}, Money(2, EUR))
    held = record_of(
        run_suite(
            suite,
            ["a", "b"],
            {"a": run(100, 1), "b": run(300, 3)},
            scored("accuracy", a=answered(F(1)), b=answered(F(1))),
        )
    )
    assert held.budgets == {"latency": True, "costPerCase": True}
    assert held.passed
    slow = record_of(
        run_suite(
            suite,
            ["a", "b"],
            {"a": run(100, 1), "b": run(301, 3)},
            scored("accuracy", a=answered(F(1)), b=answered(F(1))),
        )
    )
    assert slow.budgets == {"latency": False, "costPerCase": True}
    assert not slow.passed
    dear = record_of(
        run_suite(
            suite,
            ["a", "b"],
            {"a": run(100, 2), "b": run(300, 3)},
            scored("accuracy", a=answered(F(1)), b=answered(F(1))),
        )
    )
    assert dear.budgets == {"latency": True, "costPerCase": False}
    assert not dear.passed


def test_only_the_given_budgets_are_in_the_record() -> None:
    suite = Suite(ACCURACY.metrics, None, Money(0, EUR))
    found = record_of(
        run_suite(suite, ["a"], {"a": run(amount=1)}, scored("accuracy", a=answered(F(1))))
    )
    assert found.budgets == {"costPerCase": False}


def test_a_baseline_marks_a_fall_beyond_max_regression() -> None:
    suite = Suite(ACCURACY.metrics, max_regression=F(5, 100))
    baseline = Baseline({"accuracy": F(9, 10)})
    at_limit = record_of(
        run_suite(
            suite,
            ["a"],
            {"a": run()},
            scored("accuracy", a=answered(F(85, 100))),
            baseline=baseline,
        )
    )
    assert at_limit.metrics["accuracy"] == MetricResult(F(85, 100), True, F(9, 10), regressed=False)
    assert at_limit.passed
    assert at_limit.metrics_json() == {
        "accuracy": {"score": "0.85", "passed": True, "baseline": "0.9", "regressed": False}
    }
    beyond = record_of(
        run_suite(
            suite,
            ["a"],
            {"a": run()},
            scored("accuracy", a=answered(F(84, 100))),
            baseline=baseline,
        )
    )
    assert beyond.metrics["accuracy"].regressed
    assert not beyond.passed


def test_without_max_regression_no_fall_is_allowed() -> None:
    found = record_of(
        run_suite(
            ACCURACY,
            ["a"],
            {"a": run()},
            scored("accuracy", a=answered(F(899, 1000))),
            baseline=Baseline({"accuracy": F(9, 10)}),
        )
    )
    assert found.metrics["accuracy"].regressed
    assert not found.passed


def test_an_interrupted_record_fails_the_run() -> None:
    found = run_suite(
        ACCURACY,
        ["a", "b"],
        {"a": run()},
        scored("accuracy", a=answered(F(1))),
        interrupted={"b": "cancelled", "c": "not-started"},
    )
    assert found == Failed("the run of a record did not end: b (cancelled), c (not-started)")


def test_a_baseline_that_cannot_be_obtained_fails_the_run() -> None:
    failed = Failed("no baseline")
    assert run_suite(ACCURACY, ["a"], {"a": run()}, {}, baseline=failed) is failed


def test_data_that_does_not_hold_together_is_refused() -> None:
    with pytest.raises(ValueError, match=r"^the dataset has no record$"):
        run_suite(ACCURACY, [], {}, {})
    with pytest.raises(ValueError, match=r"^no run of the records b, c$"):
        run_suite(ACCURACY, ["a", "b", "c"], {"a": run()}, scored("accuracy", a=answered(F(1))))
    with pytest.raises(ValueError, match="no answer of the metric accuracy for the record a"):
        run_suite(ACCURACY, ["a"], {"a": run()}, {})
    with pytest.raises(ValueError, match="baseline gives no score of the metric accuracy"):
        run_suite(
            ACCURACY,
            ["a"],
            {"a": run()},
            scored("accuracy", a=answered(F(1))),
            baseline=Baseline({}),
        )


def test_every_metric_with_its_aggregate() -> None:
    suite = Suite((Metric("first", F(1, 2), "min"), Metric("second", F(1, 2), "median")))
    found = record_of(
        run_suite(
            suite,
            ["a", "b"],
            {"a": run(), "b": run()},
            {
                ("first", "a"): answered(F(1)),
                ("first", "b"): MetricFailed({"type": OUTPUT_INVALID}),
                ("second", "a"): answered(F(1)),
                ("second", "b"): answered(F(0)),
            },
        )
    )
    assert found.scores() == {"first": F(0), "second": F(1, 2)}
    assert not found.passed


TWO = Suite((Metric("accuracy", F(1)), Metric("tone", F(1), "min")))


def test_a_re_evaluation_asks_only_the_selected_metrics() -> None:
    runs = {"a": run(), "b": run(failed=True)}
    scores = scored("accuracy", a=answered(F(1)), b=answered(F(0)))
    # No answer of tone: it is not selected, and its threshold of 1 takes no part.
    assert reevaluation_scores(TWO, ["accuracy"], ["a", "b"], runs, scores) == {"accuracy": F(1, 2)}
    both = {**scores, **scored("tone", a=answered(F(1, 4)), b=answered(F(3, 4)))}
    assert reevaluation_scores(TWO, ["tone", "accuracy"], ["a", "b"], runs, both) == {
        "accuracy": F(1, 2),
        "tone": F(1, 4),
    }
    assert reevaluation_scores(TWO, [], ["a"], runs, {}) == {}


def test_a_re_evaluation_whose_run_did_not_end_has_no_scores() -> None:
    assert (
        reevaluation_scores(TWO, ["accuracy"], ["a", "b"], {"a": run()}, {}, interrupted={"b": "x"})
        is None
    )
    assert reevaluation_scores(
        TWO, ["accuracy"], ["a"], {"a": run()}, scored("accuracy", a=answered(F(1))), interrupted={}
    ) == {"accuracy": F(1)}


@pytest.mark.parametrize(
    ("selected", "records", "runs", "scores", "message"),
    [
        (
            ["accuracy", "speed", "size"],
            ["a"],
            {"a": run()},
            {},
            "the suite has no metric speed, size",
        ),
        (["accuracy"], [], {}, {}, "the dataset has no record"),
        (["accuracy"], ["a", "b", "c"], {"a": run()}, {}, "no run of the records b, c"),
        (
            ["accuracy"],
            ["a"],
            {"a": run()},
            scored("tone", a=answered(F(1))),
            "no answer of the metric accuracy for the record a",
        ),
    ],
)
def test_a_re_evaluation_of_data_that_does_not_hold_together(
    selected: list[str],
    records: list[str],
    runs: dict[str, Run],
    scores: dict[tuple[str, str], CaseScore],
    message: str,
) -> None:
    with pytest.raises(ValueError, match=f"^{message}$"):
        reevaluation_scores(TWO, selected, records, runs, scores)
