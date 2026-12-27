"""The host side of an eval case: suites, baselines, gates and timelines from the case's data."""

import copy
from decimal import Decimal
from fractions import Fraction

import pytest

from conformance_compare import compare_eval
from conformance_eval import EvalError, breach_json, run_case, written_instant
from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation.drift import Breach, Measure

SCORE_TYPE: JsonObject = {
    "type": "object",
    "properties": {"score": {"type": "number"}, "explanation": {"type": "string"}},
    "required": ["score"],
}
STD_EXACT: JsonObject = {
    "apiVersion": "processgrid/v1alpha1",
    "kind": "Skill",
    "metadata": {"name": "exact-match", "version": "0.1.0"},
    "spec": {
        "input": {},
        "output": SCORE_TYPE,
        "implementation": {
            "kind": "remote",
            "adapter": "std/metric",
            "configuration": {"metric": "exact-match"},
        },
    },
}


def agent(version: str) -> JsonObject:
    return {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Agent",
        "metadata": {"name": "reader", "version": version},
        "spec": {"output": {"type": "object"}},
    }


def case(**changes: JsonValue) -> JsonObject:
    """Return a case of two records whose judge answers 1 and fails, with ``changes``."""
    given: JsonObject = {
        "manifests": {
            "evals/accuracy.yaml": {
                "kind": "EvalSuite",
                "metadata": {"name": "accuracy"},
                "spec": {
                    "target": {"kind": "agent", "uses": "reader@^1"},
                    "dataset": {"file": "evals/records.jsonl"},
                    "judge": {"connection": "judge"},
                    "metrics": {
                        "plausible": {
                            "class": "model-judged",
                            "uses": "judge@^1",
                            "threshold": Decimal("0.5"),
                        },
                        "matches": {
                            "class": "deterministic",
                            "uses": "exact-match@^0.1",
                            "threshold": 0,
                        },
                    },
                },
            },
            "agents/reader-1.0.0.yaml": agent("1.0.0"),
            "agents/reader-1.1.0.yaml": agent("1.1.0"),
            "skills/judge.yaml": {
                "kind": "Skill",
                "metadata": {"name": "judge", "version": "1.0.0"},
                "spec": {"output": {"$ref": "../types/verdict.schema.json"}},
            },
            "skills/exact-match.yaml": STD_EXACT,
            "environments/bench.yaml": {
                "kind": "Environment",
                "metadata": {"name": "bench"},
                "spec": {
                    "connections": {"judge": {"connection": "judge-model"}},
                    "channels": {"agents": {"reader": {"stable": "1.0.0"}}},
                },
            },
            "policies/gates.yaml": {
                "kind": "Policy",
                "metadata": {"name": "gates"},
                "spec": {
                    "environments": ["bench"],
                    "gates": {
                        "static": {},
                        "evaluation": {"suites": ["accuracy"]},
                        "performance": {"suites": ["accuracy"], "latency": {"p95": "300ms"}},
                    },
                },
            },
        },
        "files": {
            "types/verdict.schema.json": '{"type": "object", "required": ["score", "explanation"]}',
            "types/broken.json": "{",
        },
        "environment": "bench",
        "suite": "accuracy",
        "target": "1.1.0",
        "dataset": [
            {"id": "a", "input": {}, "expected": {"ph": 7}},
            {"id": "b", "input": {}, "expected": {"ph": 7}},
        ],
        "observations": {
            "a": observation(100),
            "b": observation(300),
        },
        "answers": [
            {"metric": "plausible", "record": "a", "output": {"score": 1, "explanation": "yes"}},
            {"metric": "plausible", "record": "b", "output": {"score": 1}},
            {"metric": "matches", "record": "a", "output": {"score": 1}},
            {"metric": "matches", "record": "b", "error": {"type": "unavailable"}},
        ],
    }
    given.update(copy.deepcopy(changes))
    return given


