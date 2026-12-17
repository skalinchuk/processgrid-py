"""What a step writes, evaluated with the values of its scope instance."""

from decimal import Decimal

import pytest
from tests.unit.interpreter.runs import Run, graph, pin, process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter import UnusableManifestError
from processgrid.core.interpreter.values import (
    Evaluated,
    EvaluationError,
    evaluate,
    evaluate_initial_state,
    evaluate_text,
)

NUMBER: JsonObject = {"type": "number"}
READING: JsonObject = {
    "type": "object",
    "properties": {"grams": NUMBER, "note": {"type": "string"}},
    "required": ["grams"],
    "additionalProperties": False,
}
INPUT: JsonObject = {
    "type": "object",
    "properties": {
        "grams": NUMBER,
        "note": {"type": "string"},
        "count": {"type": "integer"},
        "racks": {"type": "array", "items": {"type": "array", "items": {"type": "string"}}},
    },
    "required": ["grams", "count", "racks"],
    "additionalProperties": False,
}
END: JsonObject = {"kind": "end", "output": {}}
COUNT: JsonObject = {"type": "object", "properties": {"n": {"type": "integer"}}, "required": ["n"]}
RACKS: JsonValue = [["a", "b"], ["c"]]
DATA: JsonObject = {"grams": Decimal("0.10"), "count": 3, "racks": RACKS}


def ending(output: JsonValue, members: JsonObject | None = None) -> Run:
    """Return a run of a process that only ends, with ``output``."""
    end: JsonObject = {"kind": "end", "output": output}
    return Run(process({"done": end}, members, input_type=INPUT), data=DATA)


def output_of(run: Run) -> Evaluated:
    state = run.state()
    return evaluate(run.program, state, run.program.steps["done"], state.root, "output")


WRITTEN: list[tuple[JsonValue, JsonValue]] = [
    (None, None),
    (Decimal("1.50"), Decimal("1.50")),
    (True, True),
    ("plain", "plain"),
    ("${ input.grams }", Decimal("0.1")),
    ("${ input.count } vials", "3 vials"),
    ([1, "${ input.count }", ["${ input.count + 1 }"]], [1, 3, [4]]),
    ({"b": "${ input.count }", "a": {"c": "x"}}, {"a": {"c": "x"}, "b": 3}),
    # A member whose value is a plain path to an absent field is left out, at every depth.
    ({"note": "${ input.note }", "in": [{"note": "${ input.note }"}]}, {"in": [{}]}),
    ({}, {}),
    ([], []),
]


@pytest.mark.parametrize(("written", "value"), WRITTEN)
def test_the_strings_of_a_value_are_evaluated(written: JsonValue, value: JsonValue) -> None:
    found = output_of(ending(written))
    assert found == value
    assert str(found) == str(value)


def test_members_are_evaluated_in_code_point_order_i_decide_4() -> None:
    absent, divided = "${ input.racks[7] }", "${ input.count / 0 }"
    codes = [
        output_of(ending({first: absent, second: divided}))
        for first, second in [("a", "b"), ("b", "a"), ("B", "a"), ("b", "Z"), ("￿", "\U00010000")]
    ]
    index, division = EvaluationError("PGX303"), EvaluationError("PGX301")
    assert codes == [index, division, index, division, index]
    # Not in the order in which they are written.
    assert output_of(ending({"b": divided, "a": absent})) == index
    assert output_of(ending([divided, absent])) == division


def test_the_state_is_read_only_where_the_process_has_one_i_state_8() -> None:
    run = ending("${ state.n }", {"state": COUNT, "initialState": {"n": 7}})
    assert output_of(run) == 7


def test_the_input_is_converted_once_and_the_state_each_time() -> None:
    run = ending("${ input.count + state.n }", {"state": COUNT, "initialState": {"n": 7}})
    state, done = run.state(), run.program.steps["done"]
    assert evaluate(run.program, state, done, state.root, "output") == 10
    assert state.converted.keys() == {"input"}
    known = state.converted["input"]
    changed: JsonObject = {"n": 1}
    state.value = changed
    assert evaluate(run.program, state, done, state.root, "output") == 4
    assert state.converted["input"] is known


