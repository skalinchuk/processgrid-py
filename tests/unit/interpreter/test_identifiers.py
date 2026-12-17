"""The identifiers of a run, as the grammar of the specification writes them."""

import pytest

from processgrid.core.interpreter import identifiers as ids
from processgrid.core.interpreter.identifiers import Frame, Holder, TimerName


@pytest.mark.parametrize(
    ("scope", "step", "visit", "activation"),
    [
        ("", "weigh", 1, "weigh#1"),
        ("", "review", 12, "review#12"),
        ("measure#1[2]", "titrate", 1, "measure#1[2]/titrate#1"),
        ("checks#1.ph", "culture", 3, "checks#1.ph/culture#3"),
        ("a#1[0]/b#2.c", "d", 4, "a#1[0]/b#2.c/d#4"),
    ],
)
def test_an_activation_is_its_scope_instance_and_a_frame_e_id_4(
    scope: str, step: str, visit: int, activation: str
) -> None:
    assert ids.activation_in(scope, step, visit) == activation
    assert ids.parse_activation(activation) == Frame(scope, step, visit)


@pytest.mark.parametrize("activation", ["measure#1", "a#1[0]/measure#2", "a#1.b/measure#10"])
def test_a_scope_instance_is_named_by_its_holder_and_its_item_or_branch_e_id_3(
    activation: str,
) -> None:
    assert ids.item_scope(activation, 12) == f"{activation}[12]"
    assert ids.parse_scope(f"{activation}[12]") == Holder(activation, index=12)
    assert ids.branch_scope(activation, "ph") == f"{activation}.ph"
    assert ids.parse_scope(f"{activation}.ph") == Holder(activation, branch="ph")


@pytest.mark.parametrize("activation", ["weigh#1", "measure#1[2]/titrate#1", "checks#1.ph/a#2"])
def test_the_identifier_of_a_timer_says_its_activation_and_its_purpose_e_id_7(
    activation: str,
) -> None:
    for timer, text, name in [
        (ids.timeout_timer(activation), "timeout", TimerName(activation, "timeout")),
        (ids.retry_timer(activation, 12), "retry-12", TimerName(activation, "retry", 12)),
        (
            ids.model_retry_timer(activation, 3, 12),
            "model-3/retry-12",
            TimerName(activation, "retry", 12, 3),
        ),
        (ids.wait_timer(activation), "wait", TimerName(activation, "wait")),
        (ids.due_timer(activation), "due", TimerName(activation, "due")),
        (ids.deadline_timer(activation, 0), "deadline-0", TimerName(activation, "deadline", 0)),
        (ids.deadline_timer(activation, 1), "deadline-1", TimerName(activation, "deadline", 1)),
    ]:
        assert timer == f"{activation}/{text}"
        assert ids.parse_timer(timer) == name


def test_the_keys_of_the_invocations_e_key_1_e_id_6() -> None:
    assert ids.step_key("run-5b2e9c", "weigh#1") == "run-5b2e9c/weigh#1"
    calls = [ids.model_call(2), ids.tool_call(2, 0), ids.guardrail_call("output", 1)]
    assert calls == ["model-2", "tool-2.0", "guardrail-output-1"]
    assert ids.call_key("run-5b2e9c", "classify#1", "model-2") == "run-5b2e9c/classify#1/model-2"


def test_a_child_run_is_numbered_after_its_parent_e_id_2() -> None:
    assert ids.child_run("run-5b2e9c", 1) == "run-5b2e9c~1"
    assert ids.child_run("run-5b2e9c~1", 2) == "run-5b2e9c~1~2"
