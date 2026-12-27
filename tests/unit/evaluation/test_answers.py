"""The score of a metric for a record from the answer of its skill: never repaired."""

from decimal import Decimal
from fractions import Fraction

import pytest

from processgrid.core._json import JsonValue
from processgrid.core.evaluation.answers import (
    OUTPUT_INVALID,
    Answered,
    CallFailed,
    MetricFailed,
    Returned,
    case_score_json,
    read_answer,
)


def anything(value: JsonValue) -> bool:
    del value
    return True


def nothing(value: JsonValue) -> bool:
    del value
    return False


@pytest.mark.parametrize(
    ("score", "value"),
    [(0, Fraction(0)), (1, Fraction(1)), (Decimal("0.25"), Fraction(1, 4)), (Decimal("1.0"), 1)],
)
def test_a_valid_output_scores_its_score_exactly(score: JsonValue, value: Fraction) -> None:
    output: JsonValue = {"score": score, "explanation": "kept"}
    found = read_answer(Returned(output), anything)
    assert found == Answered(value, output)
    assert found.score == value


@pytest.mark.parametrize(
    "output",
    [
        {"score": Decimal("1.01")},
        {"score": Decimal("-0.01")},
        {"score": -1},
        {"score": 2},
        {"score": "0.5"},
        {"score": True},
        {"score": None},
        {},
        [0.5],
        "0.5",
        None,
    ],
)
def test_an_output_without_a_score_from_zero_to_one_fails(output: JsonValue) -> None:
    assert read_answer(Returned(output), anything) == MetricFailed({"type": OUTPUT_INVALID})


def test_an_output_invalid_against_the_type_fails_even_with_a_score() -> None:
    assert read_answer(Returned({"score": 1}), nothing) == MetricFailed({"type": OUTPUT_INVALID})


def test_the_output_is_what_is_checked_against_the_type() -> None:
    output: JsonValue = {"score": 1}
    checked: list[JsonValue] = []

    def valid(value: JsonValue) -> bool:
        checked.append(value)
        return True

    read_answer(Returned(output), valid)
    assert checked == [output]


def test_a_failed_call_keeps_its_typed_error_and_scores_zero() -> None:
    error: dict[str, JsonValue] = {"type": "timeout", "payload": {"after": "30s"}}
    found = read_answer(CallFailed(error), anything)
    assert found == MetricFailed(error)
    assert found.score == 0


def test_the_score_of_a_record_as_a_score_record_writes_it() -> None:
    assert case_score_json(Answered(Fraction(1, 3), {"score": 1})) == {
        "outcome": "answered",
        "score": "1/3",
        "output": {"score": 1},
    }
    assert case_score_json(MetricFailed({"type": "unavailable"})) == {
        "outcome": "failed",
        "score": "0",
        "error": {"type": "unavailable"},
    }