def test_what_is_not_written_is_absent() -> None:
    run = ending({"a": 1})
    state, done = run.state(), run.program.steps["done"]
    for path in (("fail",), ("fail", "message"), ("kind", "message")):
        assert evaluate(run.program, state, done, state.root, *path) is ABSENT


def test_a_value_is_found_by_the_path_to_it() -> None:
    cases: list[JsonValue] = [
        {"when": "${ input.count > 5 }", "next": "a"},
        {"when": "${ input.count > 2 }", "next": "a"},
    ]
    steps: JsonObject = {
        "pick": {"kind": "branch", "cases": cases, "default": "a"},
        "a": {"kind": "end", "output": {}},
    }
    run = Run(process(steps, input_type=INPUT), data=DATA)
    state, pick = run.state(), run.program.steps["pick"]
    found = [
        evaluate(run.program, state, pick, state.root, "cases", index, "when") for index in (0, 1)
    ]
    assert found == [False, True]


def test_an_expression_without_a_type_is_refused() -> None:
    where = r"^the expression at /spec/steps/done/output of .*analysis.* cannot be used: "
    with pytest.raises(UnusableManifestError, match=where + r"PGX\d{3}: \S"):
        output_of(ending("${ input.nothing }"))
    with pytest.raises(UnusableManifestError, match=r"^the expression at /spec/initialState/n of "):
        initial(ending({}, {"state": COUNT, "initialState": {"n": "${ input.nothing }"}}))
    unknown = process(
        {"done": {"kind": "end", "output": "${ input }"}},
        input_type={"$ref": "../schemas/sample.json"},
    )
    with pytest.raises(
        UnusableManifestError, match=where + r"it reads a value whose type is not k"
    ):
        output_of(Run(unknown))


# --- the scopes ----------------------------------------------------------------------------------


def nested() -> Run:
    """Return a run in a map step in a map step, after a step of each graph completed."""
    inner: JsonObject = {
        "kind": "map",
        "items": "${ rack }",
        "body": graph(
            {
                "weigh": {"kind": "skill", "uses": "weigh@^1", "next": "last"},
                "last": {
                    "kind": "end",
                    "output": {
                        "rack": "${ rack }",
                        "vial": "${ item }",
                        "weigh": "${ steps.weigh.output.grams }",
                        "tare": "${ steps.tare.output.grams }",
                        "first": "${ steps.first.output.grams }",
                    },
                },
            }
        ),
        "next": "packed",
    }
    outer: JsonObject = {
        "kind": "map",
        "items": "${ input.racks }",
        "as": "rack",
        "body": graph(
            {
                "tare": {"kind": "skill", "uses": "weigh@^1", "next": "vials"},
                "vials": inner,
                "packed": {"kind": "end", "output": "${ rack }"},
            }
        ),
        "next": "done",
    }
    steps: JsonObject = {
        "first": {"kind": "skill", "uses": "weigh@^1", "next": "racks"},
        "racks": outer,
        "done": {"kind": "end", "output": {}},
    }
    run = Run(
        process(steps, input_type=INPUT),
        skill("weigh", output_type=READING),
        pins=[pin("weigh")],
        data=DATA,
    )

    def done(activation: str, grams: int) -> None:
        run.record("step.scheduled", cause=1, activation=activation, attempt=1, kind="skill")
        run.record("step.completed", activation=activation, attempt=1, output={"grams": grams})

    def fan(activation: str, items: JsonValue) -> None:
        run.record("step.scheduled", cause=1, activation=activation, attempt=1, kind="map")
        run.record("map.started", cause=1, activation=activation, items=items)

    done("first#1", 1)
    fan("racks#1", RACKS)
    done("racks#1[0]/tare#1", 2)
    fan("racks#1[0]/vials#1", ["a", "b"])
    done("racks#1[0]/vials#1[1]/weigh#1", 3)
    return run


