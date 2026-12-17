"""What the policy of a step says of a failure."""

from decimal import Decimal

import pytest

from processgrid.core._json import JsonObject
from processgrid.core.interpreter.policy import admits_retry, handler
from processgrid.core.validator.graphs import Graph, Step


def step(**policy: object) -> Step:
    value: JsonObject = {"kind": "skill"}
    for name, member in policy.items():
        assert isinstance(member, str | dict)
        value[name] = member
    return Step("weigh", "/spec/steps/weigh", value, Graph("/spec", "weigh", {}, None))


@pytest.mark.parametrize(
    ("retry", "attempt", "error", "retried"),
    [
        ({"maxAttempts": 3}, 1, "unavailable", True),
        ({"maxAttempts": 3}, 2, "lab/spilt", True),
        ({"maxAttempts": 3}, 3, "unavailable", False),
        ({"maxAttempts": Decimal("3.0")}, 2, "unavailable", True),
        ({"maxAttempts": Decimal("3.0")}, 3, "unavailable", False),
        ({"maxAttempts": 1}, 1, "unavailable", False),
        ({"maxAttempts": 3, "retryOn": ["unavailable", "lab/spilt"]}, 1, "lab/spilt", True),
        ({"maxAttempts": 3, "retryOn": ["unavailable"]}, 1, "execution-failed", False),
    ],
)
def test_a_failure_is_retried_while_attempts_are_left_and_its_type_is_listed_i_retry_2(
    retry: JsonObject, attempt: int, error: str, retried: bool
) -> None:
    assert admits_retry(step(retry=retry), attempt, error) is retried


def test_a_step_without_a_retry_makes_one_attempt_i_retry_2() -> None:
    assert not admits_retry(step(), 1, "unavailable")


def test_a_failure_is_handled_by_the_step_that_on_error_names_i_error_1() -> None:
    assert handler(step(onError="report")) == "report"
    assert handler(step(onError={"error": "lab/spilt"})) is None
    assert handler(step()) is None
