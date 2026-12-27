"""Drift: sampling buckets, windows, the verdicts of each source and the events they record."""

import time
from decimal import Decimal
from fractions import Fraction

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation.drift import (
    MEASURES,
    SOURCES,
    Breach,
    Distribution,
    DriftGate,
    LiveRun,
    Measure,
    MetricDrift,
    Reevaluation,
    breaches,
    bucket_of,
    distances,
    greatest_shift,
    is_sampled,
    sampling_bucket,
    tokens_change,
    total_variation,
)

F = Fraction
DAY = F(86_400)

# The sampling vectors of the chapter on drift: the run, its bucket, and whether it is sampled at
# 0.25, 0.5 and 1.
SAMPLING = [
    ("run-017712", 0, True, True, True),
    ("run-001403", 1, True, True, True),
    ("run-008692", 2499, True, True, True),
    ("run-000418", 2500, False, True, True),
    ("run-002217", 4999, False, True, True),
    ("run-000147", 5000, False, False, True),
    ("run-003706", 9999, False, False, True),
]

GATE = DriftGate({"accuracy": "mean"}, DAY, F(5, 100))
BASELINE = {"accuracy": F(9, 10)}


@pytest.mark.parametrize(("run", "bucket", "quarter", "half", "whole"), SAMPLING)
def test_the_sampling_vectors(
    run: str, bucket: int, quarter: bool, half: bool, whole: bool
) -> None:
    assert sampling_bucket(run) == bucket
    assert bucket_of(run, 8) == bucket
    assert [is_sampled(run, F(1, 4)), is_sampled(run, F(1, 2)), is_sampled(run, F(1))] == [
        quarter,
        half,
        whole,
    ]


def live(number: int, at: Fraction, score: Fraction | None = None) -> LiveRun:
    scores = None if score is None else {"accuracy": score}
    return LiveRun(f"run-{number:04}", at, scores=scores)


def test_sources_and_measures() -> None:
    assert SOURCES == ("evaluation", "sampling", "distribution")
    assert MEASURES == ("branches", "toolCalls", "tokens", "overrides")


def test_a_fall_beyond_max_drift_breaches_once_while_it_lasts() -> None:
    runs = [
        live(1, DAY / 2, F(9, 10)),
        live(2, DAY + 1, F(8, 10)),
        live(3, 2 * DAY + 1, F(8, 10)),
        live(4, 3 * DAY + 1, F(9, 10)),
        live(5, 4 * DAY + 1, F(8, 10)),
    ]
    found = breaches(GATE, F(0), 5 * DAY, runs, baseline=BASELINE)
    drifted = {"accuracy": MetricDrift(F(8, 10), F(9, 10), F(1, 10), breached=True)}
    assert found == [
        Breach("sampling", DAY, 2 * DAY, 1, drifted),
        Breach("sampling", 4 * DAY, 5 * DAY, 1, drifted),
    ]
    assert drifted["accuracy"].to_json() == {
        "score": "0.8",
        "baseline": "0.9",
        "drift": "0.1",
        "breached": True,
    }


def test_a_fall_of_exactly_max_drift_does_not_breach() -> None:
    assert breaches(GATE, F(0), DAY, [live(1, F(1), F(85, 100))], baseline=BASELINE) == []
    found = breaches(GATE, F(0), DAY, [live(1, F(1), F(85, 100) - F(1, 10**9))], baseline=BASELINE)
    assert len(found) == 1


def test_a_gap_neither_ends_nor_starts_a_breach() -> None:
    runs = [live(1, F(1), F(1, 2)), live(2, 2 * DAY + 1, F(1, 2))]
    found = breaches(GATE, F(0), 3 * DAY, runs, baseline=BASELINE)
    assert [breach.start for breach in found] == [F(0)]


def test_a_run_at_the_end_of_a_window_counts_in_the_next() -> None:
    runs = [live(1, DAY, F(1, 2))]
    found = breaches(GATE, F(0), 2 * DAY, runs, baseline=BASELINE)
    assert [(breach.start, breach.end) for breach in found] == [(DAY, 2 * DAY)]