def observation(latency: JsonValue, **changes: JsonValue) -> JsonObject:
    return {
        "output": {"ph": 7},
        "path": [],
        "toolCalls": [],
        "latency": latency,
        "tokens": {"input": 1, "output": 1},
        "cost": {"amount": 1, "currency": "EUR"},
        **changes,
    }


def run(given: JsonObject) -> JsonObject:
    return run_case(given, _spec.schema_set())


def test_the_score_record_of_the_run_of_the_suite() -> None:
    found = run(case())
    assert found["passed"] is True
    assert found["metrics"] == {
        "plausible": {"score": "0.5", "passed": True},
        "matches": {"score": "0.5", "passed": True},
    }
    record = found["record"]
    assert isinstance(record, dict)
    assert record["judge"] == "judge-model"
    assert record["runs"] == 2
    assert record["latency"] == {"p50": "100ms", "p90": "300ms", "p95": "300ms", "p99": "300ms"}
    assert "observations" not in found


def test_a_std_answer_other_than_the_definition_gives_is_an_error() -> None:
    given = case()
    answers = given["answers"]
    assert isinstance(answers, list)
    answers[2] = {"metric": "matches", "record": "a", "output": {"score": 0}}
    with pytest.raises(EvalError, match="answers"):
        run(given)


def test_a_baseline_from_the_channel() -> None:
    found = run(
        case(
            baseline={"version": "1.0.0", "scores": {"plausible": "0.9", "matches": "0.5"}},
        )
        | _with_baseline({"channel": "stable", "maxRegression": Decimal("0.1")})
    )
    assert found["metrics"] == {
        "plausible": {"score": "0.5", "passed": True, "baseline": "0.9", "regressed": True},
        "matches": {"score": "0.5", "passed": True, "baseline": "0.5", "regressed": False},
    }
    assert found["passed"] is False


def _with_baseline(baseline: JsonObject, target: str = "1.1.0") -> JsonObject:
    given = case(target=target)
    manifests = given["manifests"]
    assert isinstance(manifests, dict)
    suite = manifests["evals/accuracy.yaml"]
    assert isinstance(suite, dict)
    spec = suite["spec"]
    assert isinstance(spec, dict)
    spec["baseline"] = baseline
    return {"manifests": manifests, "target": target}


def test_a_channel_that_points_to_the_candidate_gives_no_baseline() -> None:
    found = run(case() | _with_baseline({"channel": "stable"}, "1.0.0"))
    assert found["metrics"] == {
        "plausible": {"score": "0.5", "passed": True},
        "matches": {"score": "0.5", "passed": True},
    }


def test_a_baseline_that_cannot_be_obtained_fails_the_run() -> None:
    given = case(baseline={"version": "1.0.0", "interrupted": {"a": "not-started"}})
    found = run(given | _with_baseline({"channel": "stable"}))
    assert found == {"passed": False}
    with pytest.raises(EvalError, match="not an exact score"):
        run(
            case(baseline={"version": "1.0.0", "scores": {"plausible": "0.50"}})
            | _with_baseline({"channel": "stable"})
        )
    with pytest.raises(EvalError, match="points to no version"):
        run(case() | _with_baseline({"channel": "canary"}))


def test_an_interrupted_run_fails_the_suite_and_the_evaluation_gate() -> None:
    found = run(case(interrupted={"b": "cancelled"}, gate={"gate": "evaluation"}))
    assert found == {
        "passed": False,
        "gate": {"result": {"gate": "evaluation", "suites": {"accuracy": False}}, "passes": False},
    }


def test_the_performance_gate() -> None:
    found = run(case(gate={"gate": "performance"}))
    assert found["gate"] == {
        "result": {
            "gate": "performance",
            "suites": ["accuracy"],
            "latency": {"p50": "100ms", "p90": "300ms", "p95": "300ms", "p99": "300ms"},
            "runs": 2,
            "failedRuns": 0,
        },
        "passes": True,
    }
    with pytest.raises(EvalError, match="not one an eval case runs"):
        run(case(gate={"gate": "static"}))
    with pytest.raises(EvalError, match="0 policies"):
        run(case(gate={"gate": "security"}))


