"""The ``end`` step."""

from tests.unit.interpreter.runs import Run, command, process

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Unbuilt, command_json

SCHEDULED = command("schedule-step", activation="done#1", attempt=1, kind="end")
BROKEN: JsonObject = {"type": "expression-error", "payload": {"code": "PGX301"}}


def end(**members: JsonValue) -> list[JsonObject]:
    """Return the reaction to the start of a run of one ``end`` step."""
    step: JsonObject = {"kind": "end", **members}
    return Run(process({"done": step}), data={"n": 2}).start()


def test_an_end_step_completes_with_its_output_i_end_1_i_end_3() -> None:
    outputs: list[tuple[JsonValue, JsonValue]] = [
        ("${ 1 + 1 }", 2),
        (None, None),
        ({"a": "x"}, {"a": "x"}),
    ]
    for written, value in outputs:
        assert end(output=written) == [
            SCHEDULED,
            command("complete-step", activation="done#1", attempt=1, output=value),
            command("complete-run", output=value),
        ]


def test_an_output_that_cannot_be_evaluated_fails_the_step_i_end_1() -> None:
    assert end(output="${ 1 / 0 }") == [
        SCHEDULED,
        command("fail-step", activation="done#1", attempt=1, error=BROKEN),
        command("fail-run", error=BROKEN),
    ]


def failure(**members: JsonValue) -> JsonObject:
    """Return the error with which an ``end`` step of this failure fails, and the run with it."""
    scheduled, failed, ended = end(fail={"error": "lab/spilt", **members})
    assert scheduled == SCHEDULED
    error = failed["error"]
    assert isinstance(error, dict)
    assert failed == command("fail-step", activation="done#1", attempt=1, error=error)
    assert ended == command("fail-run", error=error)
    return error


def test_an_end_step_fails_with_its_typed_failure_i_end_2_i_end_4() -> None:
    assert failure() == {"type": "lab/spilt"}
    found = failure(message="Lost ${ 1 + 1 } ml", payload={"ml": "${ 1 + 1 }"})
    assert found == {"type": "lab/spilt", "message": "Lost 2 ml", "payload": {"ml": 2}}
    assert failure(payload=None) == {"type": "lab/spilt", "payload": None}


def test_a_failure_that_cannot_be_evaluated_is_an_expression_error_i_end_2() -> None:
    assert failure(message="Lost ${ 1 / 0 } ml") == BROKEN
    assert failure(payload={"ml": "${ 1 / 0 }"}) == BROKEN
    # The message is evaluated first.
    index: JsonObject = {"type": "expression-error", "payload": {"code": "PGX303"}}
    assert failure(message="Lost ${ [1][3] } ml", payload="${ 1 / 0 }") == index


def test_an_evaluated_message_is_left_out_when_empty_and_cut_when_too_long_i_end_2() -> None:
    fail: JsonObject = {"error": "lab/spilt", "message": "${ input.note }"}
    vial = "\U0001f9ea"
    for note, message in [
        ("", {}),
        ("x", {"message": "x"}),
        (vial * 4096, {"message": vial * 4096}),
        (vial * 4096 + "x", {"message": vial * 4096}),
    ]:
        analysis = process(
            {"done": {"kind": "end", "fail": fail}},
            input_type={
                "type": "object",
                "properties": {"note": {"type": "string"}},
                "required": ["note"],
            },
        )
        found = Run(analysis, data={"note": note}).decide()
        assert not isinstance(found, Unbuilt)
        assert command_json(found[-1])["error"] == {"type": "lab/spilt", **message}
