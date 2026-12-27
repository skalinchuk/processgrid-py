"""The rules of reachability, termination and processes: PGV029-PGV036, PGV076-PGV086, PGV118."""

import json
import sys
from collections.abc import Callable, Iterable
from decimal import Decimal
from functools import partial
from types import CodeType

from tests.unit.validator.test_scope import API, REG, TEXT, check, process, skill, world

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, Fix, Replacement
from processgrid.core.documents import Parsed
from processgrid.core.validator.checked import record
from processgrid.core.validator.engine import validate
from processgrid.core.validator.graphs import OUTPUT, Fact, Process, Step
from processgrid.core.validator.registry import discover
from processgrid.core.validator.rules.graph import components
from processgrid.core.validator.rules.processes import milliseconds
from processgrid.core.validator.world import Document, World

ASK = skill("ask", None, REG)
DONE: JsonObject = {"kind": "end", "output": {}}
WAIT: JsonObject = {"kind": "wait", "until": {"type": "duration", "duration": "1m"}}

POLICY_SCHEMA = "schemas/policy.schema.json"


def run(steps: JsonObject, start: str = "first", **spec: JsonValue) -> list[Diagnostic]:
    body: JsonObject = {
        "input": record({"urgent": {"type": "boolean"}}),
        "output": {},
        "start": start,
        "steps": steps,
        **spec,
    }
    return check({"p.yaml": process(body), "s.yaml": ASK})


def found(diagnostics: list[Diagnostic], *codes: str) -> list[tuple[str, str]]:
    return [(d.code, d.pointer) for d in diagnostics if not codes or d.code in codes]


def branch(when: str, default: str, test: str = "${ input.urgent }") -> JsonObject:
    return {
        "kind": "branch",
        "cases": [{"when": test, "next": when}],
        "default": default,
    }


def body(**steps: JsonValue) -> JsonObject:
    return {"start": next(iter(steps)), "steps": steps}


def mapped(graph: JsonObject, then: str = "done") -> JsonObject:
    return {"kind": "map", "items": "${ [1] }", "concurrency": 1, "body": graph, "next": then}


# --- PGV029 to PGV032 ------------------------------------------------------------------------


def test_a_repeated_identifier_is_reported_at_every_step_with_it() -> None:
    diagnostics = run({"first": mapped(body(done=DONE)), "done": DONE})
    assert found(diagnostics) == [
        ("PGV029", "/spec/steps/done"),
        ("PGV029", "/spec/steps/first/body/steps/done"),
    ]
    assert [d.message for d in diagnostics] == [
        "The step identifier 'done' is used again at /spec/steps/first/body/steps/done.",
        "The step identifier 'done' is used again at /spec/steps/done.",
    ]
    assert diagnostics[0].fix == Fix("Rename one of the steps.")


def test_a_route_to_no_step_is_reported_with_the_steps_of_its_graph() -> None:
    misspelt = run({"first": {**WAIT, "next": "dnoe", "onError": "done"}, "done": DONE})
    assert found(misspelt) == [("PGV030", "/spec/steps/first/next")]
    assert misspelt[0].message == "No step is named 'dnoe'."
    assert misspelt[0].fix == Fix(
        "Name an existing step: 'first', 'done'.", Replacement("/spec/steps/first/next", "done")
    )
    far = run({"first": {**WAIT, "next": "elsewhere", "onError": "done"}, "done": DONE})
    assert found(far) == [("PGV030", "/spec/steps/first/next")]
    assert far[0].fix == Fix("Name an existing step: 'first', 'done'.")
    started = run({"first": DONE}, start="nowhere")
    assert found(started) == [("PGV030", "/spec/start")]
    routes = run({"first": branch("nope", "done"), "done": DONE})
    assert found(routes) == [("PGV030", "/spec/steps/first/cases/0/next")]
    defaults = run({"first": {**branch("done", "nope")}, "done": DONE})
    assert found(defaults) == [("PGV030", "/spec/steps/first/default")]


def test_a_route_into_or_out_of_a_sub_graph_is_reported() -> None:
    inside = run({"first": branch("fin", "each"), "each": mapped(body(fin=DONE)), "done": DONE})
    assert found(inside) == [("PGV031", "/spec/steps/first/cases/0/next")]
    assert inside[0].message == (
        "'fin' is a step of /spec/steps/each/body, not of the graph this step is in."
    )
    outside = run({"first": mapped(body(go={**WAIT, "next": "done"})), "done": DONE})
    assert found(outside) == [("PGV031", "/spec/steps/first/body/steps/go/next")]
    started = run({"first": mapped({"start": "done", "steps": {"fin": DONE}}), "done": DONE})
    assert found(started) == [("PGV031", "/spec/steps/first/body/start")]


def test_a_step_not_reached_from_the_start_is_reported() -> None:
    diagnostics = run({"first": DONE, "spare": {**WAIT, "next": "first"}})
    assert found(diagnostics) == [("PGV032", "/spec/steps/spare")]
    assert diagnostics[0].message == "The step 'spare' is never reached from 'first'."
    assert diagnostics[0].fix == Fix("Route to 'spare' from a step of its graph, or remove it.")
    in_body = run({"first": mapped(body(fin=DONE, spare=DONE)), "done": DONE})
    assert found(in_body) == [("PGV032", "/spec/steps/first/body/steps/spare")]
    assert found(run({"first": DONE, "spare": DONE}, start="nowhere"), "PGV032") == []


