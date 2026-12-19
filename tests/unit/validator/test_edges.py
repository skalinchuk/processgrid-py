"""The rules of the type-check of every edge: PGV021 to PGV024."""

from collections.abc import Callable
from decimal import Decimal

import pytest
from tests.unit.validator.test_scope import API, REG, TEXT, check, process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import OverLimit
from processgrid.core.validator.checked import record
from processgrid.core.validator.rules import edges

ASK = skill("ask", record({"vialId": TEXT}), REG)
NUMBER: JsonObject = {"type": "number"}


SAID: list[tuple[str, str]] = []
"""The pointer and the target of every PGV021 that ``where`` saw, for the tests of messages."""


def where(found: list[Diagnostic]) -> list[tuple[str, str, str | None]]:
    for diagnostic in found:
        if diagnostic.code == "PGV021":
            target = diagnostic.message.removeprefix("The value is not assignable to ")
            SAID.append((diagnostic.pointer, target.split(": at '")[0]))
    return [(d.code, d.pointer, d.source) for d in found]


def said(test: Callable[[], None]) -> list[tuple[str, str]]:
    """Run ``test`` and return the pointers and targets of the PGV021 it saw."""
    SAID.clear()
    test()
    return list(SAID)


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


def test_an_assigned_value_may_be_absent_but_not_a_part_of_one() -> None:
    """An absent value assigns nothing; the type of the field that is read meets the state type."""
    state = record(
        {
            "note": {"type": "string"},
            "notes": {"type": "array", "items": TEXT},
            "size": {"type": "integer"},
        }
    )
    given = record({"note": {"type": "string"}, "size": {"type": "number"}}, [])

    def assign(name: str, value: JsonValue) -> list[tuple[str, str, str | None]]:
        step: JsonObject = {"kind": "set", "assign": {name: value}, "next": "done"}
        initial: JsonObject = {"note": "", "notes": [], "size": 0}
        steps: JsonObject = {"first": step, "done": DONE}
        return run(steps, input=given, state=state, initialState=initial)

    at = "/spec/steps/first/assign"
    assert assign("note", "${ input.note }") == []
    assert assign("size", "${ input.size }") == [("PGV021", f"{at}/size", "p.yaml")]
    assert assign("note", "n ${ input.note }") == [("PGX205", f"{at}/note", "p.yaml")]
    assert assign("size", "${ size(input.note) }") == [("PGX205", f"{at}/size", "p.yaml")]
    assert assign("notes", ["${ input.note }"]) == [("PGX205", f"{at}/notes/0", "p.yaml")]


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


def test_a_payload_of_an_error_type_without_a_payload_type_is_refused() -> None:
    body: JsonObject = {
        "input": {},
        "output": REG,
        "errors": ERRORS,
        "start": "first",
        "steps": {"first": {"kind": "end", "fail": {"error": "gone", "payload": {}}}},
    }
    found = check({"p.yaml": process(body)})
    assert [d.message for d in found] == [
        "The value is not assignable to the payload type of 'gone': at '' of the value and '' of"
        " the type, the error type 'gone' has no payload type, so a failure of it has no payload."
    ]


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


