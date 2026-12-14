"""The rules of the type-check of every edge: PGV021 to PGV024."""

from decimal import Decimal

import pytest
from tests.unit.validator.test_scope import API, REG, TEXT, check, process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import OverLimit
from processgrid.core.validator.rules import edges
from processgrid.core.validator.values import record

ASK = skill("ask", record({"vialId": TEXT}), REG)
NUMBER: JsonObject = {"type": "number"}


def where(found: list[Diagnostic]) -> list[tuple[str, str, str | None]]:
    return [(d.code, d.pointer, d.source) for d in found]


def edge_only(found: list[tuple[str, str, str | None]]) -> list[tuple[str, str, str | None]]:
    """Keep the diagnostics of PGV021, whatever the rules of other sections report."""
    return [item for item in found if item[0] == "PGV021"]


def run(steps: JsonObject, **spec: JsonValue) -> list[tuple[str, str, str | None]]:
    body: JsonObject = {
        "input": record({"vialId": TEXT}),
        "output": REG,
        "start": "first",
        "steps": steps,
        **spec,
    }
    return where(check({"p.yaml": process(body), "s.yaml": ASK}))


DONE: JsonObject = {"kind": "end", "output": {"batchId": "b"}}


def test_the_with_of_a_step_meets_the_input_of_its_skill() -> None:
    good: JsonObject = {
        "kind": "skill",
        "uses": "ask@^1",
        "with": {"vialId": "${ input.vialId }"},
        "next": "done",
    }
    assert run({"first": good, "done": DONE}) == []
    wrong: JsonObject = {**good, "with": {"vialId": 3}}
    assert run({"first": wrong, "done": DONE}) == [("PGV021", "/spec/steps/first/with", "p.yaml")]
    left_out: JsonObject = {"kind": "skill", "uses": "ask@^1", "next": "done"}
    assert run({"first": left_out, "done": DONE}) == [("PGV021", "/spec/steps/first", "p.yaml")]
    missing: JsonObject = {**good, "uses": "missing@^1"}
    assert [c for c, *_ in run({"first": missing, "done": DONE})] == ["PGV015"]


def test_the_message_names_where_inclusion_fails() -> None:
    wrong: JsonObject = {"kind": "skill", "uses": "ask@^1", "with": {"vialId": 3}, "next": "done"}
    found = check(
        {
            "p.yaml": process(
                {
                    "input": {},
                    "output": REG,
                    "start": "first",
                    "steps": {"first": wrong, "done": DONE},
                }
            ),
            "s.yaml": ASK,
        }
    )
    assert len(found) == 1
    assert found[0].message.startswith("The value is not assignable to the input of 'ask@^1': at '")
    assert found[0].fix is not None
    assert found[0].fix.description.startswith("Change the value or the type so that ")


def test_the_output_of_an_end_meets_the_output_type_of_the_process() -> None:
    assert run({"first": {"kind": "end", "output": {"batchId": 1}}}) == [
        ("PGV021", "/spec/steps/first/output", "p.yaml")
    ]
    assert run({"first": {"kind": "end", "output": "${ input }"}}) == [
        ("PGV021", "/spec/steps/first/output", "p.yaml")
    ]
    assert run({"first": DONE}) == []


def test_the_end_of_a_sub_graph_gives_its_result_and_meets_no_output_type() -> None:
    body: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": 1}}}
    step: JsonObject = {
        "kind": "map",
        "items": "${ [1] }",
        "concurrency": 1,
        "body": body,
        "next": "done",
    }
    assert run({"first": step, "done": DONE}) == []


def test_assignments_and_the_initial_state_meet_the_state_type() -> None:
    state = record({"count": {"type": "integer", "minimum": 0}})
    bump: JsonObject = {"kind": "set", "assign": {"count": "${ state.count + 1 }"}, "next": "done"}
    assert run({"first": bump, "done": DONE}, state=state, initialState={"count": 0}) == [
        ("PGV021", "/spec/steps/first/assign/count", "p.yaml")
    ]
    fixed: JsonObject = {"kind": "set", "assign": {"count": 2, "other": 1}, "next": "done"}
    found = run({"first": fixed, "done": DONE}, state=state, initialState={"count": -1})
    assert edge_only(found) == [("PGV021", "/spec/initialState", "p.yaml")]