def test_the_observation_derived_from_a_history() -> None:
    history: list[JsonValue] = [
        {"type": "run.started", "time": "2026-03-02T09:00:00Z"},
        {"type": "run.completed", "time": "2026-03-02T09:00:00.25Z", "output": {"ph": 7}},
    ]
    found = run(case(histories={"a": history}))
    assert found["observations"] == {"a": observation(250, tokens={"input": 0, "output": 0})}
    with pytest.raises(EvalError, match="no observation to take its cost from"):
        run(case(histories={"c": history}))
    with pytest.raises(EvalError, match=r"begins with run\.started"):
        run(case(histories={"a": history[1:]}))


def test_data_that_does_not_hold_together() -> None:
    with pytest.raises(EvalError, match="no manifest of the kind Agent for reader@\\^1"):
        run(case(target="2.0.0"))
    with pytest.raises(EvalError, match="0 manifest"):
        run(case(suite="other"))
    with pytest.raises(EvalError, match="no observation"):
        run(case(observations={"a": observation(100)}))
    with pytest.raises(EvalError, match="neither output nor error"):
        run(case(answers=[{"metric": "plausible", "record": "a"}]))
    with pytest.raises(EvalError, match="no answer of the metric"):
        run(case(answers=[]))
    with pytest.raises(EvalError, match="is not an object"):
        run(case(observations={"a": 1}))
    with pytest.raises(EvalError, match="not a whole number"):
        run(case(observations={"a": observation(-1), "b": observation(1)}))
    with pytest.raises(EvalError, match="a latency is not a whole number"):
        run(case(observations={"a": observation(1), "b": observation(Decimal("1.5"))}))


def test_integral_decimals_are_counts() -> None:
    cost: JsonObject = {"amount": Decimal("1.0"), "currency": "EUR"}
    found = run(
        case(
            observations={
                "a": observation(Decimal("100.0"), cost=cost),
                "b": observation(300),
            }
        )
    )
    record = found["record"]
    assert isinstance(record, dict)
    assert record["latency"] == {"p50": "100ms", "p90": "300ms", "p95": "300ms", "p99": "300ms"}
    assert record["costs"] == [{"amount": 2, "currency": "EUR"}]


DRIFT: JsonObject = {
    "suite": "accuracy",
    "metrics": ["plausible"],
    "window": "1d",
    "maxDrift": Decimal("0.05"),
    "distribution": {"overrides": Decimal("0.25"), "inputs": {"unit": 1}},
}


def _drifting(gate: JsonObject) -> JsonObject:
    given = case()
    manifests = given["manifests"]
    assert isinstance(manifests, dict)
    policy = manifests["policies/gates.yaml"]
    assert isinstance(policy, dict)
    spec = policy["spec"]
    assert isinstance(spec, dict)
    gates = spec["gates"]
    assert isinstance(gates, dict)
    gates["drift"] = gate
    answers = given["answers"]
    assert isinstance(answers, list)
    answers[1] = {"metric": "plausible", "record": "b", "output": {"score": 1, "explanation": ""}}
    return {"manifests": manifests, "answers": answers}


