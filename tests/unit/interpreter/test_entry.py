"""What the entries of the step kinds share: the input, the first attempt and the timeout."""

import pytest
from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, pin, process, scripted, skill, uses

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Kinds
from processgrid.core.interpreter.entry import (
    Prepared,
    begin,
    fail_at_entry,
    prepare,
    start_timeout,
)
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import model_json
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry

END: JsonObject = {"kind": "end", "output": {}}
VIAL: JsonObject = {
    "type": "object",
    "properties": {"vial": {"type": "string", "maxLength": 2}},
    "additionalProperties": False,
}
INPUT: JsonObject = {
    "type": "object",
    "properties": {"any": {"type": "string"}},
    "required": ["any"],
}
PINNED = pin("weigh", version="1.2.0")
SCHEDULED = command(
    "schedule-step", activation="weigh#1", attempt=1, kind="skill", uses=uses(PINNED)
)


def weighing(step: JsonObject | None = None, value: JsonValue = "v1") -> Run:
    """Return a run whose input has the member ``any``, and that begins with the step ``weigh``."""
    weigh: JsonObject = {"kind": "skill", "uses": "weigh@^1", "next": "done", **(step or {})}
    return Run(
        process({"weigh": weigh, "done": END}, input_type=INPUT),
        skill("weigh", "1.2.0", input_type=VIAL),
        pins=[PINNED],
        data={"any": value},
        kinds=KINDS,
    )


def test_a_step_sends_its_input_to_what_it_uses_i_enter_2() -> None:
    sent = weighing({"with": {"vial": "${ input.any }"}}).start()
    invocation: JsonObject = {"idempotencyKey": "run-1/weigh#1"}
    assert sent == [{**SCHEDULED, "input": {"vial": "v1"}, "invocation": invocation}]


def test_a_step_without_with_sends_the_empty_object_i_enter_2() -> None:
    invocation: JsonObject = {"idempotencyKey": "run-1/weigh#1"}
    assert weighing().start() == [{**SCHEDULED, "input": {}, "invocation": invocation}]


def test_an_input_that_cannot_be_evaluated_fails_the_step_at_its_entry_i_enter_2() -> None:
    error: JsonObject = {"type": "expression-error", "payload": {"code": "PGX301"}}
    run = weighing({"with": {"vial": "${ 1 / 0 }"}})
    assert run.start() == [
        SCHEDULED,
        command("fail-step", activation="weigh#1", attempt=1, error=error),
        command("fail-run", error=error),
    ]


def test_an_input_that_is_not_valid_fails_the_step_at_its_entry_i_enter_2() -> None:
    error: JsonObject = {"type": "input-invalid"}
    run = weighing({"with": {"vial": "${ input.any }"}, "timeout": "1m"}, "v100")
    assert run.start() == [
        {**SCHEDULED, "input": {"vial": "v100"}},
        command("fail-step", activation="weigh#1", attempt=1, error=error),
        command("fail-run", error=error),
    ]


def test_an_attempt_that_failed_at_its_entry_is_not_retried_i_retry_2() -> None:
    run = weighing({"with": {"vial": "${ input.any }"}, "retry": {"maxAttempts": 3}}, "v100")
    assert [each["type"] for each in run.start()] == ["schedule-step", "fail-step", "fail-run"]


def test_what_a_step_prepares_is_the_pin_the_manifest_and_the_input() -> None:
    found: list[Prepared | None] = []

    def entering(reaction: Reaction, entry: Entry) -> None:
        found.append(prepare(reaction, entry))

    run = weighing({"with": {"vial": "a"}})
    run.kinds = Kinds([scripted("skill", entering)])
    assert run.start() == []
    (prepared,) = found
    assert prepared is not None
    assert model_json(prepared.uses) == uses(PINNED)
    assert prepared.manifest.name == "weigh"
    assert prepared.input == {"vial": "a"}


@pytest.mark.parametrize(
    ("step", "durations"), [({"timeout": "1m30s"}, [90_000]), ({}, []), ({"timeout": "5ms"}, [5])]
)
def test_the_timeout_of_a_step_starts_after_its_schedule_i_enter_3(
    step: JsonObject, durations: list[int]
) -> None:
    commands = weighing(step).start()
    assert commands[0]["type"] == "schedule-step"
    assert commands[1:] == [
        command("start-timer", timer="weigh#1/timeout", duration=each) for each in durations
    ]


def test_the_shared_entries_give_the_members_they_are_given_i_enter_1() -> None:
    def entering(reaction: Reaction, entry: Entry) -> None:
        callee = reaction.program.callee(entry.step)
        if entry.step.id == "weigh":
            begin(reaction, entry)
            start_timeout(reaction, entry)
        else:
            fail_at_entry(reaction, entry, core_error("timeout"), uses=callee.pin, input=None)

    steps: JsonObject = {"weigh": {"kind": "skill", "uses": "weigh@^1", "next": "done"}}
    run = Run(process({**steps, "done": END}), skill("weigh"), pins=[pin("weigh")])
    run.kinds = Kinds([scripted("skill", entering)])
    plain = command("schedule-step", activation="weigh#1", attempt=1, kind="skill")
    assert run.start() == [plain]
    other = Run(
        process({"other": steps["weigh"], "done": END}), skill("weigh"), pins=[pin("weigh")]
    )
    other.kinds = run.kinds
    error: JsonObject = {"type": "timeout"}
    assert other.start()[:2] == [
        {**plain, "activation": "other#1", "uses": uses(pin("weigh")), "input": None},
        command("fail-step", activation="other#1", attempt=1, error=error),
    ]