def test_a_window_that_has_not_ended_is_not_analysed() -> None:
    runs = [live(1, DAY + 1, F(1, 2))]
    assert breaches(GATE, F(0), 2 * DAY - 1, runs, baseline=BASELINE) == []
    assert len(breaches(GATE, F(0), 2 * DAY, runs, baseline=BASELINE)) == 1


def test_too_few_runs_or_no_baseline_record_nothing() -> None:
    gate = DriftGate({"accuracy": "mean"}, DAY, F(5, 100), min_runs=2)
    assert breaches(gate, F(0), DAY, [live(1, F(1), F(0))], baseline=BASELINE) == []
    two = [live(1, F(1), F(0)), live(2, F(2), F(0))]
    assert len(breaches(gate, F(0), DAY, two, baseline=BASELINE)) == 1
    assert breaches(gate, F(0), DAY, two, baseline=None) == []


def test_only_sampled_runs_are_scored() -> None:
    gate = DriftGate({"accuracy": "mean"}, DAY, F(5, 100), sample=F(1, 4))
    runs = [
        LiveRun("run-017712", F(1), scores={"accuracy": F(9, 10)}),
        LiveRun("run-000147", F(2)),
    ]
    assert breaches(gate, F(0), DAY, runs, baseline=BASELINE) == []
    alone = [LiveRun("run-000147", F(2))]
    assert breaches(gate, F(0), DAY, alone, baseline=BASELINE) == []


def test_a_sampled_run_without_its_scores_is_refused() -> None:
    with pytest.raises(ValueError, match="has no score of accuracy"):
        breaches(GATE, F(0), DAY, [live(1, F(1))], baseline=BASELINE)
    with pytest.raises(ValueError, match="has no score or no baseline"):
        breaches(GATE, F(0), DAY, [live(1, F(1), F(1))], baseline={})


def test_each_metric_by_its_own_aggregate() -> None:
    gate = DriftGate({"first": "min", "second": "median"}, DAY, F(1, 10))
    runs = [
        LiveRun("run-0001", F(1), scores={"first": F(1), "second": F(1)}),
        LiveRun("run-0002", F(2), scores={"first": F(7, 10), "second": F(0)}),
        LiveRun("run-0003", F(3), scores={"first": F(1), "second": F(9, 10)}),
    ]
    found = breaches(gate, F(0), DAY, runs, baseline={"first": F(9, 10), "second": F(9, 10)})
    assert found[0].metrics == {
        "first": MetricDrift(F(7, 10), F(9, 10), F(2, 10), breached=True),
        "second": MetricDrift(F(9, 10), F(9, 10), F(0), breached=False),
    }


def test_the_scheduled_re_evaluation() -> None:
    gate = DriftGate({"accuracy": "mean"}, DAY, F(5, 100), reevaluate=True)
    found = breaches(
        gate,
        F(0),
        3 * DAY,
        [],
        baseline=BASELINE,
        reevaluations=[
            Reevaluation(4, {"accuracy": F(1, 2)}),
            Reevaluation(4, None),
            Reevaluation(4, {"accuracy": F(1, 2)}),
        ],
    )
    assert found == [
        Breach(
            "evaluation",
            F(0),
            DAY,
            4,
            {"accuracy": MetricDrift(F(1, 2), F(9, 10), F(2, 5), breached=True)},
        )
    ]
    held = breaches(
        gate,
        F(0),
        2 * DAY,
        [],
        baseline=None,
        reevaluations=[Reevaluation(4, {"accuracy": F(0)}), Reevaluation(4, {"accuracy": F(0)})],
    )
    assert held == []