# --- PGV033 to PGV036 ------------------------------------------------------------------------


def test_a_step_from_which_no_end_can_be_reached_is_reported() -> None:
    loop = run({"first": {**WAIT, "next": "second"}, "second": {**WAIT, "next": "first"}})
    assert found(loop) == [("PGV033", "/spec/steps/first"), ("PGV033", "/spec/steps/second")]
    assert loop[0].message == "No end step can be reached from 'first'."
    assert loop[0].fix == Fix(
        "Give a step of the loop a case, a default or an onError that leads to an end step."
    )
    way_out: JsonObject = {**WAIT, "next": "first", "onError": "done"}
    assert run({"first": {**WAIT, "next": "second"}, "second": way_out, "done": DONE}) == []
    broken = run({"first": {**WAIT, "next": "second"}, "second": {**WAIT, "next": "nope"}})
    assert found(broken) == [("PGV030", "/spec/steps/second/next")]


def test_a_loop_in_which_nothing_waits_is_reported_once() -> None:
    state = record({"n": {"type": "integer"}})
    loop: JsonObject = {
        "first": {"kind": "set", "assign": {"n": 1}, "next": "check"},
        "check": branch("done", "first"),
        "done": DONE,
    }
    diagnostics = run(loop, state=state, initialState={"n": 0})
    assert found(diagnostics) == [("PGV034", "/spec/steps/check")]
    assert (
        diagnostics[0].message == "The steps 'check', 'first' form a loop in which nothing waits."
    )
    assert diagnostics[0].fix == Fix(
        "Put a step that waits or calls a skill into the loop, or end it."
    )
    itself = run({"first": branch("done", "first"), "done": DONE})
    assert found(itself) == [("PGV034", "/spec/steps/first")]
    waiting: JsonObject = {
        "first": {**WAIT, "next": "check"},
        "check": branch("done", "first"),
        "done": DONE,
    }
    assert run(waiting) == []


def test_the_components_of_a_graph_that_have_a_cycle() -> None:
    edges: dict[str, list[str]] = {
        "a": ["b"],
        "b": ["a", "c"],
        "c": ["d", "x"],
        "d": ["d"],
        "e": [],
    }
    assert components(list(edges), lambda node: edges.get(node, [])) == [["a", "b"], ["d"]]


def subprocess(name: str, calls: str, *, way_out: bool = False) -> JsonObject:
    call: JsonObject = {"kind": "subprocess", "uses": f"{calls}@^1", "with": {}, "next": "done"}
    steps: JsonObject = {"call": call, "done": DONE}
    if way_out:
        steps = {"route": branch("call", "done", "${ true }"), **steps}
    spec: JsonObject = {"input": {}, "output": {}, "start": next(iter(steps)), "steps": steps}
    return process(spec, name=name)


def test_a_recursion_of_processes_without_an_end_is_reported() -> None:
    itself = check({"p.yaml": subprocess("intake", "intake")})
    assert found(itself) == [("PGV035", "/spec/steps/call/uses")]
    assert itself[0].message == (
        "The process 'intake' calls itself through 'intake' -> 'intake' on every path."
    )
    assert itself[0].fix == Fix(
        "Give one process of the cycle a path to an end step that does not call the next."
    )
    pair = check({"a.yaml": subprocess("a", "b"), "b.yaml": subprocess("b", "a")})
    assert [(d.source, d.pointer, d.message) for d in pair] == [
        (
            "b.yaml",
            "/spec/steps/call/uses",
            "The process 'a' calls itself through 'a' -> 'b' -> 'a' on every path.",
        )
    ]
    escape = check({"a.yaml": subprocess("a", "b", way_out=True), "b.yaml": subprocess("b", "a")})
    assert escape == []
    unresolved = check({"a.yaml": subprocess("a", "nowhere")})
    assert found(unresolved, "PGV035") == []


def recursive_map(items: str, schema: JsonObject | None = None) -> list[str]:
    """Return where PGV035 reports a process whose ``map`` over ``items`` calls the process."""
    call: JsonObject = {"kind": "subprocess", "uses": "intake@^1", "with": {}, "next": "fin"}
    each = {**mapped(body(call=call, fin=DONE)), "items": items}
    spec: JsonObject = {
        "input": record({"vials": schema}) if schema else {},
        "output": {},
        "start": "each",
        "steps": {"each": each, "done": DONE},
    }
    return [pointer for _, pointer in found(check({"p.yaml": process(spec)}), "PGV035")]


CALL = "/spec/steps/each/body/steps/call/uses"
VIALS: JsonObject = {"type": "array", "items": {"type": "string"}}


def test_a_recursion_in_a_map_that_always_has_an_item_is_reported() -> None:
    assert recursive_map("${ [1] }") == [CALL]
    assert recursive_map("${ input.vials }", {**VIALS, "minItems": 1}) == [CALL]
    assert recursive_map("${ input.vials }", {**VIALS, "minItems": 2}) == [CALL]


