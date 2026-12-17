"""Events as typed values: read from JSON data and written back unchanged."""

from decimal import Decimal

from tests.unit.interpreter.runs import TIME, check, started

from processgrid.core._json import JsonObject
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.events import (
    EventStepCompleted,
    EventStepFailed,
    event_json,
    given,
    is_external,
    read_event,
    read_history,
)

COMPLETED: JsonObject = {
    "type": "step.completed",
    "sequence": 2,
    "time": TIME,
    "activation": "weigh#1",
    "attempt": 1,
}


def test_an_event_is_written_as_it_was_read_every_number_exact() -> None:
    output: JsonObject = {"grams": [Decimal("0.10"), 9007199254740993, {"of": None}], "ok": True}
    data = check({**COMPLETED, "output": output}, "event")
    event = read_event(data)
    assert isinstance(event, EventStepCompleted)
    assert event.output == output
    written = event_json(event)
    assert written == data
    assert str(written["output"]) == str(output)
    assert event_json(read_event(started())) == started()


def test_an_absent_payload_is_told_apart_from_null() -> None:
    absent, null = (read_event(data) for data in (COMPLETED, {**COMPLETED, "output": None}))
    assert isinstance(absent, EventStepCompleted)
    assert isinstance(null, EventStepCompleted)
    assert (given(absent, "output"), given(null, "output")) == (ABSENT, None)
    assert "output" not in event_json(absent)
    assert event_json(null)["output"] is None


def test_an_event_with_a_cause_is_not_from_outside() -> None:
    error: JsonObject = {"type": "unavailable"}
    failed: JsonObject = {**COMPLETED, "type": "step.failed", "error": error}
    outside, inside, first = read_history([failed, {**failed, "cause": 1}, started()])
    assert isinstance(outside, EventStepFailed)
    assert [is_external(event) for event in (outside, inside, first)] == [True, False, True]