def test_the_answer_of_a_timeout_meets_the_form_type() -> None:
    def human(answer: JsonValue) -> JsonObject:
        return {
            "kind": "human",
            "title": "Confirm",
            "form": record({"ok": {"type": "boolean"}}),
            "assignees": ["user:avery"],
            "timeout": "1h",
            "onTimeout": {"action": "complete", "answer": answer},
            "next": "done",
        }

    assert run({"first": human({"ok": True}), "done": DONE}) == []
    assert run({"first": human({"ok": "yes"}), "done": DONE}) == [
        ("PGV021", "/spec/steps/first/onTimeout/answer", "p.yaml")
    ]
    fail: JsonObject = {**human({}), "onTimeout": {"action": "fail"}}
    assert run({"first": fail, "done": DONE}) == []


ERRORS: JsonObject = {
    "lost": {"description": "Lost.", "payload": record({"vialId": TEXT})},
    "gone": {"description": "Gone."},
}


def test_the_payload_of_a_failure_meets_the_payload_type_of_its_error() -> None:
    def end(fail: JsonObject) -> list[tuple[str, str, str | None]]:
        return run({"first": {"kind": "end", "fail": fail}}, errors=ERRORS)

    assert end({"error": "lost", "payload": {"vialId": "${ input.vialId }"}}) == []
    assert end({"error": "lost"}) == [("PGV021", "/spec/steps/first/fail", "p.yaml")]
    assert end({"error": "lost", "payload": {"vialId": 1}}) == [
        ("PGV021", "/spec/steps/first/fail", "p.yaml")
    ]
    assert end({"error": "gone"}) == []
    assert end({"error": "gone", "payload": {}}) == [("PGV021", "/spec/steps/first/fail", "p.yaml")]
    assert edge_only(end({"error": "other", "payload": 1})) == []


def test_the_failure_of_an_on_error_reads_the_failure_of_its_step() -> None:
    fails: JsonObject = {"error": "lost", "payload": {"vialId": "${ steps.first.error.type }"}}
    step: JsonObject = {
        "kind": "skill",
        "uses": "ask@^1",
        "with": {"vialId": "v"},
        "next": "done",
        "onError": fails,
    }
    assert run({"first": step, "done": DONE}, errors=ERRORS) == []
    wrong: JsonObject = {**step, "onError": {"error": "lost", "payload": {"vialId": 1}}}
    assert run({"first": wrong, "done": DONE}, errors=ERRORS) == [
        ("PGV021", "/spec/steps/first/onError", "p.yaml")
    ]


def test_an_unreachable_step_has_no_edges() -> None:
    spare: JsonObject = {"kind": "end", "output": {"batchId": 1}}
    assert edge_only(run({"first": DONE, "spare": spare})) == []


def _trigger(spec: JsonObject) -> JsonObject:
    return {
        "apiVersion": API,
        "kind": "Trigger",
        "metadata": {"name": "t"},
        "spec": {"target": {"process": "intake", "channel": "stable"}, **spec},
    }


def triggered(spec: JsonObject, **others: JsonValue) -> list[tuple[str, str, str | None]]:
    target = process(
        {
            "input": record({"vialId": TEXT}),
            "output": {},
            "start": "d",
            "steps": {"d": {"kind": "end", "output": {}}},
        }
    )
    return where(check({"t.yaml": _trigger(spec), "p.yaml": target, **others}))


def test_the_input_of_a_trigger_meets_the_input_of_its_process() -> None:
    event: JsonObject = {"type": "event", "topic": "lab.samples"}
    assert triggered({**event, "input": {"vialId": "${ trigger.id }"}}) == []
    assert triggered({**event, "input": {"vialId": 1}}) == [("PGV021", "/spec/input", "t.yaml")]
    assert triggered({**event, "payload": record({"vialId": TEXT})}) == []
    assert triggered({**event, "payload": REG}) == [("PGV021", "/spec", "t.yaml")]
    assert triggered(event) == [("PGV021", "/spec", "t.yaml")]
    every: JsonObject = {"type": "schedule", "schedule": {"type": "interval", "interval": "1m"}}
    assert triggered(every) == [("PGV021", "/spec", "t.yaml")]
    assert triggered({"type": "api", "mode": "sync"}) == []


