"""The start of a run, entering a step, and the errors the interpreter creates."""

import pytest
from tests.unit.interpreter.runs import Run, command, graph, process, reaction, scripted

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Kinds, command_json
from processgrid.core.interpreter.commands import schedule_step
from processgrid.core.interpreter.entry import enter
from processgrid.core.interpreter.errors import core_error, expression_error
from processgrid.core.interpreter.events import model_json
from processgrid.core.interpreter.reaction import Reaction, Stopped
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.values import EvaluationError

END: JsonObject = {"kind": "end", "output": {}}
COUNT: JsonObject = {
    "type": "object",
    "properties": {"n": {"type": "integer", "minimum": 0}, "any": {}},
    "required": ["n"],
}


def scheduling(reaction: Reaction, entry: Entry) -> None:
    reaction.emit(schedule_step(entry.activation, entry.step.kind))


KINDS = Kinds([scripted(kind, scheduling) for kind in ("wait", "set", "map")])
HOLD: JsonObject = {"kind": "wait", "until": {"type": "signal", "signal": "go"}, "next": "done"}


def starting(initial: JsonValue = None) -> Run:
    stateful: JsonObject = {"state": COUNT, "initialState": initial}
    return Run(
        process(
            {"done": END, "hold": HOLD},
            {"start": "hold", **({} if initial is None else stateful)},
            input_type=COUNT,
        ),
        data={"n": 2, "any": "x"},
        kinds=KINDS,
    )


SCHEDULED = command("schedule-step", activation="hold#1", attempt=1, kind="wait")


def test_a_run_enters_the_start_step_in_the_root_scope_instance_i_run_4() -> None:
    assert starting().start() == [SCHEDULED]
    assert starting({"n": "${ input.n }"}).start() == [SCHEDULED]


def test_an_initial_state_that_cannot_be_evaluated_fails_the_run_i_run_5() -> None:
    error: JsonObject = {"type": "expression-error", "payload": {"code": "PGX301"}}
    run = starting({"n": "${ input.n / 0 }"})
    assert run.start() == [command("fail-run", error=error)]


def test_an_initial_state_that_is_not_valid_fails_the_run_i_run_5() -> None:
    run = starting({"n": "${ input.n - 3 }"})
    assert run.start() == [command("fail-run", error={"type": "state-invalid"})]


def test_an_error_of_the_interpreter_has_its_type_alone_i_error_3() -> None:
    assert model_json(core_error("timeout")) == {"type": "timeout"}
    failure = expression_error(EvaluationError("PGX305"))
    assert model_json(failure) == {"type": "expression-error", "payload": {"code": "PGX305"}}


def test_an_entry_is_a_new_visit_of_the_step_in_its_scope_instance_i_enter_1() -> None:
    entries: list[Entry] = []

    def noting(reaction: Reaction, entry: Entry) -> None:
        entries.append(entry)
        scheduling(reaction, entry)

    each: JsonObject = {
        "kind": "map",
        "items": "${ [1, 2] }",
        "body": graph({"note": {"kind": "set", "assign": {}, "next": "out"}, "out": END}),
        "next": "done",
    }
    it = reaction(
        Run(process({"each": each, "done": END})),
        kinds=Kinds([scripted("map", noting), scripted("set", noting)]),
    )
    enter(it, "each", it.state.root)
    for scope in ("each#1[1]", "each#1[1]", "each#1[0]", ""):
        enter(it, "each" if scope == "" else "note", it.state.scope(scope))
    assert [command_json(c)["activation"] for c in it.commands] == [
        "each#1",
        "each#1[1]/note#1",
        "each#1[1]/note#2",
        "each#1[0]/note#1",
        "each#2",
    ]
    assert [entry.step.id for entry in entries] == ["each", "note", "note", "note", "each"]
    assert entries[2].scope is it.state.scopes["each#1[1]"]
    assert entries[0].scope is it.state.root


def test_an_entry_beyond_the_limit_is_not_made_i_react_5() -> None:
    it = reaction(starting())
    others = Kinds([])
    it.kinds = KINDS
    for _ in range(1000):
        it.count_entry("", "hold")
    it.kinds = others
    with pytest.raises(Stopped, match=r"^loop-limit-exceeded$"):
        enter(it, "hold", it.state.root)
    assert it.commands == []