def test_a_timeline_records_its_breaches() -> None:
    runs: list[JsonValue] = [
        {
            "run": "run-0001",
            "at": "2026-03-02T01:00:00Z",
            "answers": {"plausible": {"output": {"score": 1, "explanation": ""}}},
        },
        {
            "run": "run-0002",
            "at": "2026-03-03T01:00:00Z",
            "overridden": True,
            "answers": {"plausible": {"output": {"score": 0}}},
        },
    ]
    timeline: JsonObject = {
        "from": "2026-03-02T00:00:00Z",
        "until": "2026-03-04T00:00:00Z",
        "runs": runs,
    }
    found = run(case(timeline=timeline) | _drifting(DRIFT))
    # An integral decimal is the count it is: one run is as few as the gate needs.
    assert run(case(timeline=timeline) | _drifting({**DRIFT, "minRuns": Decimal("1.0")})) == found
    with pytest.raises(EvalError, match="minRuns is not a whole number"):
        run(case(timeline=timeline) | _drifting({**DRIFT, "minRuns": Decimal("1.5")}))
    assert found["passed"] is True
    assert found["breaches"] == [
        {
            "source": "sampling",
            "window": {"start": "2026-03-03T00:00:00Z", "end": "2026-03-04T00:00:00Z"},
            "runs": 1,
            "metrics": {
                "plausible": {"score": "0", "baseline": "1", "drift": "1", "breached": True}
            },
        },
        {
            "source": "distribution",
            "window": {"start": "2026-03-03T00:00:00Z", "end": "2026-03-04T00:00:00Z"},
            "runs": 1,
            "baseline": {"start": "2026-03-02T00:00:00Z", "end": "2026-03-03T00:00:00Z", "runs": 1},
            "measures": {
                "overrides": {"distance": "1", "maxShift": "0.25", "breached": True},
                "inputs": {"unit": {"distance": "0", "maxShift": "1", "breached": False}},
            },
        },
    ]


def test_a_std_answer_of_a_live_run_is_computed_natively() -> None:
    gate: JsonObject = {**DRIFT, "metrics": ["matches"]}
    del gate["distribution"]
    drifting = _drifting(gate)
    answers = drifting["answers"]
    assert isinstance(answers, list)
    answers[3] = {"metric": "matches", "record": "b", "output": {"score": 1}}
    run_one: JsonObject = {
        "run": "run-0001",
        "at": "2026-03-02T01:00:00Z",
        "input": {"vial": "V-1"},
        "observation": observation(1),
        "answers": {"matches": {"output": {"score": 0}}},
    }
    timeline: JsonObject = {
        "from": "2026-03-02T00:00:00Z",
        "until": "2026-03-03T00:00:00Z",
        "runs": [run_one],
    }
    # A live run has no expected output: exact-match gives 0, and the window drifts by 1.
    found = run(case(timeline=timeline) | drifting)
    assert found["breaches"] == [
        {
            "source": "sampling",
            "window": {"start": "2026-03-02T00:00:00Z", "end": "2026-03-03T00:00:00Z"},
            "runs": 1,
            "metrics": {"matches": {"score": "0", "baseline": "1", "drift": "1", "breached": True}},
        }
    ]
    without_observation = {key: value for key, value in run_one.items() if key != "observation"}
    assert run(case(timeline={**timeline, "runs": [without_observation]}) | drifting) == found
    recorded: JsonObject = {**run_one, "answers": {"matches": {"output": {"score": 1}}}}
    with pytest.raises(EvalError, match=r"the metric matches answers \{'score': 0\}"):
        run(case(timeline={**timeline, "runs": [recorded]}) | drifting)
    failed: JsonObject = {**run_one, "answers": {"matches": {"error": {"type": "unavailable"}}}}
    assert run(case(timeline={**timeline, "runs": [failed]}) | drifting) == found


def test_a_scheduled_re_evaluation() -> None:
    gate: JsonObject = {**DRIFT, "reevaluate": True}
    del gate["distribution"]
    again: JsonObject = {
        "observations": {"a": observation(1), "b": observation(1)},
        "answers": [
            {"metric": "plausible", "record": "a", "output": {"score": 0, "explanation": ""}},
            {"metric": "plausible", "record": "b", "output": {"score": 0, "explanation": ""}},
            {"metric": "matches", "record": "a", "output": {"score": 1}},
            {"metric": "matches", "record": "b", "output": {"score": 1}},
        ],
    }
    interrupted: JsonObject = {"interrupted": {"a": "unfinished"}}
    timeline: JsonObject = {
        "from": "2026-03-02T00:00:00Z",
        "until": "2026-03-04T00:00:00Z",
        "reevaluations": [interrupted, again],
    }
    found = run(case(timeline=timeline) | _drifting(gate))
    breaches = found["breaches"]
    assert isinstance(breaches, list)
    assert [breach["source"] for breach in breaches if isinstance(breach, dict)] == ["evaluation"]
    with pytest.raises(EvalError, match="re-evaluation"):
        run(case(timeline={**timeline, "reevaluations": [again]}) | _drifting(gate))