def test_a_channel_trigger_passes_the_payload_of_its_context() -> None:
    def package(context: JsonObject) -> JsonObject:
        declaration: JsonObject = {
            "description": "A mention.",
            "config": record({}),
            "context": context,
        }
        return {
            "apiVersion": API,
            "kind": "Package",
            "metadata": {"name": "lab-chat", "version": "1.0.0"},
            "spec": {"triggerTypes": {"lab-chat/mention": declaration}},
        }

    spec: JsonObject = {"type": "channel", "channel": "lab-chat/mention", "config": {}}
    with_payload = package(record({"payload": record({"vialId": TEXT})}))
    assert triggered(spec, **{"lab.yaml": with_payload}) == []
    assert triggered(spec, **{"lab.yaml": package(record({"payload": REG}))}) == [
        ("PGV021", "/spec", "t.yaml")
    ]
    assert triggered(spec, **{"lab.yaml": package(record({}))}) == [("PGV021", "/spec", "t.yaml")]
    assert edge_only(triggered(spec)) == []


def test_the_source_of_a_condition_trigger_is_called_with_its_input() -> None:
    def poll(source: JsonObject) -> list[tuple[str, str, str | None]]:
        spec: JsonObject = {
            "type": "condition",
            "source": source,
            "interval": "1m",
            "condition": "${ trigger.value.batchId == 'b' }",
            "input": {"vialId": "${ trigger.value.batchId }"},
        }
        return triggered(spec, **{"s.yaml": ASK})

    assert poll({"uses": "ask@^1", "with": {"vialId": "v"}}) == []
    assert poll({"uses": "ask@^1"}) == [("PGV021", "/spec/source", "t.yaml")]
    assert poll({"uses": "ask@^1", "with": {"vialId": 2}}) == [
        ("PGV021", "/spec/source/with", "t.yaml")
    ]


def composite(result: str, *elements: JsonObject) -> JsonObject:
    return skill(
        "prepare",
        record({"vialId": TEXT}),
        REG,
        kind="composite",
        steps=list(elements),
        result=result,
    )


def test_the_elements_and_the_result_of_a_composite_skill() -> None:
    def run_skill(found: JsonObject) -> list[tuple[str, str, str | None]]:
        return where(check({"c.yaml": found, "s.yaml": ASK}))

    good = composite("${ steps.a.output }", {"id": "a", "uses": "ask@^1", "with": "${ input }"})
    assert run_skill(good) == []
    no_with = composite("${ steps.a.output }", {"id": "a", "uses": "ask@^1"})
    assert run_skill(no_with) == [("PGV021", "/spec/implementation/steps/0", "c.yaml")]
    wrong = composite("${ input }", {"id": "a", "uses": "ask@^1", "with": {"vialId": 1}})
    assert run_skill(wrong) == [
        ("PGV021", "/spec/implementation/result", "c.yaml"),
        ("PGV021", "/spec/implementation/steps/0/with", "c.yaml"),
    ]


def agent(guardrails: list[JsonValue], output: JsonValue = REG) -> JsonObject:
    return {
        "apiVersion": API,
        "kind": "Agent",
        "metadata": {"name": "reader", "version": "1.0.0"},
        "spec": {
            "description": "Reads.",
            "model": {"connection": "reader"},
            "instructions": "Read.",
            "input": record({"vialId": TEXT}),
            "output": output,
            "policy": {"maxTurns": 1, "guardrails": guardrails},
        },
    }


VERDICT = record({"pass": {"type": "boolean"}}, ["pass"])


def test_the_guardrails_of_an_agent_screen_its_values_and_give_verdicts() -> None:
    screen = skill("screen", record({"vialId": TEXT}), VERDICT)
    late = skill("late", REG, VERDICT)
    bad = skill("bad", None, REG)
    found = check(
        {
            "a.yaml": agent(
                [
                    {"uses": "screen@^1", "check": "input"},
                    {"uses": "late@^1", "check": "output"},
                    {"uses": "bad@^1", "check": "input"},
                    {"uses": "screen@^1", "check": "output"},
                ]
            ),
            "s.yaml": screen,
            "l.yaml": late,
            "b.yaml": bad,
        }
    )
    assert where(found) == [
        ("PGV021", "/spec/policy/guardrails/2/uses", "a.yaml"),
        ("PGV021", "/spec/policy/guardrails/2/uses", "a.yaml"),
        ("PGV021", "/spec/policy/guardrails/3/uses", "a.yaml"),
    ]