def triggered(
    spec: JsonObject, taken: JsonObject | None = None, **others: JsonValue
) -> list[tuple[str, str, str | None]]:
    target = process(
        {
            "input": record({"vialId": TEXT}) if taken is None else taken,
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
    # The trigger stands outside the package that declares its type: only the edge counts here.
    assert edge_only(triggered(spec, **{"processgrid.yaml": with_payload})) == []
    assert edge_only(
        triggered(spec, **{"processgrid.yaml": package(record({"payload": REG}))})
    ) == [("PGV021", "/spec", "t.yaml")]
    assert edge_only(triggered(spec, **{"processgrid.yaml": package(record({}))})) == [
        ("PGV021", "/spec", "t.yaml")
    ]
    # Without a payload the input is an empty object, which a process that needs nothing takes.
    without = {"processgrid.yaml": package(record({}))}
    assert edge_only(triggered(spec, record({}), **without)) == []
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


def metric(given: JsonValue, returned: JsonValue, expected: bool = False) -> JsonObject:
    """Return the input type of a metric for a target with these types."""
    case = record({"id": TEXT, "input": given, "expected": returned, "metadata": {}}, ["id"])
    observation: JsonObject = {
        "type": "object",
        "properties": {"output": returned},
        "required": ["output"] if expected else [],
        "additionalProperties": True,
    }
    return record({"case": case, "observation": observation})


@pytest.mark.parametrize(
    ("given", "returned", "required", "fits"),
    [
        (record({"vialId": TEXT}), REG, False, True),
        (record({"vialId": {"type": "integer"}}), REG, False, False),
        (record({"vialId": TEXT}), record({"other": TEXT}), False, False),
        (record({"vialId": TEXT}), REG, True, False),
    ],
)
def test_a_metric_takes_the_types_of_the_target(
    given: JsonValue, returned: JsonValue, *, required: bool, fits: bool
) -> None:
    """A run can fail, so its output is optional to a metric."""
    score = record({"score": {"type": "number", "minimum": 0, "maximum": 1}})
    found = check(
        {
            "e.yaml": suite("judge@^1"),
            "j.yaml": skill("judge", metric(given, returned, required), score),
            "a.yaml": agent([]),
        }
    )
    pointer = "/spec/metrics/plausible/uses"
    assert where(found) == ([] if fits else [("PGV021", pointer, "e.yaml")])


def test_a_metric_takes_the_other_members_of_a_case_as_the_specification_types_them() -> None:
    """Only the input and the outputs have the types of the target: an identifier is a text."""
    score = record({"score": {"type": "number", "minimum": 0, "maximum": 1}})
    case = record({"id": {"type": "integer"}, "input": {}, "expected": {}, "metadata": {}}, ["id"])
    files: dict[str, JsonValue] = {
        "e.yaml": suite("judge@^1"),
        "j.yaml": skill("judge", record({"case": case, "observation": {}}), score),
        "a.yaml": agent([]),
    }
    assert where(check(files)) == [("PGV021", "/spec/metrics/plausible/uses", "e.yaml")]


def test_a_metric_of_a_target_that_gives_no_types_is_checked_for_its_score_only() -> None:
    files: dict[str, JsonValue] = {
        "e.yaml": suite("wide@^1"),
        "w.yaml": skill("wide", record({"case": {}}), REG),
    }
    assert where(check(files)) == [
        ("PGV021", "/spec/metrics/plausible/uses", "e.yaml"),
        ("PGV015", "/spec/target/uses", "e.yaml"),
    ]


@pytest.mark.parametrize("member", ["input", "output"])
def test_a_metric_of_a_target_with_one_unusable_type_is_checked_for_its_score_only(
    member: str,
) -> None:
    target = agent([])
    spec = target["spec"]
    assert isinstance(spec, dict)
    spec[member] = {"$ref": "#/$defs/none"}
    files: dict[str, JsonValue] = {
        "e.yaml": suite("wide@^1"),
        "w.yaml": skill("wide", record({"case": {}}), REG),
        "a.yaml": target,
    }
    assert where(check(files)) == [
        ("PGV006", f"/spec/{member}/$ref", "a.yaml"),
        ("PGV021", "/spec/metrics/plausible/uses", "e.yaml"),
    ]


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


def test_a_text_has_a_type_that_a_template_can_embed() -> None:
    nullable: JsonObject = {"type": ["string", "null"]}
    given = record(
        {
            "name": TEXT,
            "level": {"type": "string", "enum": ["low", "high"]},
            "count": {"type": "integer"},
            "grams": NUMBER,
            "urgent": {"type": "boolean"},
            "tags": {"type": "array", "items": TEXT},
            "place": record({"shelf": TEXT}),
            "note": nullable,
            "at": {"type": "string", "format": "date-time"},
        }
    )

    def texts(text: str) -> list[tuple[str, str]]:
        """Return what is reported with ``text`` at every place of a text."""
        failure: JsonObject = {"error": "lost", "message": text}
        task: JsonObject = {
            "kind": "human",
            "title": text,
            "instructions": text,
            "form": record({}),
            "assignees": ["group:lab"],
            "onError": failure,
            "next": "done",
        }
        steps: JsonObject = {
            "first": {
                "kind": "branch",
                "cases": [{"when": "${ input.urgent }", "next": "ask"}],
                "default": "stop",
            },
            "ask": task,
            "stop": {"kind": "end", "fail": failure},
            "done": DONE,
        }
        found = run(steps, input=given, errors={"lost": {"description": "Lost."}})
        return [(code, pointer.removeprefix("/spec/steps/")) for code, pointer, _ in found]

    for name in ("name", "level", "count", "grams", "urgent"):
        assert texts(f"${{ input.{name} }}") == []
    everywhere = {"ask/title", "ask/instructions", "ask/onError/message", "stop/fail/message"}
    for wrong in (
        "input.tags",
        "input.place",
        "input.note",
        "null",
        "timestamp(input.at)",
        "duration('1s')",
    ):
        found = texts(f"${{ {wrong} }}")
        assert sorted(found) == sorted(("PGV023", at) for at in everywhere), wrong


def test_the_message_of_a_text_of_another_type_names_those_it_may_have() -> None:
    failure: JsonObject = {"error": "lost", "message": "${ [input.vialId] }"}
    body: JsonObject = {
        "input": record({"vialId": TEXT}),
        "output": REG,
        "errors": {"lost": {"description": "Lost."}},
        "start": "first",
        "steps": {"first": {"kind": "end", "fail": failure}},
    }
    found = [d for d in check({"p.yaml": process(body)}) if d.code == "PGV023"]
    assert [(d.message, d.fix.description if d.fix else None) for d in found] == [
        (
            "The expression has the type list(string), but string, int, double or bool is required"
            " here.",
            "Write an expression of type string, int, double or bool.",
        )
    ]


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


def test_the_message_names_the_target_of_each_edge() -> None:
    assert said(test_the_with_of_a_step_meets_the_input_of_its_skill) == [
        ("/spec/steps/first/with", "the input of 'ask@^1'"),
        ("/spec/steps/first", "the input of 'ask@^1'"),
    ]
    assert said(test_the_output_of_an_end_meets_the_output_type_of_the_process) == [
        ("/spec/steps/first/output", "the output type of the process"),
        ("/spec/steps/first/output", "the output type of the process"),
    ]
    assert said(test_assignments_and_the_initial_state_meet_the_state_type) == [
        ("/spec/steps/first/assign/count", "the state field 'count'"),
        ("/spec/initialState", "the state type"),
    ]
    assert said(test_the_answer_of_a_timeout_meets_the_form_type) == [
        ("/spec/steps/first/onTimeout/answer", "the form type of the step")
    ]
    payload = "the payload type of 'lost'"
    assert said(test_the_payload_of_a_failure_meets_the_payload_type_of_its_error) == [
        ("/spec/steps/first/fail", payload),
        ("/spec/steps/first/fail", payload),
        ("/spec/steps/first/fail", "the payload type of 'gone'"),
    ]
    assert said(test_the_failure_of_an_on_error_reads_the_failure_of_its_step) == [
        ("/spec/steps/first/onError", payload)
    ]
    process_input = "the input type of 'intake' 1.0.0"
    assert said(test_the_input_of_a_trigger_meets_the_input_of_its_process) == [
        ("/spec/input", process_input),
        ("/spec", process_input),
        ("/spec", process_input),
        ("/spec", process_input),
    ]
    assert said(test_the_source_of_a_condition_trigger_is_called_with_its_input) == [
        ("/spec/source", "the input of the source"),
        ("/spec/source/with", "the input of the source"),
    ]
    assert said(test_the_elements_and_the_result_of_a_composite_skill) == [
        ("/spec/implementation/steps/0", "the input of 'ask@^1'"),
        ("/spec/implementation/result", "the output type of the skill"),
        ("/spec/implementation/steps/0/with", "the input of 'ask@^1'"),
    ]
    assert said(test_the_guardrails_of_an_agent_screen_its_values_and_give_verdicts) == [
        ("/spec/policy/guardrails/2/uses", "the input of the guardrail 'bad@^1'"),
        ("/spec/policy/guardrails/2/uses", "the verdict type"),
        ("/spec/policy/guardrails/3/uses", "the input of the guardrail 'screen@^1'"),
    ]
    assert said(test_a_metric_takes_the_case_and_the_observation_and_gives_a_score) == [
        ("/spec/metrics/plausible/uses", "a score"),
        ("/spec/metrics/plausible/uses", "the metric's input"),
        ("/spec/metrics/plausible/uses", "the metric's input"),
    ]


def test_the_with_of_agent_and_subprocess_steps() -> None:
    reader: JsonObject = {
        "apiVersion": API,
        "kind": "Agent",
        "metadata": {"name": "reader", "version": "1.0.0"},
        "spec": {
            "description": "Reads.",
            "model": {"connection": "reader"},
            "instructions": "Read.",
            "input": record({"vialId": TEXT}),
            "output": REG,
            "policy": {"maxTurns": 1},
        },
    }
    child = process(
        {"input": record({"vialId": TEXT}), "output": REG, "start": "d", "steps": {"d": DONE}},
        name="child",
    )
    for kind, uses in (("agent", "reader@^1"), ("subprocess", "child@^1")):
        step: JsonObject = {"kind": kind, "uses": uses, "with": {"vialId": 1}, "next": "done"}
        body: JsonObject = {
            "input": {},
            "output": REG,
            "start": "first",
            "steps": {"first": step, "done": DONE},
        }
        found = check({"p.yaml": process(body), "a.yaml": reader, "c.yaml": child})
        assert where(found) == [("PGV021", "/spec/steps/first/with", "p.yaml")], kind


def test_a_timeout_that_completes_without_an_answer_meets_nothing() -> None:
    human: JsonObject = {
        "kind": "human",
        "title": "Confirm",
        "form": record({"ok": {"type": "boolean"}}),
        "assignees": ["user:avery"],
        "timeout": "1h",
        "onTimeout": {"action": "complete"},
        "next": "done",
    }
    assert edge_only(run({"first": human, "done": DONE})) == []


def test_a_failure_without_a_payload_meets_its_payload_type_as_an_empty_object() -> None:
    errors: JsonObject = {
        "lost": {
            "description": "Lost.",
            "payload": {"type": "object", "additionalProperties": False},
        }
    }
    assert run({"first": {"kind": "end", "fail": {"error": "lost"}}}, errors=errors) == []


def test_webhook_and_manual_triggers() -> None:
    hook: JsonObject = {
        "type": "webhook",
        "signature": {"scheme": "none"},
        "payload": record({"vialId": TEXT}),
    }
    assert triggered(hook) == []
    assert triggered({**hook, "payload": REG}) == [("PGV021", "/spec", "t.yaml")]
    assert triggered({"type": "manual"}) == []


def test_a_metric_that_names_no_skill_is_not_checked() -> None:
    assert where(check({"e.yaml": suite("missing@^1"), "a.yaml": agent([])})) == [
        ("PGV015", "/spec/metrics/plausible/uses", "e.yaml")
    ]


def test_a_type_that_refers_to_a_file_gives_no_edge() -> None:
    elsewhere = skill("ask", {"$ref": "vial.schema.json"}, REG)
    step: JsonObject = {"kind": "skill", "uses": "ask@^1", "with": {"vialId": 1}, "next": "done"}
    body: JsonObject = {
        "input": {},
        "output": REG,
        "start": "first",
        "steps": {"first": step, "done": DONE},
    }
    assert check({"p.yaml": process(body), "s.yaml": elsewhere}) == []


def test_an_edge_without_a_type_does_not_end_the_check_of_the_others() -> None:
    untyped: JsonObject = {
        "kind": "skill",
        "uses": "ask@^1",
        "with": {"vialId": "${ nowhere }"},
        "next": "second",
    }
    wrong: JsonObject = {"kind": "skill", "uses": "ask@^1", "with": {"vialId": 1}, "next": "done"}
    found = run({"first": untyped, "second": wrong, "done": DONE})
    assert found == [
        ("PGX201", "/spec/steps/first/with/vialId", "p.yaml"),
        ("PGV021", "/spec/steps/second/with", "p.yaml"),
    ]


def test_a_trigger_without_a_payload_passes_the_empty_object() -> None:
    target = process(
        {
            "input": {"type": "object", "additionalProperties": False},
            "output": {},
            "start": "d",
            "steps": {"d": DONE},
        }
    )
    every: JsonObject = {"type": "schedule", "schedule": {"type": "interval", "interval": "1m"}}
    assert where(check({"t.yaml": _trigger(every), "p.yaml": target})) == []
    declaration: JsonObject = {
        "description": "A mention.",
        "config": record({}),
        "context": record({}),
    }
    lab: JsonObject = {
        "apiVersion": API,
        "kind": "Package",
        "metadata": {"name": "lab-chat", "version": "1.0.0"},
        "spec": {"triggerTypes": {"lab-chat/mention": declaration}},
    }
    mention: JsonObject = {"type": "channel", "channel": "lab-chat/mention", "config": {}}
    found = check({"t.yaml": _trigger(mention), "p.yaml": target, "lab.yaml": lab})
    assert edge_only(where(found)) == []


def test_the_type_of_a_member_value_by_its_kind() -> None:
    def call(value: JsonValue, wanted: JsonObject) -> list[tuple[str, str, str | None]]:
        target = skill("ask", record({"x": wanted}), REG)
        step: JsonObject = {"kind": "skill", "uses": "ask@^1", "with": {"x": value}, "next": "done"}
        body: JsonObject = {
            "input": record({"vialId": TEXT}),
            "output": REG,
            "start": "first",
            "steps": {"first": step, "done": DONE},
        }
        return where(check({"p.yaml": process(body), "s.yaml": target}))

    assert call({"a": 1}, record({"a": {"type": "integer"}})) == []
    assert call("V-${ input.vialId }", TEXT) == []
    assert call(["a"], {"type": "array", "items": TEXT, "minItems": 1}) == []