def test_written_instant() -> None:
    assert written_instant(Fraction(0)) == "1970-01-01T00:00:00Z"
    assert written_instant(Fraction(1_772_409_600) + Fraction(1, 4)) == "2026-03-02T00:00:00.25Z"
    with pytest.raises(EvalError, match="no finite decimal fraction"):
        written_instant(Fraction(1, 3))


def test_breach_json_of_a_distribution_without_inputs() -> None:
    breach = Breach(
        "distribution",
        Fraction(0),
        Fraction(1),
        2,
        baseline=(Fraction(0), Fraction(1), 2),
        measures={"tokens": Measure(Fraction(1), Fraction(0))},
    )
    assert breach_json(breach)["measures"] == {
        "tokens": {"distance": "1", "maxShift": "0", "breached": True}
    }


ANALYSIS: JsonObject = {"suites": ["accuracy"], "window": "1h", "maxErrorRate": 0, "minRuns": 2}


def _canary(percentage: JsonValue = 100, **analysis: JsonValue) -> JsonObject:
    """Return the case with a canary of 1.1.0 on ``stable`` at ``percentage`` and an analysis."""
    given = case()
    manifests = given["manifests"]
    assert isinstance(manifests, dict)
    environment = manifests["environments/bench.yaml"]
    assert isinstance(environment, dict)
    environment["spec"] = {
        "connections": {"judge": {"connection": "judge-model"}},
        "channels": {
            "agents": {
                "reader": {
                    "stable": {
                        "version": "1.0.0",
                        "canary": {"version": "1.1.0", "percentage": percentage},
                    }
                }
            }
        },
    }
    policy = manifests["policies/gates.yaml"]
    assert isinstance(policy, dict)
    spec = policy["spec"]
    assert isinstance(spec, dict)
    spec["canary"] = {**ANALYSIS, **analysis}
    given["canary"] = {"channel": "stable"}
    return given


def test_the_verdict_of_a_canary_window() -> None:
    found = run(_canary())
    assert found["verdict"] == "promote"
    assert found["passed"] is True
    assert run(_canary(minRuns=3))["verdict"] == "wait"
    assert run(_canary(suites=["other"]))["verdict"] == "abort"
    failing = _canary()
    failing["observations"] = {"a": observation(100), "b": observation(100, error={"type": "x"})}
    assert run(failing)["verdict"] == "abort"
    failing_rate = _canary(maxErrorRate=Decimal("0.5"))
    failing_rate["observations"] = failing["observations"]
    assert run(failing_rate)["verdict"] == "promote"


def test_a_canary_needs_its_channel_and_its_runs() -> None:
    with pytest.raises(EvalError, match=r"not assigned to the canary at 0%"):
        run(_canary(0))
    other = _canary()
    other["target"] = "1.0.0"
    with pytest.raises(EvalError, match=r"is not the version 1\.0\.0"):
        run(other)
    two = _canary()
    manifests = two["manifests"]
    assert isinstance(manifests, dict)
    manifests["policies/more.yaml"] = manifests["policies/gates.yaml"]
    with pytest.raises(EvalError, match="2 canary analyses"):
        run(two)