def suite(metric: str) -> JsonObject:
    return {
        "apiVersion": API,
        "kind": "EvalSuite",
        "metadata": {"name": "accuracy"},
        "spec": {
            "target": {"kind": "agent", "uses": "reader@^1"},
            "dataset": {"file": "readings.jsonl"},
            "judge": {"connection": "judge"},
            "metrics": {
                "plausible": {"class": "model-judged", "uses": metric, "threshold": Decimal("0.5")}
            },
        },
    }


def test_a_metric_takes_the_case_and_the_observation_and_gives_a_score() -> None:
    score = record({"score": {"type": "number", "minimum": 0, "maximum": 1}})
    judges: dict[str, JsonValue] = {
        "j.yaml": skill("judge", None, score),
        "k.yaml": skill("narrow", record({"case": {}}), score),
        "w.yaml": skill("wide", {}, REG),
        "a.yaml": agent([]),
    }
    pointer = "/spec/metrics/plausible/uses"
    assert where(check({**judges, "e.yaml": suite("wide@^1")})) == [("PGV021", pointer, "e.yaml")]
    assert where(check({**judges, "e.yaml": suite("narrow@^1")})) == [("PGV021", pointer, "e.yaml")]
    assert where(check({**judges, "e.yaml": suite("judge@^1")})) == [("PGV021", pointer, "e.yaml")]


