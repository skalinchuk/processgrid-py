"""Laws of evaluation: every score stays from 0 to 1, and no aggregate depends on the order."""

from decimal import Decimal
from fractions import Fraction
from random import Random

from hypothesis import given
from hypothesis import strategies as st

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation.aggregates import AGGREGATES, aggregate
from processgrid.core.evaluation.answers import Answered, CallFailed, MetricFailed, Returned
from processgrid.core.evaluation.answers import read_answer as read
from processgrid.core.evaluation.budgets import Money, cost_holds, latencies, sums
from processgrid.core.evaluation.drift import DriftGate, LiveRun, breaches
from processgrid.core.evaluation.exact import cut, exact, read_score, score_text
from processgrid.core.evaluation.metrics import METRICS, value
from processgrid.core.evaluation.suites import Metric, Run, ScoreRecord, Suite, run_suite

numbers = (
    st.integers(min_value=-(10**6), max_value=10**6)
    | st.decimals(min_value=-3, max_value=3, allow_nan=False, allow_infinity=False, places=4)
    | st.fractions(min_value=0, max_value=1, max_denominator=1000).map(
        lambda f: Decimal(f.numerator) / Decimal(f.denominator)
    )
)
texts = st.text(st.characters(exclude_categories=["Cs"]), max_size=8)
values: st.SearchStrategy[JsonValue] = st.recursive(
    st.none() | st.booleans() | numbers | texts,
    lambda inner: st.lists(inner, max_size=4) | st.dictionaries(texts, inner, max_size=4),
    max_leaves=12,
)
scores = st.fractions(min_value=0, max_value=1, max_denominator=10**6)


def _scored(score: JsonValue, rest: dict[str, JsonValue]) -> JsonValue:
    return {**rest, "score": score}


outputs: st.SearchStrategy[JsonValue] = values | st.builds(
    _scored, values, st.dictionaries(texts, values, max_size=2)
)


def in_unit(found: Fraction) -> bool:
    return 0 <= found <= 1


@given(outputs, st.booleans())
def test_a_score_read_from_any_answer_is_from_zero_to_one(output: JsonValue, valid: bool) -> None:
    found = read(Returned(output), lambda _: valid)
    assert in_unit(found.score)
    assert isinstance(found, Answered | MetricFailed)
    failed = read(CallFailed({"type": "timeout"}), lambda _: valid)
    assert failed.score == 0


@given(st.lists(scores, min_size=1, max_size=12), st.sampled_from(AGGREGATES), st.randoms())
def test_an_aggregate_is_from_zero_to_one_and_ignores_the_order(
    found: list[Fraction], kind: str, random: Random
) -> None:
    shuffled = list(found)
    random.shuffle(shuffled)
    total = aggregate(kind, found)
    assert in_unit(total)
    assert min(found) <= total <= max(found)
    assert aggregate(kind, shuffled) == total
    assert aggregate(kind, list(reversed(found))) == total


@given(scores)
def test_an_exact_score_reads_back_and_cuts_within_its_value(score: Fraction) -> None:
    text = score_text(score)
    assert read_score(text) == score
    written = exact(cut(score))
    assert 0 <= written <= score
    assert score - written < Fraction(1, 10**6)


@given(st.sampled_from(sorted(METRICS)), values, values, values)
def test_every_metric_of_the_library_is_from_zero_to_one(
    name: str, expected: JsonValue, metadata: JsonValue, observed: JsonValue
) -> None:
    observation: JsonObject = observed if isinstance(observed, dict) else {"output": observed}
    case: JsonObject = {"input": {}, "expected": expected, "metadata": metadata}
    assert in_unit(value(name, {"case": case, "observation": observation}))


records = st.lists(
    st.tuples(
        st.integers(min_value=0, max_value=10**5),
        st.integers(min_value=0, max_value=100),
        st.booleans(),
        scores,
        scores | st.none(),
    ),
    min_size=1,
    max_size=10,
)


@given(
    records,
    st.sampled_from(AGGREGATES),
    scores,
    st.permutations(range(10)),
)
def test_a_score_record_is_from_zero_to_one_and_ignores_the_order_of_the_records(
    drawn: list[tuple[int, int, bool, Fraction, Fraction | None]],
    kind: str,
    threshold: Fraction,
    order: list[int],
) -> None:
    suite = Suite((Metric("first", threshold, kind), Metric("second", threshold)))
    ids = [f"r{index}" for index in range(len(drawn))]
    runs = {
        record: Run(failed, latency, Money(amount, "EUR"))
        for record, (latency, amount, failed, _, _) in zip(ids, drawn, strict=True)
    }
    answered: dict[tuple[str, str], Answered | MetricFailed] = {}
    for record, (_, _, _, first, second) in zip(ids, drawn, strict=True):
        answered["first", record] = Answered(first, {})
        answered["second", record] = (
            MetricFailed({"type": "output-invalid"}) if second is None else Answered(second, {})
        )
    shuffled = [ids[index] for index in order if index < len(ids)]
    found = run_suite(suite, ids, runs, answered)
    again = run_suite(suite, shuffled, runs, answered)
    assert isinstance(found, ScoreRecord)
    assert isinstance(again, ScoreRecord)
    assert all(in_unit(score) for score in found.scores().values())
    assert found.metrics == again.metrics
    assert found.latency == again.latency
    assert found.costs == again.costs
    assert found.budgets == again.budgets
    assert found.passed == again.passed
    assert found.failed_runs == again.failed_runs
    costs = [run.cost for run in runs.values()]
    assert sums(costs) == sums(list(reversed(costs)))
    assert cost_holds(costs, Money(50, "EUR")) == cost_holds(costs[::-1], Money(50, "EUR"))
    assert latencies([run.latency for run in runs.values()]) == found.latency


@given(st.lists(st.tuples(st.integers(min_value=0, max_value=99), scores), max_size=12), scores)
def test_every_drift_is_from_zero_to_one(drawn: list[tuple[int, Fraction]], base: Fraction) -> None:
    gate = DriftGate({"accuracy": "mean"}, Fraction(10), Fraction(1, 20))
    runs = [
        LiveRun(f"run-{index}", Fraction(at), scores={"accuracy": score})
        for index, (at, score) in enumerate(drawn)
    ]
    for breach in breaches(gate, Fraction(0), Fraction(100), runs, baseline={"accuracy": base}):
        for drifted in breach.metrics.values():
            assert in_unit(drifted.score)
            assert in_unit(drifted.drift)
            assert drifted.drift > gate.max_drift