def test_an_expression_reads_the_items_and_the_steps_around_it_i_state_8() -> None:
    run = nested()
    state = run.state()
    last = run.program.steps["last"]
    scope = state.scopes["racks#1[0]/vials#1[1]"]
    assert evaluate(run.program, state, last, scope, "output") == {
        "rack": ["a", "b"],
        "vial": "b",
        "weigh": 3,
        "tare": 2,
        "first": 1,
    }
    packed = run.program.steps["packed"]
    assert evaluate(run.program, state, packed, state.scope("racks#1[1]"), "output") == ["c"]


def test_the_nearest_item_of_a_name_is_read_i_map_2() -> None:
    inner: JsonObject = {
        "kind": "map",
        "items": "${ item }",
        "body": graph({"last": {"kind": "end", "output": "${ item }"}}),
        "next": "packed",
    }
    body = graph({"vials": inner, "packed": {"kind": "end", "output": "${ item }"}})
    steps: JsonObject = {
        "racks": {"kind": "map", "items": "${ input.racks }", "body": body, "next": "done"},
        "done": {"kind": "end", "output": {}},
    }
    run = Run(process(steps, input_type=INPUT), data=DATA)
    fans: list[tuple[str, JsonValue]] = [("racks#1", RACKS), ("racks#1[0]/vials#1", ["a", "b"])]
    for activation, items in fans:
        run.record("step.scheduled", cause=1, activation=activation, attempt=1, kind="map")
        run.record("map.started", cause=1, activation=activation, items=items)
        run.record("step.started", activation=activation, attempt=1)
    # The scope instance of the outer item begins with the inner map step.
    state = run.state()
    last = run.program.steps["last"]
    found = evaluate(run.program, state, last, state.scope("racks#1[0]/vials#1[0]"), "output")
    assert found == "a"


def test_the_failure_of_on_error_reads_the_error_of_its_step_i_error_1() -> None:
    failure: JsonObject = {
        "error": "lab/spilt",
        "message": "Failed with ${ steps.weigh.error.type }",
    }
    steps: JsonObject = {
        "weigh": {"kind": "skill", "uses": "weigh@^1", "onError": failure, "next": "done"},
        "done": {"kind": "end", "output": {}},
    }
    run = Run(process(steps), skill("weigh"), pins=[pin("weigh")])
    run.record("step.scheduled", cause=1, activation="weigh#1", attempt=1, kind="skill")
    run.record("step.failed", activation="weigh#1", attempt=1, error={"type": "unavailable"})
    state, weigh = run.state(), run.program.steps["weigh"]
    found = evaluate(run.program, state, weigh, state.root, "onError", "message", failed=True)
    assert found == "Failed with unavailable"


def test_a_branch_reads_the_item_and_the_steps_around_it_i_state_8() -> None:
    branch = graph(
        {"last": {"kind": "end", "output": ["${ item }", "${ steps.weigh.output.grams }"]}}
    )
    checks: JsonObject = {"kind": "parallel", "branches": {"a": branch, "b": graph({"end": END})}}
    body: JsonObject = {
        "weigh": {"kind": "skill", "uses": "weigh@^1", "next": "checks"},
        "checks": {**checks, "next": "out"},
        "out": END,
    }
    each: JsonObject = {"kind": "map", "items": "${ [7, 8] }", "body": graph(body), "next": "done"}
    run = Run(
        process({"each": each, "done": END}),
        skill("weigh", output_type=READING),
        pins=[pin("weigh")],
    )
    run.record("step.scheduled", cause=1, activation="each#1", attempt=1, kind="map")
    run.record("map.started", cause=1, activation="each#1", items=[7, 8])
    weigh = "each#1[1]/weigh#1"
    run.record("step.scheduled", cause=1, activation=weigh, attempt=1, kind="skill")
    run.record("step.completed", activation=weigh, attempt=1, output={"grams": 3})
    run.record(
        "step.scheduled", cause=1, activation="each#1[1]/checks#1", attempt=1, kind="parallel"
    )
    state = run.state()
    scope = state.scope("each#1[1]/checks#1.a")
    last = run.program.steps["last"]
    assert evaluate(run.program, state, last, scope, "output") == [8, 3]


