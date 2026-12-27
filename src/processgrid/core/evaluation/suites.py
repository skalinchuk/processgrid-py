"""One run of an evaluation suite and its score record (``H-EVAL-1``, ``H-EVAL-6`` to ``-14``).

The run of a suite is handed what the host observed and what the metrics answered: for each record
of the dataset whose run completed or failed, its outcome, latency and cost, and the score of every
metric for it; the records whose run did not end; and the baseline. It **fails**, without a score
record, when the run of a record did not end or the baseline could not be obtained; otherwise it
**completes** with a score record that holds the score of each metric, whether it passed and, with
a baseline, whether it regressed, the latencies and costs, whether each budget held, and the
verdict: every metric passes, every budget the suite gives holds and no metric regresses.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation.aggregates import aggregate, passes, regresses
from processgrid.core.evaluation.answers import CaseScore, case_score_json
from processgrid.core.evaluation.budgets import (
    Latencies,
    Money,
    cost_holds,
    latencies,
    sums,
    within,
)
from processgrid.core.evaluation.exact import score_text


@dataclass(frozen=True, slots=True)
class Metric:
    """A metric of a suite: its name, its threshold and its aggregate."""

    name: str
    threshold: Fraction
    aggregate: str = "mean"


@dataclass(frozen=True, slots=True)
class Suite:
    """What of a suite judges a run: its metrics, budgets and ``maxRegression``.

    ``latency`` gives the limit in milliseconds of each percentile the latency budget names;
    ``None`` without a latency budget, as ``cost`` without a cost budget.
    """

    metrics: tuple[Metric, ...]
    latency: Mapping[str, int] | None = None
    cost: Money | None = None
    max_regression: Fraction = Fraction(0)


@dataclass(frozen=True, slots=True)
class Run:
    """The run of a record that completed or, when ``failed``, failed: its latency and cost."""

    failed: bool
    latency: int
    cost: Money


@dataclass(frozen=True, slots=True)
class Baseline:
    """The score of every metric in the score record of the baseline version."""

    scores: Mapping[str, Fraction]


@dataclass(frozen=True, slots=True)
class Failed:
    """The run of the suite failed and has no score record; ``reason`` says why."""

    reason: str


@dataclass(frozen=True, slots=True)
class CaseResult:
    """A record in the score record: its run, and the score of every metric for it."""

    id: str
    run: Run
    scores: Mapping[str, CaseScore]

    def to_json(self) -> JsonObject:
        """Return the record as a score record writes it."""
        scores: JsonObject = {name: case_score_json(found) for name, found in self.scores.items()}
        return {
            "id": self.id,
            "outcome": "failed" if self.run.failed else "completed",
            "latency": self.run.latency,
            "cost": dict(self.run.cost.to_json()),
            "scores": scores,
        }


@dataclass(frozen=True, slots=True)
class MetricResult:
    """The score of a metric, whether it passed and, with a baseline, the baseline score."""

    score: Fraction
    passed: bool
    baseline: Fraction | None = None
    regressed: bool = False

    def to_json(self) -> JsonObject:
        """Return the metric as a score record writes it."""
        written: JsonObject = {"score": score_text(self.score), "passed": self.passed}
        if self.baseline is not None:
            written["baseline"] = score_text(self.baseline)
            written["regressed"] = self.regressed
        return written


@dataclass(frozen=True, slots=True)
class ScoreRecord:
    """The score record of a run of a suite that completed, without its digests and its time."""

    cases: tuple[CaseResult, ...]
    metrics: Mapping[str, MetricResult]
    latency: Latencies
    costs: tuple[Money, ...]
    failed_runs: int
    budgets: Mapping[str, bool] = field(default_factory=dict[str, bool])
    passed: bool = False

    @property
    def runs(self) -> int:
        """The number of records."""
        return len(self.cases)

    def scores(self) -> dict[str, Fraction]:
        """Return the score of every metric."""
        return {name: result.score for name, result in self.metrics.items()}

    def metrics_json(self) -> JsonObject:
        """Return the ``metrics`` of the score record."""
        return {name: result.to_json() for name, result in self.metrics.items()}

    def to_json(self) -> JsonObject:
        """Return the members of the score record that hold neither a digest nor the time."""
        budgets: JsonObject = dict(self.budgets)
        costs: list[JsonValue] = [dict(cost.to_json()) for cost in self.costs]
        latency: JsonObject = dict(self.latency.to_json())
        return {
            "cases": [case.to_json() for case in self.cases],
            "metrics": self.metrics_json(),
            "latency": latency,
            "costs": costs,
            "runs": self.runs,
            "failedRuns": self.failed_runs,
            "budgets": budgets,
            "passed": self.passed,
        }


def run_suite(  # noqa: PLR0913 - what a run of a suite is handed, each apart
    suite: Suite,
    records: Sequence[str],
    runs: Mapping[str, Run],
    scores: Mapping[tuple[str, str], CaseScore],
    *,
    interrupted: Mapping[str, str] | None = None,
    baseline: Baseline | Failed | None = None,
) -> ScoreRecord | Failed:
    """Return the score record of a run of ``suite``, or ``Failed`` when the run fails.

    ``records`` are the identifiers of the records of the dataset, in order, at least one;
    ``runs`` the run of each record that completed or failed; ``scores`` the score of each metric
    for each such record, by ``(metric, record)``; ``interrupted`` how the run of each other record
    did not end; ``baseline`` the scores of the baseline version, ``Failed`` when they cannot be
    obtained, ``None`` when the run has no baseline. ``ValueError`` when the data does not hold
    together.
    """
    if not records:
        raise ValueError("the dataset has no record")
    if interrupted:
        named = ", ".join(f"{record} ({how})" for record, how in sorted(interrupted.items()))
        return Failed(f"the run of a record did not end: {named}")
    if isinstance(baseline, Failed):
        return baseline
    missing = [record for record in records if record not in runs]
    if missing:
        raise ValueError(f"no run of the records {', '.join(missing)}")
    cases = tuple(
        CaseResult(record, runs[record], {m.name: _score(scores, m, record) for m in suite.metrics})
        for record in records
    )
    metrics = {
        metric.name: _metric(
            suite, metric, [case.scores[metric.name].score for case in cases], baseline
        )
        for metric in suite.metrics
    }
    measured = latencies([case.run.latency for case in cases])
    costs = [case.run.cost for case in cases]
    budgets: dict[str, bool] = {}
    if suite.latency is not None:
        budgets["latency"] = within(measured, suite.latency)
    if suite.cost is not None:
        budgets["costPerCase"] = cost_holds(costs, suite.cost)
    passed = all(m.passed and not m.regressed for m in metrics.values()) and all(budgets.values())
    return ScoreRecord(
        cases,
        metrics,
        measured,
        tuple(sums(costs)),
        sum(1 for case in cases if case.run.failed),
        budgets,
        passed,
    )


def reevaluation_scores(  # noqa: PLR0913 - what a re-evaluation is handed, each apart
    suite: Suite,
    selected: Sequence[str],
    records: Sequence[str],
    runs: Mapping[str, Run],
    scores: Mapping[tuple[str, str], CaseScore],
    *,
    interrupted: Mapping[str, str] | None = None,
) -> dict[str, Fraction] | None:
    """Return the score of each metric ``selected`` in a scheduled re-evaluation (``H-DRIFT-13``).

    Only the metrics of ``suite`` named in ``selected``, the drift metrics, are asked for: the
    score of each is the aggregate of its scores over ``records``, and the other metrics of the
    suite, its thresholds, budgets and baseline take no part. ``None``, the re-evaluation without
    scores, when the run of a record did not end. ``ValueError`` when ``selected`` names no metric
    of the suite or the data does not hold together.
    """
    names = {metric.name for metric in suite.metrics}
    unknown = [name for name in selected if name not in names]
    if unknown:
        raise ValueError(f"the suite has no metric {', '.join(unknown)}")
    if not records:
        raise ValueError("the dataset has no record")
    if interrupted:
        return None
    missing = [record for record in records if record not in runs]
    if missing:
        raise ValueError(f"no run of the records {', '.join(missing)}")
    return {
        metric.name: aggregate(
            metric.aggregate, [_score(scores, metric, record).score for record in records]
        )
        for metric in suite.metrics
        if metric.name in selected
    }


def _score(scores: Mapping[tuple[str, str], CaseScore], metric: Metric, record: str) -> CaseScore:
    found = scores.get((metric.name, record))
    if found is None:
        raise ValueError(f"no answer of the metric {metric.name} for the record {record}")
    return found


def _metric(
    suite: Suite, metric: Metric, scores: list[Fraction], baseline: Baseline | None
) -> MetricResult:
    score = aggregate(metric.aggregate, scores)
    passed = passes(score, metric.threshold)
    if baseline is None:
        return MetricResult(score, passed)
    if metric.name not in baseline.scores:
        raise ValueError(f"the baseline gives no score of the metric {metric.name}")
    before = baseline.scores[metric.name]
    return MetricResult(score, passed, before, regresses(score, before, suite.max_regression))