def test_the_re_evaluations_match_the_windows() -> None:
    gate = DriftGate({"accuracy": "mean"}, DAY, F(5, 100), reevaluate=True)
    with pytest.raises(ValueError, match="1 re-evaluation"):
        breaches(gate, F(0), 2 * DAY, [], baseline=BASELINE, reevaluations=[Reevaluation(1, None)])
    with pytest.raises(ValueError, match="1 re-evaluation"):
        breaches(GATE, F(0), DAY, [], baseline=BASELINE, reevaluations=[Reevaluation(1, None)])


def test_a_watch_needs_a_window_and_an_end() -> None:
    whole = "^a watch needs a window greater than zero and an end after its start$"
    with pytest.raises(ValueError, match=whole):
        breaches(DriftGate({}, F(0), F(0)), F(0), DAY, [], baseline=None)
    with pytest.raises(ValueError, match="window greater than zero"):
        breaches(GATE, DAY, DAY, [], baseline=None)
    with pytest.raises(ValueError, match="while the version was watched"):
        breaches(GATE, DAY, 2 * DAY, [live(1, DAY - 1, F(1))], baseline=None)
    with pytest.raises(ValueError, match="while the version was watched"):
        breaches(GATE, DAY, 2 * DAY, [live(1, 2 * DAY, F(1))], baseline=None)


def observed(
    path: list[JsonValue] | None = None, skills: list[str] | None = None, tokens: int = 100
) -> JsonObject:
    calls: list[JsonValue] = [{"skill": skill} for skill in skills or []]
    return {
        "path": path or [],
        "toolCalls": calls,
        "tokens": {"input": tokens, "output": 0},
    }


def test_the_distribution_breaches_against_the_baseline_window() -> None:
    gate = DriftGate({}, DAY, F(0), min_runs=2, distribution=Distribution(overrides=F(1, 4)))
    runs = [
        LiveRun("run-0001", F(1), observation=observed()),
        LiveRun("run-0002", DAY + 1, observation=observed()),
        LiveRun("run-0003", DAY + 2, observation=observed()),
        LiveRun("run-0004", 2 * DAY + 1, observation=observed(), overridden=True),
        LiveRun("run-0005", 2 * DAY + 2, observation=observed(), overridden=True),
        LiveRun("run-0006", 3 * DAY + 1, observation=observed(), overridden=True),
        LiveRun("run-0007", 3 * DAY + 2, observation=observed()),
    ]
    # The first window has too few runs; the second is the baseline window and holds; the third
    # breaches; the fourth breaches as well, and records nothing while the breach lasts.
    assert breaches(gate, F(0), 4 * DAY, runs, baseline=None) == [
        Breach(
            "distribution",
            2 * DAY,
            3 * DAY,
            2,
            baseline=(DAY, 2 * DAY, 2),
            measures={"overrides": Measure(F(1), F(1, 4))},
        )
    ]


def test_a_measure_at_its_threshold_holds() -> None:
    measure = Measure(F(1, 5), F(1, 5))
    assert not measure.breached
    assert Measure(F(1, 5) + F(1, 10**9), F(1, 5)).breached
    assert measure.to_json() == {"distance": "0.2", "maxShift": "0.2", "breached": False}


def test_greatest_shift() -> None:
    assert greatest_shift([{"a"}, {"a"}], [{"a"}, set()]) == F(1, 2)
    assert greatest_shift([set()], [set()]) == 0
    assert greatest_shift([{"a", "b"}], [{"b"}, {"c"}]) == 1
    assert greatest_shift([{"a"}], [{"b"}, {"a"}, {"a"}, {"a"}]) == F(1, 4)


def test_tokens_change() -> None:
    def run(tokens: int) -> LiveRun:
        return LiveRun("r", F(0), observation=observed(tokens=tokens))

    assert tokens_change([run(332)] * 4, [run(332), run(332), run(498), run(498)]) == F(83, 415)
    assert tokens_change([run(0)], [run(0)]) == 0
    assert tokens_change([run(100)], [run(50)]) == F(1, 2)
    assert tokens_change([run(50)], [run(100)]) == F(1, 2)
    no_tokens = LiveRun("r", F(0), observation={"tokens": None})
    assert tokens_change([no_tokens], [run(10)]) == 1


