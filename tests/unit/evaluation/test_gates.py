"""The results of the evaluation and performance gates, and the policy's verdict on them."""

from fractions import Fraction

from processgrid.core.evaluation.answers import Answered
from processgrid.core.evaluation.budgets import Latencies, Money
from processgrid.core.evaluation.gates import (
    EvaluationResult,
    PerformanceResult,
    evaluation_gate,
    performance_gate,
)
from processgrid.core.evaluation.suites import Failed, Metric, Run, ScoreRecord, Suite, run_suite

F = Fraction
SUITE = Suite((Metric("accuracy", F(1, 2)),))


def record(*latencies: int, failed: int = 0, score: Fraction = Fraction(1)) -> ScoreRecord:
    ids = [f"r{index}" for index in range(len(latencies))]
    runs = {
        record_id: Run(index < failed, latency, Money(1, "EUR"))
        for index, (record_id, latency) in enumerate(zip(ids, latencies, strict=True))
    }
    found = run_suite(
        SUITE, ids, runs, {("accuracy", record_id): Answered(score, {}) for record_id in ids}
    )
    assert isinstance(found, ScoreRecord)
    return found


def test_the_evaluation_gate_holds_the_verdict_of_each_suite() -> None:
    result = evaluation_gate(
        {"speed": record(1, score=F(0)), "accuracy": record(1), "broken": Failed("cancelled")}
    )
    assert result == EvaluationResult({"accuracy": True, "broken": False, "speed": False})
    assert list(result.suites) == ["accuracy", "broken", "speed"]
    assert not result.passes()
    assert result.to_json() == {
        "gate": "evaluation",
        "suites": {"accuracy": True, "broken": False, "speed": False},
    }


def test_the_evaluation_gate_passes_when_every_suite_passed() -> None:
    assert evaluation_gate({"accuracy": record(1), "speed": record(2)}).passes()
    assert not evaluation_gate({}).passes()


def test_the_performance_gate_measures_every_record_of_every_suite() -> None:
    result = performance_gate({"b": record(300, 900, failed=1), "a": record(1200, 1500, 9000)})
    assert result == PerformanceResult(("a", "b"), Latencies(1200, 9000, 9000, 9000), 5, 1)
    assert result.to_json() == {
        "gate": "performance",
        "suites": ["a", "b"],
        "latency": {"p50": "1200ms", "p90": "9000ms", "p95": "9000ms", "p99": "9000ms"},
        "runs": 5,
        "failedRuns": 1,
    }


def test_the_error_rate_and_the_latencies_at_their_limits_pass() -> None:
    result = performance_gate({"a": record(100, 200, 300, 400, 500, failed=1)})
    assert result.passes({"p95": 500, "p50": 300}, F(1, 5))
    assert not result.passes({"p95": 499}, F(1, 5))
    assert not result.passes({}, F(19, 100))
    assert result.passes({}, None)
    assert result.passes({"p99": 500}, None)


def test_a_failed_run_of_a_suite_leaves_the_performance_gate_without_measures() -> None:
    result = performance_gate({"a": record(100), "b": Failed("unfinished")})
    assert result == PerformanceResult(("a", "b"))
    assert result.to_json() == {"gate": "performance", "suites": ["a", "b"]}
    assert not result.passes({}, None)
    assert not result.passes({}, F(1))


def test_a_performance_gate_that_ran_no_suite_passes_nothing() -> None:
    result = performance_gate({})
    assert result == PerformanceResult(())
    assert not result.passes({}, None)