def test_a_recursion_in_a_map_that_may_have_no_item_can_end() -> None:
    assert recursive_map("${ [] }") == []
    assert recursive_map("${ input.vials }", VIALS) == []
    assert recursive_map("${ input.vials }", {**VIALS, "minItems": 0}) == []
    # A filtered list has the items of its source, not its bounds.
    least: JsonObject = {**VIALS, "minItems": 1}
    assert recursive_map("${ input.vials.filter(v, v != '') }", least) == []


def test_a_map_whose_body_can_end_without_the_call_is_no_obstacle() -> None:
    call: JsonObject = {"kind": "subprocess", "uses": "intake@^1", "with": {}, "next": "fin"}
    choose = branch("call", "fin", "${ 1 < 2 }")
    spec: JsonObject = {
        "input": {},
        "output": {},
        "start": "each",
        "steps": {"each": mapped(body(choose=choose, call=call, fin=DONE)), "done": DONE},
    }
    assert found(check({"p.yaml": process(spec)}), "PGV035") == []


def test_a_recursion_in_a_map_inside_a_map_needs_an_item_in_both() -> None:
    call: JsonObject = {"kind": "subprocess", "uses": "intake@^1", "with": {}, "next": "fin"}
    at = "/spec/steps/outer/body/steps/inner/body/steps/call/uses"
    for outer, inner, reported in (
        ("${ [1] }", "${ [1] }", [("PGV035", at)]),
        ("${ [] }", "${ [1] }", []),
        ("${ [1] }", "${ [] }", []),
    ):
        nested = {**mapped(body(call=call, fin=DONE), "out"), "items": inner}
        steps: JsonObject = {
            "outer": {**mapped(body(inner=nested, out=DONE)), "items": outer},
            "done": DONE,
        }
        spec: JsonObject = {"input": {}, "output": {}, "start": "outer", "steps": steps}
        assert found(check({"p.yaml": process(spec)}), "PGV035") == reported


def test_a_map_over_what_is_not_known_to_be_a_list_is_no_obstacle() -> None:
    # The expression has its own diagnostic, and nothing is known of the items.
    assert recursive_map("${ 1 }") == []
    assert recursive_map("${ input.nothing }") == []


def composite(name: str, *calls: str) -> JsonObject:
    elements: list[JsonValue] = [{"id": f"e{i}", "uses": f"{c}@^1"} for i, c in enumerate(calls)]
    return skill(name, None, REG, kind="composite", steps=elements, result="${ steps.e0.output }")


def agent(name: str, *skills: str) -> JsonObject:
    return {
        "apiVersion": API,
        "kind": "Agent",
        "metadata": {"name": name, "version": "1.0.0"},
        "spec": {
            "description": "Reads.",
            "model": {"connection": "reader"},
            "instructions": "Read.",
            "input": record({"vialId": TEXT}),
            "output": REG,
            "skills": [f"{s}@^1" for s in skills],
            "policy": {"maxTurns": 1},
        },
    }


def test_a_composite_skill_or_an_agent_that_calls_itself_is_reported() -> None:
    itself = check({"c.yaml": composite("prepare", "ask", "prepare"), "s.yaml": ASK})
    assert found(itself, "PGV036") == [("PGV036", "/spec/implementation/steps/1/uses")]
    message = [d.message for d in itself if d.code == "PGV036"]
    assert message == ["'prepare' calls itself through 'prepare' -> 'prepare'."]
    mutual = check({"a.yaml": agent("reader", "helper"), "c.yaml": composite("helper", "reader")})
    assert [(d.source, d.pointer) for d in mutual if d.code == "PGV036"] == [
        ("c.yaml", "/spec/implementation/steps/0/uses")
    ]
    via_process = check(
        {
            "a.yaml": agent("reader", "intake"),
            "p.yaml": process(
                {
                    "input": {},
                    "output": {},
                    "start": "ask",
                    "steps": {
                        "ask": {"kind": "agent", "uses": "reader@^1", "with": {}, "next": "done"},
                        "done": DONE,
                    },
                },
                name="intake",
            ),
        }
    )
    assert [(d.source, d.pointer) for d in via_process if d.code == "PGV036"] == [
        ("p.yaml", "/spec/steps/ask/uses")
    ]


def test_a_manifest_searched_once_is_not_searched_again() -> None:
    diagnostics = check(
        {
            "a.yaml": agent("reader", "helper", "lister"),
            "b.yaml": agent("helper", "lister"),
            "c.yaml": agent("lister", "reader"),
        }
    )
    assert [(d.source, d.pointer, d.message) for d in diagnostics if d.code == "PGV036"] == [
        (
            "c.yaml",
            "/spec/skills/0",
            "'reader' calls itself through 'reader' -> 'helper' -> 'lister' -> 'reader'.",
        )
    ]


def test_a_cycle_of_processes_alone_is_not_one_of_skills_or_agents() -> None:
    pair = check({"a.yaml": subprocess("a", "b", way_out=True), "b.yaml": subprocess("b", "a")})
    assert found(pair, "PGV036") == []
    chain = check(
        {"c.yaml": composite("prepare", "ask"), "s.yaml": ASK, "a.yaml": agent("reader", "prepare")}
    )
    assert found(chain, "PGV036") == []


# --- PGV076 to PGV086 ------------------------------------------------------------------------


def parallel(*names: str) -> JsonObject:
    return {
        "kind": "parallel",
        "branches": {name: body(**{f"{name}End": DONE}) for name in names},
        "next": "done",
    }