def test_a_canary_history_gives_its_windows() -> None:
    given = _canary()
    given["canary"] = {
        "channel": "stable",
        "history": {
            "moved": "2026-03-02T09:00:00Z",
            "until": "2026-03-02T12:30:00Z",
            "analyses": [{"at": "2026-03-02T09:00:00Z", "canary": ANALYSIS}],
            "runs": [
                {"run": "a", "at": "2026-03-02T10:10:00Z"},
                {"run": "b", "at": "2026-03-02T10:20:00Z"},
            ],
        },
    }
    found = run(given)
    assert found["verdict"] == "promote"
    assert found["windows"] == [
        {
            "window": {"start": "2026-03-02T09:00:00Z", "end": "2026-03-02T10:00:00Z"},
            "runs": [],
            "verdict": "wait",
        },
        {
            "window": {"start": "2026-03-02T10:00:00Z", "end": "2026-03-02T11:00:00Z"},
            "runs": ["a", "b"],
            "verdict": "promote",
        },
    ]
    history = given["canary"]
    assert isinstance(history, dict)
    inner = history["history"]
    assert isinstance(inner, dict)
    inner["until"] = "2026-03-02T09:30:00Z"
    assert run(given) == {"passed": False, "windows": []}
    inner["analyses"] = [
        {"at": "2026-03-02T09:00:00Z", "canary": ANALYSIS},
        {"at": "2026-03-02T08:00:00Z"},
    ]
    with pytest.raises(EvalError, match="not in the order of their times"):
        run(given)


def test_a_scheduled_re_evaluation_asks_only_the_drift_metrics() -> None:
    gate: JsonObject = {**DRIFT, "reevaluate": True}
    del gate["distribution"]
    drift_answers: list[JsonValue] = [
        {"metric": "plausible", "record": "a", "output": {"score": 0, "explanation": ""}},
        {"metric": "plausible", "record": "b", "output": {"score": 0, "explanation": ""}},
    ]
    again: JsonObject = {
        "observations": {"a": observation(1), "b": observation(1)},
        "answers": drift_answers,
    }
    timeline: JsonObject = {
        "from": "2026-03-02T00:00:00Z",
        "until": "2026-03-03T00:00:00Z",
        "reevaluations": [again],
    }
    # The metric matches is not a drift metric: the re-evaluation does not call it.
    found = run(case(timeline=timeline) | _drifting(gate))
    assert found["breaches"] == [
        {
            "source": "evaluation",
            "window": {"start": "2026-03-02T00:00:00Z", "end": "2026-03-03T00:00:00Z"},
            "runs": 2,
            "metrics": {
                "plausible": {"score": "0", "baseline": "1", "drift": "1", "breached": True}
            },
        }
    ]
    short: JsonObject = {**again, "answers": drift_answers[:1]}
    with pytest.raises(EvalError, match="no answer of the metric plausible for the record b"):
        run(case(timeline={**timeline, "reevaluations": [short]}) | _drifting(gate))


HISTORY: list[JsonValue] = [
    {"type": "run.started", "time": "2026-03-02T09:00:00Z"},
    {"type": "run.completed", "time": "2026-03-02T09:00:00.25Z", "output": {"ph": 7}},
]


@pytest.mark.parametrize("windowed", [False, True])
def test_a_canary_passes_on_the_observations_derived_from_histories(windowed: bool) -> None:
    given = _canary()
    given["histories"] = {"a": HISTORY}
    if windowed:
        given["canary"] = {
            "channel": "stable",
            "history": {
                "moved": "2026-03-02T09:00:00Z",
                "until": "2026-03-02T11:00:00Z",
                "analyses": [{"at": "2026-03-02T09:00:00Z", "canary": ANALYSIS}],
                "runs": [
                    {"run": "a", "at": "2026-03-02T10:10:00Z"},
                    {"run": "b", "at": "2026-03-02T10:20:00Z"},
                ],
            },
        }
    derived = observation(250, tokens={"input": 0, "output": 0})
    matching: JsonObject = {**given, "observations": {"a": derived, "b": observation(300)}}
    found = run(matching)
    assert found["observations"] == {"a": derived}
    assert found["verdict"] == "promote"
    expect: JsonObject = {"passed": True, "verdict": "promote", "metrics": found["metrics"]}
    assert compare_eval(matching, expect, found).passed
    # The case gives another observation than its history: the comparison sees the difference.
    mismatched: JsonObject = {
        **given,
        "observations": {"a": observation(100), "b": observation(300)},
    }
    verdict = compare_eval(mismatched, expect, run(mismatched))
    assert not verdict.passed
    assert "the observation of a passed to the metrics" in verdict.message