def test_total_variation() -> None:
    assert total_variation(["a", "a"], ["a", "b"]) == F(1, 2)
    assert total_variation(["a"], ["b"]) == 1
    assert total_variation(["a", "b"], ["b", "a"]) == 0


def test_distances_of_every_named_measure() -> None:
    first = [
        LiveRun("1", F(0), {"unit": "pH"}, observed(["read", "done"], ["lookup"], 100)),
        LiveRun("2", F(0), {"unit": "pH"}, observed(["read", "done"], ["lookup"], 100)),
    ]
    second = [
        LiveRun("3", F(0), {"unit": "mV"}, observed(["read", "fail"], [], 100), overridden=True),
        LiveRun("4", F(0), {}, observed(["read", "done"], ["lookup"], 300)),
    ]
    distribution = Distribution(F(1), F(1), F(1), F(1), {"unit": F(1), "other": F(1)})
    measures, inputs = distances(distribution, first, second)
    assert measures == {
        "branches": Measure(F(1, 2), F(1)),
        "toolCalls": Measure(F(1, 2), F(1)),
        "tokens": Measure(F(1, 2), F(1)),
        "overrides": Measure(F(1, 2), F(1)),
    }
    assert inputs == {"unit": Measure(F(1), F(1)), "other": Measure(F(0), F(1))}
    assert distribution.named() == dict.fromkeys(MEASURES, F(1))
    assert distribution
    assert not Distribution()
    assert Distribution(inputs={"unit": F(0)})
    assert Distribution(tokens=F(0)).named() == {"tokens": F(0)}


def test_an_input_value_without_canonical_json_is_its_own_value() -> None:
    huge = Decimal("7.2500000000000000001")
    first = [LiveRun("1", F(0), {"x": huge})]
    same = [LiveRun("2", F(0), {"x": Decimal("7.25000000000000000010")})]
    other = [LiveRun("3", F(0), {"x": Decimal("7.25")})]
    distribution = Distribution(inputs={"x": F(0)})
    assert distances(distribution, first, same)[1] == {"x": Measure(F(0), F(0))}
    assert distances(distribution, first, other)[1] == {"x": Measure(F(1), F(0))}
    no_input = [LiveRun("4", F(0), None)]
    assert distances(distribution, no_input, no_input)[1] == {"x": Measure(F(0), F(0))}


def test_a_measure_needs_the_observation_of_a_run() -> None:
    gate = DriftGate({}, DAY, F(0), distribution=Distribution(branches=F(0)))
    with pytest.raises(ValueError, match="no observation"):
        breaches(gate, F(0), DAY, [LiveRun("run-0001", F(1))], baseline=None)


def test_malformed_observations_measure_as_empty() -> None:
    odd = LiveRun("1", F(0), observation={"path": "read", "toolCalls": "x"})
    calls = LiveRun("2", F(0), observation={"path": [], "toolCalls": ["lookup", {"skill": "a"}]})
    distribution = Distribution(F(1), F(1))
    measures, _ = distances(distribution, [odd], [calls])
    assert measures == {"branches": Measure(F(0), F(1)), "toolCalls": Measure(F(1), F(1))}


def test_the_watch_counts_its_windows_from_its_start() -> None:
    gate = DriftGate({"accuracy": "mean"}, DAY, F(5, 100), reevaluate=True)
    held = [Reevaluation(1, {"accuracy": F(1)})] * 2
    runs = [live(1, DAY + 1, F(1, 2)), live(2, 3 * DAY - 1, F(1))]
    found = breaches(gate, DAY, 3 * DAY, runs, baseline=BASELINE, reevaluations=held)
    metrics = {"accuracy": MetricDrift(F(1, 2), F(9, 10), F(2, 5), breached=True)}
    assert found == [Breach("sampling", DAY, 2 * DAY, 1, metrics)]
    # A window of one second, or of less, is a window.
    second = DriftGate({"accuracy": "mean"}, F(1), F(5, 100))
    found = breaches(second, F(0), F(1), [live(1, F(1, 2), F(1, 2))], baseline=BASELINE)
    assert [b.end for b in found] == [F(1)]
    half = DriftGate({"accuracy": "mean"}, F(1, 2), F(5, 100))
    found = breaches(half, F(0), F(1), [live(1, F(3, 4), F(1, 2))], baseline=BASELINE)
    assert [(b.start, b.end) for b in found] == [(F(1, 2), F(1))]


