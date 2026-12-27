"""The results of the evaluation and the performance gates, and whether a policy passes them.

The rule is ``H-EVAL-15``. A gate runs every suite it lists that targets the version, and stores
what it measured, not whether it passed: the result of the evaluation gate holds whether each run of
a suite passed, ``false`` for one that failed; the result of the performance gate holds the names of
the suites and, when it ran at least one and every run completed, the latencies of all their records
together and the numbers of those records and of the failed ones. A policy decides at its own
thresholds whether a result passes.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from fractions import Fraction

from processgrid.core._json import JsonObject
from processgrid.core.evaluation.budgets import Latencies, latencies, within
from processgrid.core.evaluation.suites import Failed, ScoreRecord

type SuiteRun = ScoreRecord | Failed
"""The run of a suite: its score record, or ``Failed``."""


@dataclass(frozen=True, slots=True)
class EvaluationResult:
    """The result of the evaluation gate: whether the run of each suite passed."""

    suites: Mapping[str, bool]

    def passes(self) -> bool:
        """Whether the result passes a policy: it ran a suite, and every suite it ran passed."""
        return bool(self.suites) and all(self.suites.values())

    def to_json(self) -> JsonObject:
        """Return the result by the members that depend neither on digests nor on the time."""
        suites: JsonObject = dict(self.suites)
        return {"gate": "evaluation", "suites": suites}


@dataclass(frozen=True, slots=True)
class PerformanceResult:
    """The result of the performance gate; without measures when a run failed or none ran."""

    suites: tuple[str, ...]
    latency: Latencies | None = None
    runs: int = 0
    failed_runs: int = 0

    def passes(self, limits: Mapping[str, int], max_error_rate: Fraction | None) -> bool:
        """Whether the result passes a gate with the latency ``limits`` and ``max_error_rate``.

        It passes exactly when it holds latencies, every percentile ``limits`` gives holds, a
        latency at its limit holding, and, with ``max_error_rate``, the failed runs are at most that
        rate times the runs. A threshold the gate does not give limits nothing.
        """
        if self.latency is None or not within(self.latency, limits):
            return False
        return max_error_rate is None or self.failed_runs <= max_error_rate * self.runs

    def to_json(self) -> JsonObject:
        """Return the result by the members that depend neither on digests nor on the time."""
        written: JsonObject = {"gate": "performance", "suites": list(self.suites)}
        if self.latency is not None:
            written["latency"] = dict(self.latency.to_json())
            written["runs"] = self.runs
            written["failedRuns"] = self.failed_runs
        return written


def evaluation_gate(runs: Mapping[str, SuiteRun]) -> EvaluationResult:
    """Return the result of the evaluation gate from the run of each suite, by its name."""
    return EvaluationResult(
        {name: isinstance(run, ScoreRecord) and run.passed for name, run in sorted(runs.items())}
    )


def performance_gate(runs: Mapping[str, SuiteRun]) -> PerformanceResult:
    """Return the result of the performance gate from the run of each suite, by its name."""
    names = tuple(sorted(runs))
    records = [run for run in runs.values() if isinstance(run, ScoreRecord)]
    if not records or len(records) != len(runs):
        return PerformanceResult(names)
    cases = [case for record in records for case in record.cases]
    return PerformanceResult(
        names,
        latencies([case.run.latency for case in cases]),
        len(cases),
        sum(1 for case in cases if case.run.failed),
    )