def test_a_parallel_step_has_two_branches() -> None:
    one = run({"first": parallel("only"), "done": DONE})
    assert [(d.code, d.pointer, d.message) for d in one] == [
        (
            "PGV076",
            "/spec/steps/first/branches",
            "A parallel step needs at least two branches; it has 1.",
        )
    ]
    assert one[0].fix == Fix("Add a branch, or replace the step by its one branch.")
    assert run({"first": parallel("left", "right"), "done": DONE}) == []


def test_an_end_step_has_output_or_fail() -> None:
    errors: JsonObject = {"lost": {"description": "Lost."}}
    both = run({"first": {"kind": "end", "output": {}, "fail": {"error": "lost"}}}, errors=errors)
    assert [(d.code, d.message) for d in both] == [
        ("PGV077", "The end step has both output and fail.")
    ]
    neither = run({"first": {"kind": "end"}})
    assert [(d.code, d.message) for d in neither] == [
        ("PGV077", "The end step has neither output nor fail.")
    ]
    assert neither[0].fix == Fix("Give it either output or fail.")


STATE = record({"count": {"type": "integer"}, "label": TEXT})


def test_the_state_and_its_initial_value_go_together() -> None:
    missing = run({"first": DONE}, state=STATE)
    assert [(d.code, d.pointer, d.message) for d in missing] == [
        ("PGV078", "/spec", "The process has a state type but no initialState.")
    ]
    bump: JsonObject = {"kind": "set", "assign": {"count": 1}, "next": "done"}
    stateless = run({"first": bump, "done": DONE}, initialState={})
    assert [(d.code, d.pointer, d.message) for d in stateless] == [
        (
            "PGV079",
            "/spec/initialState",
            "The process has no state type, so initialState has nothing to set.",
        ),
        (
            "PGV079",
            "/spec/steps/first",
            "The process has no state type, so the set step 'first' has nothing to set.",
        ),
    ]
    assert stateless[0].fix == Fix("Declare a state type, or remove initialState.")


def test_the_state_is_a_closed_record() -> None:
    def state(schema: JsonValue) -> list[tuple[str, str]]:
        return found(run({"first": DONE}, state=schema, initialState=1), "PGV080")

    assert state({"type": "integer"}) == [("PGV080", "/spec/state")]
    assert state(
        {"type": "object", "properties": {"n": {"type": "integer"}}, "additionalProperties": True}
    ) == [("PGV080", "/spec/state")]
    assert state({"type": "object", "additionalProperties": False}) == []
    assert (
        state(
            {"$ref": "#/$defs/s", "$defs": {"s": {"type": "object", "additionalProperties": False}}}
        )
        == []
    )
    assert state({"type": "string", "minLength": 2, "maxLength": 1}) == []


def test_every_key_of_assign_is_a_field_of_the_state() -> None:
    bump: JsonObject = {
        "kind": "set",
        "assign": {"count": 1, "lable": "x", "other": 2},
        "next": "done",
    }
    diagnostics = run(
        {"first": bump, "done": DONE}, state=STATE, initialState={"count": 0, "label": ""}
    )
    assert found(diagnostics) == [
        ("PGV081", "/spec/steps/first/assign/lable"),
        ("PGV081", "/spec/steps/first/assign/other"),
    ]
    assert diagnostics[0].message == "'lable' is not a field of the state."
    assert diagnostics[0].fix == Fix(
        "Assign a field of the state: 'count', 'label'.",
        Replacement("/spec/steps/first/assign", {"count": 1, "label": "x", "other": 2}),
    )
    assert diagnostics[1].fix == Fix("Assign a field of the state: 'count', 'label'.")
    open_state: JsonObject = {"type": "object", "properties": {"count": {"type": "integer"}}}
    assert (
        found(run({"first": bump, "done": DONE}, state=open_state, initialState={}), "PGV081") == []
    )


ERRORS: JsonObject = {"lost": {"description": "Lost."}}


def retrying(step: JsonObject, *errors: str) -> JsonObject:
    return {**step, "retry": {"maxAttempts": 2, "retryOn": list(errors)}, "next": "done"}


def test_a_step_retries_only_on_errors_it_can_fail_with() -> None:
    asking = retrying({"kind": "skill", "uses": "ask@^1"}, "timeout", "lost")
    diagnostics = run({"first": asking, "done": DONE}, errors=ERRORS)
    assert found(diagnostics) == [("PGV082", "/spec/steps/first/retry/retryOn/1")]
    assert diagnostics[0].message == "The step cannot fail with 'lost'."
    assert diagnostics[0].fix is not None
    assert diagnostics[0].fix.description.startswith(
        "Name an error type the step can fail with: 'timeout', "
    )
    child = process(
        {"input": {}, "output": {}, "errors": ERRORS, "start": "d", "steps": {"d": DONE}},
        name="child",
    )
    calling = retrying({"kind": "subprocess", "uses": "child@^1", "with": {}}, "lost", "gone")
    spec: JsonObject = {
        "input": {},
        "output": {},
        "start": "first",
        "steps": {"first": calling, "done": DONE},
    }
    found_child = check({"p.yaml": process(spec), "c.yaml": child})
    assert found(found_child) == [("PGV082", "/spec/steps/first/retry/retryOn/1")]
    assert found(check({"p.yaml": process(spec)}), "PGV082") == []