def overrides(gate: DriftGate, *windows: list[bool]) -> list[Breach]:
    """Return the breaches of runs, a window after another, that are overridden or not."""
    runs = [
        LiveRun(f"run-{w}{n}", w * DAY + n + 1, observation=observed(), overridden=over)
        for w, window in enumerate(windows)
        for n, over in enumerate(window)
    ]
    return breaches(gate, F(0), len(windows) * DAY, runs, baseline=None)


def test_a_window_with_too_few_runs_after_the_baseline_window_is_not_measured() -> None:
    gate = DriftGate({}, DAY, F(0), min_runs=2, distribution=Distribution(overrides=F(1, 4)))
    assert overrides(gate, [False, False], [True], [True, True]) == [
        Breach(
            "distribution",
            2 * DAY,
            3 * DAY,
            2,
            baseline=(F(0), DAY, 2),
            measures={"overrides": Measure(F(1), F(1, 4))},
        )
    ]


def test_a_window_that_holds_ends_a_distribution_breach() -> None:
    gate = DriftGate({}, DAY, F(0), distribution=Distribution(overrides=F(1, 4)))
    found = overrides(gate, [False], [True], [False], [True])
    assert [(b.start, b.measures) for b in found] == [
        (DAY, {"overrides": Measure(F(1), F(1, 4))}),
        (3 * DAY, {"overrides": Measure(F(1), F(1, 4))}),
    ]


def test_a_breach_of_an_input_gives_its_distance() -> None:
    gate = DriftGate({}, DAY, F(0), distribution=Distribution(inputs={"unit": F(1, 2)}))
    runs = [LiveRun("run-1", F(1), {"unit": "pH"}), LiveRun("run-2", DAY + 1, {"unit": "mV"})]
    (found,) = breaches(gate, F(0), 2 * DAY, runs, baseline=None)
    assert found.inputs == {"unit": Measure(F(1), F(1, 2))}
    assert found.measures == {}


def test_the_measures_read_skills_output_tokens_and_overrides_on_both_sides() -> None:
    def run(skills: list[str], tokens: JsonObject, *, overridden: bool = False) -> LiveRun:
        observation: JsonObject = {"toolCalls": [{"skill": s} for s in skills], "tokens": tokens}
        return LiveRun("r", F(0), observation=observation, overridden=overridden)

    distribution = Distribution(tool_calls=F(1), tokens=F(1), overrides=F(1))
    measures, _ = distances(
        distribution,
        [run(["a"], {"input": 0, "output": 10}, overridden=True)] * 2,
        [run(["b"], {"input": 0, "output": 30}, overridden=True)],
    )
    assert measures == {
        "toolCalls": Measure(F(1), F(1)),
        "tokens": Measure(F(2, 3), F(1)),
        "overrides": Measure(F(0), F(1)),
    }


YEAR = 365 * DAY
SECOND_GATE = DriftGate(
    {"accuracy": "mean"}, F(1), F(5, 100), distribution=Distribution(overrides=F(1, 4))
)