# --- texts ---------------------------------------------------------------------------------------


def text_of(written: JsonValue, bound: int = 9) -> object:
    run = ending(written)
    state, done = run.state(), run.program.steps["done"]
    return evaluate_text(run.program, state, done, state.root, "output", bound=bound)


@pytest.mark.parametrize(
    ("written", "text"),
    [
        ("plain", "plain"),
        ("nine code", "nine code"),
        ("ten points", "ten point"),
        # The bound counts code points.
        ("\U0001f600" * 10, "\U0001f600" * 9),
        ("", ABSENT),
        ("${ input.racks[1][0] }", "c"),
        ("${ 1 / 0 }", EvaluationError("PGX301")),
        # A whole value is written as it is in a template.
        ("${ input.count }", "3"),
        ("${ input.grams }", "0.1"),
        ("${ 2.0 }", "2"),
        ("${ input.count > 1 }", "true"),
        ("${ input.count > 5 }", "false"),
    ],
)
def test_a_text_is_evaluated_within_its_bound_i_decide_8(written: JsonValue, text: object) -> None:
    assert text_of(written) == text


@pytest.mark.parametrize("written", ["${ input.racks }", "${ null }", "${ {'a': 1} }"])
def test_a_value_that_is_not_a_text_is_refused(written: str) -> None:
    message = r"^the output of the step done cannot be used: its value is not a text$"
    with pytest.raises(UnusableManifestError, match=message):
        text_of(written)


def test_a_text_names_the_whole_path_of_what_it_refuses() -> None:
    run = ending({"a": None})
    state, done = run.state(), run.program.steps["done"]
    with pytest.raises(UnusableManifestError, match=r"^the output/a of the step done cannot"):
        evaluate_text(run.program, state, done, state.root, "output", "a", bound=9)


def test_a_text_reads_the_failure_of_its_own_step_only_when_asked_to_i_error_1() -> None:
    failure: JsonObject = {"error": "lab/spilt", "message": "${ steps.weigh.error.type }"}
    weigh: JsonObject = {"kind": "skill", "uses": "weigh@^1", "onError": failure, "next": "done"}
    run = Run(process({"weigh": weigh, "done": END}), skill("weigh"), pins=[pin("weigh")])
    run.record("step.scheduled", cause=1, activation="weigh#1", attempt=1, kind="skill")
    run.record("step.failed", activation="weigh#1", attempt=1, error={"type": "timeout"})
    of = (run.program, run.state(), run.program.steps["weigh"], run.state().root)
    assert evaluate_text(*of, "onError", "message", bound=9, failed=True) == "timeout"
    assert evaluate_text(*of, "onError", "message", bound=9) == EvaluationError("PGX306")


def test_a_text_that_is_not_written_is_absent() -> None:
    run = ending({"a": 1})
    state, done = run.state(), run.program.steps["done"]
    assert evaluate_text(run.program, state, done, state.root, "fail", "message", bound=9) is ABSENT


# --- the initial state ---------------------------------------------------------------------------


def initial(run: Run) -> Evaluated:
    return evaluate_initial_state(run.program, run.state().started)


def test_the_initial_state_reads_the_input_alone_i_run_5() -> None:
    assert initial(ending({})) is ABSENT
    run = ending(
        {}, {"state": COUNT, "initialState": {"n": "${ input.count }", "note": "${ input.note }"}}
    )
    assert initial(run) == {"n": 3}
    run = ending({}, {"state": NUMBER, "initialState": "${ input.racks[0] == [] ? 1 : 2 }"})
    assert initial(run) == 2