def test_a_failure_names_a_declared_error_type() -> None:
    def fails(error: str, errors: JsonObject) -> list[Diagnostic]:
        handler: JsonObject = {
            "kind": "skill",
            "uses": "ask@^1",
            "next": "done",
            "onError": {"error": error},
        }
        return run(
            {"first": handler, "done": {"kind": "end", "fail": {"error": error}}}, errors=errors
        )

    assert fails("lost", ERRORS) == []
    diagnostics = fails("gone", ERRORS)
    assert found(diagnostics) == [
        ("PGV083", "/spec/steps/done/fail/error"),
        ("PGV083", "/spec/steps/first/onError/error"),
    ]
    assert diagnostics[0].message == "The process does not declare the error type 'gone'."
    assert diagnostics[0].fix == Fix("Declare 'gone' in errors, or use a declared type: 'lost'.")
    assert fails("gone", {})[0].fix == Fix(
        "Declare 'gone' in errors, or use a declared type: none."
    )


def test_a_core_error_type_is_not_declared() -> None:
    errors: JsonObject = {"timeout": {"description": "Late."}, "lost": {"description": "Lost."}}
    diagnostics = run({"first": DONE}, errors=errors)
    assert [(d.code, d.pointer, d.message) for d in diagnostics] == [
        ("PGV084", "/spec/errors/timeout", "'timeout' is a core error type and cannot be declared.")
    ]
    assert diagnostics[0].fix == Fix("Choose another name, such as 'intake-timeout'.")


def test_durations_that_must_be_positive() -> None:
    zero, some = "0s", "1m"
    retry: JsonObject = {"maxAttempts": 2, "backoff": {"delay": zero, "maxDelay": zero}}
    human: JsonObject = {
        "kind": "human",
        "title": "Look",
        "form": record({}),
        "assignees": ["user:avery"],
        "timeout": zero,
        "onTimeout": {"action": "escalate", "assignees": ["user:blake"], "timeout": "0h0m"},
        "next": "done",
    }
    asking: JsonObject = {
        "kind": "skill",
        "uses": "ask@^1",
        "retry": retry,
        "timeout": some,
        "next": "look",
    }
    diagnostics = run({"first": asking, "look": human, "done": DONE})
    assert found(diagnostics) == [
        ("PGV085", "/spec/steps/first/retry/backoff/delay"),
        ("PGV085", "/spec/steps/first/retry/backoff/maxDelay"),
        ("PGV085", "/spec/steps/look/onTimeout/timeout"),
        ("PGV085", "/spec/steps/look/timeout"),
    ]
    assert diagnostics[0].message == "The duration must be greater than zero."
    assert diagnostics[0].fix == Fix("Write a positive duration.")
    completing: JsonObject = {**human, "timeout": some, "onTimeout": {"action": "fail"}}
    assert run({"first": completing, "done": DONE}) == []


def trigger(spec: JsonObject) -> dict[str, JsonValue]:
    target = process({"input": {}, "output": {}, "start": "d", "steps": {"d": DONE}})
    return {
        "t.yaml": {
            "apiVersion": API,
            "kind": "Trigger",
            "metadata": {"name": "t"},
            "spec": {"target": {"process": "intake", "channel": "stable"}, **spec},
        },
        "p.yaml": target,
    }


def test_the_durations_of_triggers_and_policies() -> None:
    every: JsonObject = {"type": "schedule", "schedule": {"type": "interval", "interval": "0ms"}}
    assert found(check(trigger(every)), "PGV085") == [("PGV085", "/spec/schedule/interval")]
    cron: JsonObject = {"type": "schedule", "schedule": {"type": "cron", "cron": "0 * * * *"}}
    assert found(check(trigger(cron)), "PGV085") == []
    poll: JsonObject = {
        "type": "condition",
        "source": {"uses": "ask@^1"},
        "interval": "0d",
        "condition": "${ true }",
    }
    assert found(check({**trigger(poll), "s.yaml": ASK}), "PGV085") == [
        ("PGV085", "/spec/interval")
    ]
    api: JsonObject = {"type": "api", "mode": "sync", "timeout": "0s"}
    assert found(check(trigger(api)), "PGV085") == [("PGV085", "/spec/timeout")]
    assert found(check(trigger({"type": "api", "mode": "sync"})), "PGV085") == []
    policy: JsonObject = {
        "apiVersion": API,
        "kind": "Policy",
        "metadata": {"name": "release"},
        "spec": {
            "environments": ["prod"],
            "gates": {
                "drift": {
                    "suite": "accuracy",
                    "metrics": ["m"],
                    "window": "0m",
                    "minRuns": 1,
                    "maxDrift": Decimal("0.1"),
                }
            },
        },
    }
    assert found(check({"policy.yaml": policy}), "PGV085") == [
        ("PGV085", "/spec/gates/drift/window")
    ]