def test_a_sparse_timeline_skips_its_empty_windows() -> None:
    runs = [
        LiveRun("run-0001", F(10), observation=observed(), scores={"accuracy": F(1, 2)}),
        LiveRun(
            "run-0002",
            YEAR - F(1, 2),
            observation=observed(),
            overridden=True,
            scores={"accuracy": F(1, 2)},
        ),
    ]
    began = time.perf_counter()
    found = breaches(SECOND_GATE, F(0), YEAR, runs, baseline=BASELINE)
    # A year of one-second windows is 31 536 000 windows: one at a time would take minutes.
    assert time.perf_counter() - began < 5
    drifted = {"accuracy": MetricDrift(F(1, 2), F(9, 10), F(2, 5), breached=True)}
    # The breach of sampling lasts across the empty windows; the overridden run breaches against
    # the baseline window, the first with a run.
    assert found == [
        Breach("sampling", F(10), F(11), 1, drifted),
        Breach(
            "distribution",
            YEAR - 1,
            YEAR,
            1,
            baseline=(F(10), F(11), 1),
            measures={"overrides": Measure(F(1), F(1, 4))},
        ),
    ]


def dense(gate: DriftGate, until: Fraction, runs: list[LiveRun]) -> list[Breach]:
    """Return the breaches with every window analysed: re-evaluations without scores add none."""
    every = DriftGate(
        gate.metrics,
        gate.window,
        gate.max_drift,
        gate.min_runs,
        gate.sample,
        reevaluate=True,
        distribution=gate.distribution,
    )
    windows = int(until // gate.window)
    again = [Reevaluation(1, None)] * windows
    return breaches(every, F(0), until, runs, baseline=BASELINE, reevaluations=again)


@pytest.mark.parametrize("min_runs", [1, 2])
@pytest.mark.parametrize("until", [F(600), F(600) + F(1, 2)])
def test_a_sparse_timeline_records_what_every_window_analysed_records(
    min_runs: int, until: Fraction
) -> None:
    gate = DriftGate(
        {"accuracy": "min"},
        F(1),
        F(5, 100),
        min_runs=min_runs,
        distribution=Distribution(overrides=F(1, 4)),
    )
    # Breaches with gaps between them, runs in windows of their own and together, and a run in
    # the last window, which has not ended when the watch is read unless it is whole.
    at = [F(3), F(3, 1) + F(1, 2), F(40), F(41), F(41, 1) + F(1, 3), F(200), F(200, 1) + F(1, 2)]
    at += [F(201), F(450), F(450) + F(1, 4), F(599) + F(1, 4), F(599) + F(3, 4)]
    if until > F(600):
        at.append(F(600) + F(1, 4))
    runs = [
        LiveRun(
            f"run-{n:04}",
            moment,
            observation=observed(),
            overridden=n % 3 == 0,
            scores={"accuracy": F(1) if n % 4 < 2 else F(1, 2)},
        )
        for n, moment in enumerate(at)
    ]
    sparse = breaches(gate, F(0), until, runs, baseline=BASELINE)
    assert sparse == dense(gate, until, runs)
    assert len({b.source for b in sparse}) == 2
    assert len(sparse) >= 3


def test_a_drift_gate_needs_at_least_one_run_in_a_window() -> None:
    gate = DriftGate({"accuracy": "mean"}, DAY, F(5, 100), min_runs=0)
    with pytest.raises(ValueError, match=r"^a drift gate needs at least one run in a window$"):
        breaches(gate, F(0), DAY, [], baseline=BASELINE)
    assert (
        breaches(DriftGate({"accuracy": "mean"}, DAY, F(5, 100)), F(0), DAY, [], baseline=BASELINE)
        == []
    )


def test_a_run_of_the_window_that_has_not_ended_is_not_analysed() -> None:
    # The only runs are in the last window, which ends after the watch is read.
    runs = [live(1, F(5, 2), F(0)), live(2, F(11, 4), F(0))]
    assert breaches(SECOND_GATE, F(0), F(3) - F(1, 10), runs, baseline=BASELINE) == []
    found = breaches(SECOND_GATE, F(0), F(3), runs, baseline=BASELINE)
    assert [(b.source, b.start) for b in found] == [("sampling", F(2))]