def test_an_edge_the_engine_cannot_decide_is_reported_as_such(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def undecided(source: Type, target: Type) -> OverLimit:
        return OverLimit(f"too deep: {source.pointer} and {target.pointer}")

    monkeypatch.setattr(edges, "assignable", undecided)
    wrong: JsonObject = {"kind": "skill", "uses": "ask@^1", "with": {"vialId": "v"}, "next": "done"}
    found = check(
        {
            "p.yaml": process(
                {
                    "input": {},
                    "output": REG,
                    "start": "first",
                    "steps": {"first": wrong, "done": DONE},
                }
            ),
            "s.yaml": ASK,
        }
    )
    assert [(d.code, d.pointer) for d in found] == [
        ("PGV022", "/spec/steps/done/output"),
        ("PGV022", "/spec/steps/first/with"),
    ]
    assert found[0].message.startswith(
        "The engine could not decide whether the value is assignable"
    )


# --- PGV023 ----------------------------------------------------------------------------------


def test_an_expression_has_the_type_its_position_requires() -> None:
    def branch(when: str) -> list[tuple[str, str, str | None]]:
        route: JsonObject = {
            "kind": "branch",
            "cases": [{"when": when, "next": "done"}],
            "default": "done",
        }
        return run({"first": route, "done": DONE})

    assert branch("${ input.vialId == 'v' }") == []
    assert branch("${ size(input.vialId) }") == [
        ("PGV023", "/spec/steps/first/cases/0/when", "p.yaml")
    ]

    def mapped(items: str) -> list[tuple[str, str, str | None]]:
        body: JsonObject = {"start": "f", "steps": {"f": {"kind": "end", "output": {}}}}
        step: JsonObject = {
            "kind": "map",
            "items": items,
            "concurrency": 1,
            "body": body,
            "next": "done",
        }
        return run({"first": step, "done": DONE})

    assert mapped("${ [input.vialId] }") == []
    assert mapped("${ input.vialId }") == [("PGV023", "/spec/steps/first/items", "p.yaml")]


def test_a_wait_timestamp_is_a_timestamp_or_a_date_time_string() -> None:
    def wait(timestamp: str, kind: JsonObject = TEXT) -> list[tuple[str, str, str | None]]:
        step: JsonObject = {
            "kind": "wait",
            "until": {"type": "timestamp", "timestamp": timestamp},
            "next": "done",
        }
        return run({"first": step, "done": DONE}, input=record({"at": kind}))

    stamp: JsonObject = {"type": "string", "format": "date-time"}
    assert wait("${ input.at }", stamp) == []
    assert wait("${ timestamp(input.at) }") == []
    assert wait("2026-01-01T00:00:00Z") == []
    assert wait("${ input.at }") == [("PGV023", "/spec/steps/first/until/timestamp", "p.yaml")]
    assert wait("${ 1 }") == [("PGV023", "/spec/steps/first/until/timestamp", "p.yaml")]


def test_an_assignee_written_as_an_expression_is_a_string() -> None:
    def human(assignee: str) -> list[tuple[str, str, str | None]]:
        step: JsonObject = {
            "kind": "human",
            "title": "Confirm ${ input.vialId }",
            "form": record({}),
            "assignees": [assignee],
            "next": "done",
        }
        return run({"first": step, "done": DONE})

    assert human("${ input.vialId }") == []
    assert human("group:lab") == []
    assert human("${ size(input.vialId) }") == [
        ("PGV023", "/spec/steps/first/assignees/0", "p.yaml")
    ]
    found = check(
        {
            "p.yaml": process(
                {
                    "input": record({"vialId": TEXT}),
                    "output": REG,
                    "start": "first",
                    "steps": {
                        "first": {
                            "kind": "wait",
                            "until": {"type": "condition", "condition": "${ 1 }"},
                            "next": "done",
                        },
                        "done": DONE,
                    },
                }
            )
        }
    )
    assert [(d.code, d.message, d.fix.description if d.fix else None) for d in found] == [
        (
            "PGV023",
            "The expression has the type int, but bool is required here.",
            "Write an expression of type bool.",
        )
    ]
    assert found[0].span is not None
    assert (found[0].span.start, found[0].span.end) == (3, 4)


# --- PGV024 ----------------------------------------------------------------------------------


def test_outputs_of_a_sub_graph_that_form_no_union_are_warned_about() -> None:
    def body(**ends: JsonValue) -> JsonObject:
        names = list(ends)
        steps: JsonObject = {
            "route": {
                "kind": "branch",
                "cases": [{"when": "${ item }", "next": names[0]}],
                "default": names[1],
            }
        }
        steps.update({name: {"kind": "end", "output": value} for name, value in ends.items()})
        return {"start": "route", "steps": steps}

    def run_map(found: JsonObject) -> list[Diagnostic]:
        step: JsonObject = {
            "kind": "map",
            "items": "${ [true] }",
            "concurrency": 1,
            "body": found,
            "next": "done",
        }
        return check(
            {
                "p.yaml": process(
                    {
                        "input": {},
                        "output": REG,
                        "start": "first",
                        "steps": {"first": step, "done": DONE},
                    }
                )
            }
        )

    warned = run_map(body(a={"grams": 1}, b={"label": "x"}))
    assert [(d.code, d.severity, d.pointer) for d in warned] == [
        ("PGV024", "warning", "/spec/steps/first")
    ]
    assert warned[0].message.startswith("The end steps of /spec/steps/first/body give outputs")
    assert run_map(body(a={"k": "a"}, b={"k": "b"})) == []
    assert run_map(body(a={"k": 1}, b={"k": 1})) == []


def test_the_type_of_a_value_follows_its_lists_and_templates() -> None:
    tagger = skill("ask", record({"tags": {"type": "array", "items": TEXT}}), REG)

    def tag(value: JsonValue) -> list[tuple[str, str, str | None]]:
        step: JsonObject = {
            "kind": "skill",
            "uses": "ask@^1",
            "with": {"tags": value},
            "next": "done",
        }
        spec: JsonObject = {
            "input": record({"vialId": TEXT}),
            "output": REG,
            "start": "first",
            "steps": {"first": step, "done": DONE},
        }
        return where(check({"p.yaml": process(spec), "s.yaml": tagger}))

    assert tag(["${ input.vialId }", "V-${ input.vialId }", "plain"]) == []
    assert tag([]) == []
    assert tag([1]) == [("PGV021", "/spec/steps/first/with", "p.yaml")]
    assert [c for c, *_ in tag(["${ input.other }"])] == ["PGX202"]