def test_the_window_of_a_canary_analysis_is_greater_than_zero() -> None:
    # The canary analysis of a policy is in releases later than the pinned one: its schema is
    # given the member, so that the policy is valid under it and the rule reads it.
    files = {path: _spec.read_bytes(path) for path in _spec.files()}
    schema = json.loads(files[POLICY_SCHEMA])
    schema["$defs"]["spec"]["properties"]["canary"] = {"type": "object"}
    files[POLICY_SCHEMA] = json.dumps(schema).encode()
    canary: JsonObject = {"suites": ["accuracy"], "maxErrorRate": 0}
    policy: JsonObject = {
        "apiVersion": API,
        "kind": "Policy",
        "metadata": {"name": "release"},
        "spec": {"environments": ["prod"], "gates": {}, "canary": {**canary, "window": "0s"}},
    }
    with _spec.candidate(_spec.Release("0.0.0-canary", files)):
        schemas = _spec.schema_set()
        rule = [r for r in discover() if r.code == "PGV085"]
        world = World((Document("policy.yaml", Parsed(policy)),))
        assert found(validate(world, schemas, rule)) == [("PGV085", "/spec/canary/window")]
        spec = policy["spec"]
        assert isinstance(spec, dict)
        positive: JsonObject = {**policy, "spec": {**spec, "canary": {**canary, "window": "1h"}}}
        world = World((Document("policy.yaml", Parsed(positive)),))
        assert validate(world, schemas, rule) == []


def test_max_delay_is_not_below_delay() -> None:
    def backoff(delay: str, most: str) -> list[Diagnostic]:
        retry: JsonObject = {"maxAttempts": 3, "backoff": {"delay": delay, "maxDelay": most}}
        return run(
            {
                "first": {"kind": "skill", "uses": "ask@^1", "retry": retry, "next": "done"},
                "done": DONE,
            }
        )

    below = backoff("1m", "59s")
    at = "/spec/steps/first/retry/backoff/maxDelay"
    assert [(d.code, d.pointer, d.message) for d in below] == [
        ("PGV086", at, "maxDelay 59s is less than delay 1m.")
    ]
    assert below[0].fix == Fix("Make maxDelay at least 1m.", Replacement(at, "1m"))
    assert backoff("1m", "60s") == []
    assert backoff("1h", "1d") == []


def test_a_duration_in_milliseconds() -> None:
    assert milliseconds("1d2h3m4s5ms") == 86_400_000 + 2 * 3_600_000 + 3 * 60_000 + 4000 + 5
    assert milliseconds("250ms") == 250
    assert milliseconds("0s") == 0


# --- PGV118 ----------------------------------------------------------------------------------


def test_the_activation_of_a_first_visit_is_bounded() -> None:
    long = "a" + "b" * 62

    def nested(depth: int, kind: str) -> JsonObject:
        graph: JsonObject = body(fin=DONE)
        for _ in range(depth):
            step: JsonObject
            if kind == "map":
                step = mapped(graph, then="fin")
            else:
                step = {
                    "kind": "parallel",
                    "branches": {long: graph, "other": body(fin=DONE)},
                    "next": "fin",
                }
            graph = {"start": long, "steps": {long: step, "fin": DONE}}
        return graph

    def over(depth: int, kind: str) -> list[int]:
        graph = nested(depth, kind)
        spec: JsonObject = {"input": {}, "output": {}, **graph}
        return [
            d.pointer.count("/steps/")
            for d in check({"p.yaml": process(spec)})
            if d.code == "PGV118"
        ]

    # A map frame is 63 + "#1[0]/" = 69 characters; 14 of them and "fin#1" make 971, 15 make 1040;
    # the innermost map step itself, after 14 frames, has 14 * 69 + 65 = 1031 characters.
    assert over(14, "map") == []
    assert over(15, "map") == [15, 16]
    # A parallel frame is 63 + "#1." + 63 + "/" = 130 characters; 7 and "fin#1" make 915, 8 make
    # 1045.
    assert over(7, "parallel") == []
    assert over(8, "parallel") == [9]
    deep = process({"input": {}, "output": {}, **nested(8, "parallel")})
    lengths = [d.message.split(" has ")[1] for d in check({"p.yaml": deep}) if d.code == "PGV118"]
    assert lengths == ["1045 characters, more than its bound of 1024."]
    message = [
        d.message
        for d in check({"p.yaml": process({"input": {}, "output": {}, **nested(15, "map")})})
        if d.code == "PGV118"
    ]
    assert message[1:] == [
        "The activation of the first visit of 'fin' has 1040 characters,"
        " more than its bound of 1024."
    ]


def test_an_on_error_that_names_no_step_is_reported() -> None:
    diagnostics = run({"first": {**WAIT, "next": "done", "onError": "nope"}, "done": DONE})
    assert found(diagnostics) == [("PGV030", "/spec/steps/first/onError")]


def test_every_call_that_closes_a_cycle_is_reported_once() -> None:
    diagnostics = check(
        {"a.yaml": agent("reader", "helper"), "b.yaml": agent("helper", "reader", "helper")}
    )
    assert [(d.source, d.pointer) for d in diagnostics if d.code == "PGV036"] == [
        ("b.yaml", "/spec/skills/0"),
        ("b.yaml", "/spec/skills/1"),
    ]


def test_a_recursion_after_other_steps_is_reported() -> None:
    call: JsonObject = {"kind": "subprocess", "uses": "intake@^1", "with": {}, "next": "done"}
    steps: JsonObject = {"pause": {**WAIT, "next": "call"}, "call": call, "done": DONE}
    spec: JsonObject = {"input": {}, "output": {}, "start": "pause", "steps": steps}
    found_here = check({"p.yaml": process(spec, name="intake")})
    assert found(found_here) == [("PGV035", "/spec/steps/call/uses")]


# --- PGV035 through the sub-graphs of a step ----------------------------------------------------


def calling(then: str = "fin") -> JsonObject:
    return {"kind": "subprocess", "uses": "intake@^1", "with": {}, "next": then}


def split(join: str | None, **branches: JsonValue) -> JsonObject:
    step: JsonObject = {"kind": "parallel", "branches": dict(branches), "next": "done"}
    return step if join is None else {**step, "join": join}


def recursion(start: JsonObject) -> list[tuple[str, str]]:
    spec: JsonObject = {
        "input": {},
        "output": {},
        "start": "split",
        "steps": {"split": start, "done": DONE},
    }
    return found(check({"p.yaml": process(spec)}), "PGV035")


AGAIN = body(again=calling(), fin=DONE)
QUICK = body(fin=DONE)
AGAIN_AT = "/spec/steps/split/branches/a/steps/again/uses"


def test_a_call_in_a_branch_that_every_run_joins_is_on_the_path() -> None:
    assert recursion(split(None, a=AGAIN, b=QUICK)) == [("PGV035", AGAIN_AT)]
    assert recursion(split("all", a=AGAIN, b=QUICK)) == [("PGV035", AGAIN_AT)]
    assert recursion(split("all", a=QUICK, b=QUICK)) == []
    way_out = body(route=branch("again", "fin", "${ true }"), again=calling(), fin=DONE)
    assert recursion(split("all", a=way_out, b=QUICK)) == []


def test_a_call_in_one_branch_of_a_first_join_is_not_on_the_path() -> None:
    assert recursion(split("first", a=AGAIN, b=QUICK)) == []
    assert recursion(split("first", a=AGAIN, b=AGAIN)) == [
        ("PGV035", AGAIN_AT),
        ("PGV035", "/spec/steps/split/branches/b/steps/again/uses"),
    ]


def test_a_parallel_step_inside_a_branch_is_followed() -> None:
    inner = body(inner=split("all", a=AGAIN, b=QUICK), done=DONE)
    assert recursion(split("all", a=inner, b=QUICK)) == [
        ("PGV035", "/spec/steps/split/branches/a/steps/inner/branches/a/steps/again/uses")
    ]
    escaping = body(inner=split("first", a=AGAIN, b=QUICK), done=DONE)
    assert recursion(split("all", a=escaping, b=QUICK)) == []


def test_a_call_inside_a_map_of_a_branch_stands_in_the_way_only_when_the_map_has_an_item() -> None:
    always = mapped(body(again=calling(), fin=DONE), "fin")
    perhaps = {**always, "items": "${ [] }"}
    at = "/spec/steps/split/branches/a/steps/each/body/steps/again/uses"
    assert recursion(split("all", a=body(each=always, fin=DONE), b=QUICK)) == [("PGV035", at)]
    assert recursion(split("all", a=body(each=perhaps, fin=DONE), b=QUICK)) == []


def test_a_parallel_step_before_the_recursion_is_passed_through() -> None:
    steps: JsonObject = {
        "split": {**split("all", a=QUICK, b=QUICK), "next": "call"},
        "call": calling("done"),
        "done": DONE,
    }
    spec: JsonObject = {"input": {}, "output": {}, "start": "split", "steps": steps}
    assert found(check({"p.yaml": process(spec)}), "PGV035") == [
        ("PGV035", "/spec/steps/call/uses")
    ]


# --- the cost of the rules of a graph -----------------------------------------------------------

SHORT, LONG = 100, 400
"""The lengths of two chains of steps: the second is four times the first."""

DEEP = 2000
"""The length of a chain that no rule can follow by recursion: twice what Python allows."""

LINEAR, QUADRATIC = 5.0, 20.0
"""How many times the work of a chain of SHORT steps a chain of LONG steps may take.

Work that visits each step and edge a bounded number of times grows four times, and work that is
quadratic sixteen times; the walk these rules replaced was cubic, and would grow sixty-four times.
"""

CALLS = frozenset({"PGV035", "PGV036"})
"""The rules that follow calls between manifests: their work grows with the square of the steps."""


def work(act: Callable[[], object]) -> int:
    """Return how many instructions of the interpreter ``act`` executes.

    Unlike a time, the count does not depend on the machine or on what else it is doing.
    """
    count = 0

    def one(_code: CodeType, _offset: int) -> None:
        nonlocal count
        count += 1

    events = sys.monitoring.events
    tool = next(free for free in range(6) if sys.monitoring.get_tool(free) is None)
    sys.monitoring.use_tool_id(tool, "work")
    sys.monitoring.register_callback(tool, events.INSTRUCTION, one)
    sys.monitoring.set_events(tool, events.INSTRUCTION)
    try:
        act()
    finally:
        sys.monitoring.set_events(tool, events.NO_EVENTS)
        sys.monitoring.register_callback(tool, events.INSTRUCTION, None)
        sys.monitoring.free_tool_id(tool)
    return count


def asking(then: str) -> JsonObject:
    return {"kind": "skill", "uses": "ask@^1", "with": {}, "next": then}


def chain(step: Callable[[str], JsonObject], length: int) -> JsonObject:
    steps: JsonObject = {f"s{at}": step(f"s{at + 1}") for at in range(length)}
    steps[f"s{length}"] = DONE
    return {"input": {}, "output": {}, "start": "s0", "steps": steps}


def _collect(diagnostics: Iterable[object], into: list[object]) -> None:
    into.extend(diagnostics)


def costs(spec: JsonObject) -> tuple[dict[str, int], list[str]]:
    """Return the work of each rule of a graph, and the codes they report."""
    context = world({"p.yaml": process(spec), "s.yaml": ASK})
    codes: list[str] = []
    cost: dict[str, int] = {}
    for rule in discover():
        if rule.code in GRAPH:
            found: list[object] = []
            cost[rule.code] = work(partial(_collect, rule.check(context), found))
            codes += [rule.code] * len(found)
    return cost, codes


def grows_as_allowed(step: Callable[[str], JsonObject]) -> list[str]:
    """Check how the work of each rule grows with the chain; return the codes of the long one."""
    short, _ = costs(chain(step, SHORT))
    long, codes = costs(chain(step, LONG))
    growth = {code: long[code] / short[code] for code in GRAPH}
    over = {c: g for c, g in growth.items() if g >= (QUADRATIC if c in CALLS else LINEAR)}
    assert over == {}
    return codes


GRAPH = {f"PGV{n:03d}" for n in range(29, 37)}


def test_the_work_of_the_rules_of_a_graph_grows_with_its_steps() -> None:
    assert grows_as_allowed(asking) == []
    # Each branch step routes back to the first: one loop of every step, in which nothing waits.
    assert grows_as_allowed(lambda then: branch("s0", then, "${ true }")) == ["PGV034"]


def test_a_long_loop_without_an_end_is_reported_at_every_step() -> None:
    spec = chain(lambda then: asking("s0" if then == f"s{DEEP}" else then), DEEP)
    _, codes = costs(spec)
    assert codes == ["PGV032"] + ["PGV033"] * DEEP


def test_the_components_of_a_long_chain_and_of_loops_of_one() -> None:
    # The nodes are told apart by identity, as steps and manifests are: each is made once.
    nodes = [f"n{at}" for at in range(DEEP)]
    following = dict(zip(nodes, [*nodes[1:], nodes[0]], strict=True))
    assert components(nodes, lambda node: [following[node]]) == [nodes]
    assert components(nodes[:-1], lambda node: [following[node]]) == []
    loops: dict[str, list[str]] = {"a": ["a"], "b": ["c"], "c": [], "d": ["b", "d"]}
    assert components(list(loops), lambda node: loops[node]) == [["a"], ["d"]]


def test_the_graphs_of_each_process_are_its_own() -> None:
    loop: JsonObject = {"first": {**WAIT, "next": "first"}, "done": DONE}
    fine: JsonObject = {"first": {**WAIT, "next": "done"}, "done": DONE}

    def spec(steps: JsonObject) -> JsonObject:
        return {"input": {}, "output": {}, "start": "first", "steps": steps}

    for names in (("a", "b"), ("b", "a")):
        manifests = {
            f"{names[0]}.yaml": process(spec(loop), name="looping"),
            f"{names[1]}.yaml": process(spec(fine), name="ending"),
        }
        diagnostics = check(manifests, "PGV032", "PGV033")
        assert [(d.code, d.source) for d in diagnostics] == [
            ("PGV032", f"{names[0]}.yaml"),
            ("PGV033", f"{names[0]}.yaml"),
        ]


def test_the_work_of_the_facts_of_a_chain_grows_with_its_steps() -> None:
    # A step has a fact for every step before it, so the facts themselves are quadratic. They are
    # computed again only when a step before it changed. Computed in rounds instead, the facts
    # would move one step a round: as many rounds as steps, each over every step and every fact,
    # which is cubic.
    def facts_of(length: int) -> int:
        steps: JsonObject = {f"s{at}": asking(f"s{at + 1}") for at in range(length)}
        steps[f"s{length}"] = DONE
        graphs = Process.of({"input": {}, "output": {}, "start": "s0", "steps": steps})
        found: list[dict[Step, frozenset[Fact]]] = []
        cost = work(lambda: found.append(graphs.facts(graphs.graphs[0], frozenset())))
        every = [step for step in graphs.steps if step.id != f"s{length}"]
        assert found[0][graphs.steps[-1]] == frozenset((step, OUTPUT) for step in every)
        assert found[0][graphs.steps[0]] == frozenset()
        return cost

    assert facts_of(LONG) / facts_of(SHORT) < QUADRATIC


def test_the_facts_of_a_chain_written_backwards_are_found() -> None:
    # Taken in document order, each step comes before the step that leads to it, so each must be
    # computed again when the step before it changes, after it was computed once.
    steps: JsonObject = {"s3": DONE, "s2": asking("s3"), "s1": asking("s2"), "s0": asking("s1")}
    graphs = Process.of({"input": {}, "output": {}, "start": "s0", "steps": steps})
    facts = graphs.facts(graphs.graphs[0], frozenset())
    byname = {step.id: step for step in graphs.steps}
    assert facts[byname["s3"]] == frozenset((byname[n], OUTPUT) for n in ("s0", "s1", "s2"))
    assert facts[byname["s1"]] == frozenset({(byname["s0"], OUTPUT)})
