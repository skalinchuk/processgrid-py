"""Scope introspection: the variables of every place that holds expressions, and their types."""

from collections.abc import Mapping

import pytest

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.documents import Parsed
from processgrid.core.schema.types import Type
from processgrid.core.validator import Document, World, validate
from processgrid.core.validator.checked import ANYTHING, record
from processgrid.core.validator.context import Context
from processgrid.core.validator.engine import accept
from processgrid.core.validator.graphs import as_object
from processgrid.core.validator.registry import discover
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.scope import (
    element_variables,
    input_variables,
    places,
    process_scope,
    scope_at,
    trigger_context,
    trigger_variables,
)

SCHEMAS = _spec.schema_set()
API = "processgrid/v1alpha1"
TEXT: JsonObject = {"type": "string"}


def world(manifests: Mapping[str, JsonValue]) -> Context:
    documents = tuple(Document(name, Parsed(value)) for name, value in manifests.items())
    context, rejected = accept(World(documents), SCHEMAS)
    assert rejected == [], rejected
    return context


def check(manifests: Mapping[str, JsonValue], *codes: str) -> list[Diagnostic]:
    """Return the diagnostics of ``manifests``: of every rule, or only of the rules of ``codes``."""
    documents = tuple(Document(name, Parsed(value)) for name, value in manifests.items())
    rules = [r for r in discover() if r.code in codes] if codes else None
    return validate(World(documents), SCHEMAS, rules)


def at(value: JsonValue, *path: str) -> JsonValue:
    """Return the member of ``value`` at the names ``path``, one object after another."""
    for name in path:
        value = as_object(value)[name]
    return value


def manifest(context: Context, source: str) -> Manifest:
    return next(m for m in context.manifests if m.source == source)


def skill(
    name: str, input_type: JsonValue, output: JsonValue, **implementation: JsonValue
) -> JsonObject:
    spec: JsonObject = {
        "description": "Does one thing.",
        "output": output,
        "effects": ["model.invoke"],
        "connections": {"analyser": "model-provider"},
        "implementation": implementation
        or {"kind": "prompt", "model": {"connection": "analyser"}, "template": "Do it."},
    }
    if input_type is not None:
        spec["input"] = input_type
    return {
        "apiVersion": API,
        "kind": "Skill",
        "metadata": {"name": name, "version": "1.0.0"},
        "spec": spec,
    }


def process(spec: JsonObject, name: str = "intake") -> JsonObject:
    return {
        "apiVersion": API,
        "kind": "Process",
        "metadata": {"name": name, "version": "1.0.0"},
        "spec": spec,
    }


# --- the worked example of the specification -------------------------------------------------

SAMPLE: JsonObject = {"type": "string", "pattern": "^S-[0-9]{6}$"}
INPUT: JsonObject = {
    "type": "object",
    "properties": {"sampleIds": {"type": "array", "items": SAMPLE}},
    "required": ["sampleIds"],
    "additionalProperties": False,
}
STATE: JsonObject = {
    "type": "object",
    "properties": {"rechecks": {"type": "integer", "minimum": 0}},
    "required": ["rechecks"],
    "additionalProperties": False,
}
REG: JsonObject = record({"batchId": TEXT})
WEIGHED: JsonObject = record({"grams": {"type": "number"}})
CONFIRMED: JsonObject = record({"confirmed": {"type": "boolean"}})

BATCH_INTAKE: JsonObject = process(
    {
        "input": INPUT,
        "output": record({"accepted": {"type": "boolean"}, "batchId": TEXT}),
        "state": STATE,
        "initialState": {"rechecks": 0},
        "errors": {"intake-failed": {"description": "The batch could not be registered."}},
        "start": "register",
        "steps": {
            "register": {
                "kind": "skill",
                "uses": "register-batch@^1.0",
                "with": {"sampleIds": "${ input.sampleIds }"},
                "next": "weighAll",
                "onError": "reportFault",
            },
            "weighAll": {
                "kind": "map",
                "items": "${ input.sampleIds }",
                "as": "sampleId",
                "concurrency": 4,
                "body": {
                    "start": "weigh",
                    "steps": {
                        "weigh": {
                            "kind": "skill",
                            "uses": "weigh-sample@^1.2",
                            "with": {"sampleId": "${ sampleId }"},
                            "next": "weighed",
                        },
                        "weighed": {"kind": "end", "output": "${ steps.weigh.output }"},
                    },
                },
                "next": "review",
            },
            "review": {
                "kind": "branch",
                "cases": [
                    {"when": "${ steps.weighAll.output.all(w, w.grams > 0.5) }", "next": "accept"}
                ],
                "default": "recheck",
            },
            "recheck": {
                "kind": "human",
                "title": "Recheck batch ${ steps.register.output.batchId }",
                "form": CONFIRMED,
                "assignees": ["group:lab-technicians"],
                "next": "accept",
            },
            "accept": {
                "kind": "end",
                "output": {"accepted": True, "batchId": "${ steps.register.output.batchId }"},
            },
            "reportFault": {
                "kind": "end",
                "fail": {
                    "error": "intake-failed",
                    "message": "Registration failed with ${ steps.register.error.type }.",
                },
            },
        },
    },
    name="batch-intake",
)

LABORATORY: dict[str, JsonValue] = {
    "processes/batch-intake.yaml": BATCH_INTAKE,
    "skills/register-batch.yaml": skill(
        "register-batch", record({"sampleIds": {"type": "array", "items": TEXT}}), REG
    ),
    "skills/weigh-sample.yaml": {
        **skill("weigh-sample", record({"sampleId": TEXT}), WEIGHED),
        "metadata": {"name": "weigh-sample", "version": "1.2.0"},
    },
}


def steps_of(**entries: JsonValue) -> JsonValue:
    return record(dict(entries))


def test_the_worked_example_is_valid() -> None:
    assert check(LABORATORY) == []


def test_the_worked_example_gives_the_scope_of_every_step() -> None:
    context = world(LABORATORY)
    intake = manifest(context, "processes/batch-intake.yaml")
    after_review = steps_of(
        register=record({"output": REG}),
        weighAll=record({"output": {"type": "array", "items": WEIGHED}}),
    )
    in_body = steps_of(register=record({"output": REG}))
    expected: dict[str, dict[str, JsonValue]] = {
        "register": {"input": INPUT, "state": STATE, "steps": steps_of()},
        "weighAll": {"input": INPUT, "state": STATE, "steps": in_body},
        "weigh": {"input": INPUT, "state": STATE, "sampleId": SAMPLE, "steps": in_body},
        "weighed": {
            "input": INPUT,
            "state": STATE,
            "sampleId": SAMPLE,
            "steps": steps_of(register=record({"output": REG}), weigh=record({"output": WEIGHED})),
        },
        "review": {"input": INPUT, "state": STATE, "steps": after_review},
        "recheck": {"input": INPUT, "state": STATE, "steps": after_review},
        "accept": {"input": INPUT, "state": STATE, "steps": after_review},
    }
    for step, variables in expected.items():
        assert scope_at(context, intake, step) == variables, step


def test_the_failure_of_a_step_has_the_type_of_a_typed_error() -> None:
    context = world(LABORATORY)
    intake = manifest(context, "processes/batch-intake.yaml")
    found = scope_at(context, intake, "reportFault")
    assert found is not None
    assert set(found) == {"input", "state", "steps"}
    steps = Type(found["steps"])
    assert steps.child("required").schema == ["register"]
    error = steps.child("properties", "register", "properties", "error").follow().schema
    assert isinstance(error, dict)
    assert error["required"] == ["type"]
    assert set(as_object(error["properties"])) == {"type", "message", "payload"}
    kind = steps.child("properties", "register", "properties", "error", "properties", "type")
    assert str(at(kind.follow().schema, "pattern")).startswith("^(?:[a-z]")


def test_an_unknown_or_unreachable_step_has_no_scope() -> None:
    spec = BATCH_INTAKE["spec"]
    assert isinstance(spec, dict)
    steps = dict(as_object(spec["steps"]))
    steps["spare"] = {"kind": "end", "output": {"accepted": False, "batchId": "none"}}
    context = world(
        {**LABORATORY, "processes/batch-intake.yaml": process({**spec, "steps": steps})}
    )
    intake = manifest(context, "processes/batch-intake.yaml")
    assert scope_at(context, intake, "spare") is None
    assert scope_at(context, intake, "nowhere") is None


def test_the_expressions_of_the_example_are_checked_in_their_scope() -> None:
    body = "/spec/steps/weighAll/body/steps"
    for text, pointer, code in (
        ("${ steps.recheck.output.confirmed }", "/spec/steps/accept/output/batchId", "PGV025"),
        ("${ steps.register.output.batchId }", "/spec/steps/reportFault/fail/message", "PGV025"),
        ("${ sampleId }", "/spec/steps/weighAll/items", "PGX201"),
        ("${ steps.weighAll.output }", f"{body}/weigh/with/sampleId", "PGV025"),
    ):
        changed = _replace(BATCH_INTAKE, pointer, text)
        found = check({**LABORATORY, "processes/batch-intake.yaml": changed})
        assert [(d.code, d.pointer) for d in found if d.severity == "error"] == [(code, pointer)], (
            text
        )


def _replace(value: JsonValue, pointer: str, text: str) -> JsonValue:
    tokens = pointer.strip("/").split("/")
    if not tokens or tokens == [""]:
        return text
    head, rest = tokens[0], "/" + "/".join(tokens[1:])
    assert isinstance(value, dict)
    return {**value, head: _replace(value[head], rest, text) if len(tokens) > 1 else text}


# --- the facts at a step ---------------------------------------------------------------------


def _routes(**steps: JsonValue) -> JsonObject:
    return process(
        {
            "input": record({"urgent": {"type": "boolean"}}),
            "output": {},
            "start": "first",
            "steps": steps,
        }
    )


def _facts(spec: JsonObject, at: str) -> JsonValue:
    context = world({"processes/intake.yaml": spec, "skills/ask.yaml": skill("ask", None, REG)})
    found = scope_at(context, manifest(context, "processes/intake.yaml"), at)
    assert found is not None
    return found["steps"]


ASK: JsonObject = {"kind": "skill", "uses": "ask@^1"}
END: JsonObject = {"kind": "end", "output": {}}


def test_a_set_or_a_branch_leaves_nothing_and_a_wait_its_output() -> None:
    spec = _routes(
        first={**ASK, "next": "pause"},
        pause={"kind": "wait", "until": {"type": "duration", "duration": "1m"}, "next": "route"},
        route={
            "kind": "branch",
            "cases": [{"when": "${ input.urgent }", "next": "done"}],
            "default": "done",
        },
        done=END,
    )
    closed: JsonObject = {"type": "object", "additionalProperties": False}
    assert _facts(spec, "done") == steps_of(
        first=record({"output": REG}), pause=record({"output": closed})
    )


def test_a_fact_is_kept_only_when_every_path_holds_it() -> None:
    spec = _routes(
        first={**ASK, "next": "second", "onError": "second"},
        second={**ASK, "next": "done"},
        done=END,
    )
    assert _facts(spec, "second") == steps_of()
    assert _facts(spec, "done") == steps_of(second=record({"output": REG}))


def test_a_loop_keeps_what_holds_on_every_visit() -> None:
    spec = _routes(
        first={**ASK, "next": "again"},
        again={**ASK, "next": "route"},
        route={
            "kind": "branch",
            "cases": [{"when": "${ input.urgent }", "next": "again"}],
            "default": "done",
        },
        done=END,
    )
    assert _facts(spec, "again") == steps_of(first=record({"output": REG}))
    assert _facts(spec, "done") == steps_of(
        again=record({"output": REG}), first=record({"output": REG})
    )


def test_a_step_reached_through_its_handler_holds_the_failure() -> None:
    spec = _routes(first={**ASK, "next": "done", "onError": "handle"}, handle=END, done=END)
    found = _facts(spec, "handle")
    assert isinstance(found, dict)
    assert list(as_object(at(found, "properties"))) == ["first"]
    assert list(as_object(at(found, "properties", "first", "properties"))) == ["error"]


# --- the output type of a step ---------------------------------------------------------------


def _output_of(step: JsonObject, *extra: tuple[str, JsonValue]) -> JsonValue:
    spec = _routes(
        first={**step, "next": "done"}, done={"kind": "end", "output": "${ steps.first.output }"}
    )
    context = world(
        {"processes/intake.yaml": spec, "skills/ask.yaml": skill("ask", None, REG), **dict(extra)}
    )
    found = scope_at(context, manifest(context, "processes/intake.yaml"), "done")
    assert found is not None
    steps = found["steps"]
    assert isinstance(steps, dict)
    return at(steps, "properties", "first", "properties", "output")


def test_the_output_type_of_each_kind_of_step() -> None:
    signal: JsonObject = {"kind": "wait", "until": {"type": "signal", "signal": "go"}}
    payload: JsonObject = {
        "kind": "wait",
        "until": {"type": "signal", "signal": "go", "payload": REG},
    }
    human: JsonObject = {
        "kind": "human",
        "title": "Look",
        "form": CONFIRMED,
        "assignees": ["user:avery"],
    }
    assert _output_of(ASK) == REG
    assert _output_of(signal) == {}
    assert _output_of(payload) == REG
    assert _output_of(human) == CONFIRMED


def test_a_subprocess_gives_the_output_of_its_process_or_the_run_identifier() -> None:
    child = process(
        {
            "input": {},
            "output": REG,
            "start": "done",
            "steps": {"done": {"kind": "end", "output": {"batchId": "b"}}},
        },
        name="child",
    )
    call: JsonObject = {"kind": "subprocess", "uses": "child@^1"}
    assert _output_of(call, ("processes/child.yaml", child)) == REG
    detached = _output_of({**call, "mode": "detached"}, ("processes/child.yaml", child))
    assert isinstance(detached, dict)
    assert detached["required"] == ["runId"]
    assert at(Type(detached, "/properties/runId").follow().schema, "maxLength") == 128


def _branches(join: str | None = None, **ends: JsonValue) -> JsonObject:
    step: JsonObject = {
        "kind": "parallel",
        "branches": {
            name: {"start": "fin", "steps": {"fin": {"kind": "end", "output": value}}}
            for name, value in ends.items()
        },
    }
    if join is not None:
        step["join"] = join
    return step


def test_a_parallel_step_gives_the_results_of_its_branches() -> None:
    joined = _output_of(_branches(left={"a": 1}, right="text"))
    assert joined == record({"left": record({"a": {"const": 1}}), "right": {"const": "text"}})
    first = _output_of(_branches("first", left=True, right=False))
    assert first == {
        "anyOf": [
            record({"branch": {"const": "left"}, "output": {"const": True}}),
            record({"branch": {"const": "right"}, "output": {"const": False}}),
        ]
    }


def test_the_result_of_a_sub_graph_is_the_union_of_its_distinct_outputs() -> None:
    body: JsonObject = {
        "start": "route",
        "steps": {
            "route": {
                "kind": "branch",
                "cases": [{"when": "${ item }", "next": "yes"}],
                "default": "no",
            },
            "yes": {"kind": "end", "output": {"kind": "yes"}},
            "no": {"kind": "end", "output": {"kind": "no"}},
            "again": {"kind": "end", "output": {"kind": "yes"}},
        },
    }
    step: JsonObject = {
        "kind": "map",
        "items": "${ [true, false] }",
        "concurrency": 1,
        "body": body,
    }
    found = _output_of(step)
    assert found == {
        "type": "array",
        "items": {"anyOf": [record({"kind": {"const": "no"}}), record({"kind": {"const": "yes"}})]},
    }


def test_a_sub_graph_without_an_output_has_the_unconstrained_result() -> None:
    errors: JsonObject = {"lost": {"description": "Lost."}}
    body: JsonObject = {
        "start": "fin",
        "steps": {"fin": {"kind": "end", "fail": {"error": "lost"}}},
    }
    spec = _routes(
        first={"kind": "map", "items": "${ [1] }", "concurrency": 1, "body": body, "next": "done"},
        done={"kind": "end", "output": "${ steps.first.output }"},
    )
    spec["spec"] = {**as_object(spec["spec"]), "errors": errors}
    found = _facts(spec, "done")
    assert found == steps_of(first=record({"output": {"type": "array", "items": {}}}))


def test_an_output_without_a_usable_type_marks_the_step_unknown() -> None:
    spec = _routes(
        first={"kind": "skill", "uses": "missing@^1", "next": "done"},
        done={"kind": "end", "output": "${ steps.first.output.anything }"},
    )
    context = world({"processes/intake.yaml": spec})
    intake = manifest(context, "processes/intake.yaml")
    done = next(s for s in process_scope(context, intake).process.steps if s.id == "done")
    variables = process_scope(context, intake).variables(done)
    assert variables is not None
    assert variables.unknown == {"steps.first"}
    assert scope_at(context, intake, "done") == {
        "input": record({"urgent": {"type": "boolean"}}),
        "steps": steps_of(first=record({"output": {}})),
    }


def test_the_item_of_a_map_takes_the_items_of_its_list() -> None:
    def item(items: str) -> JsonValue:
        body: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": {}}}}
        spec = _routes(
            first={"kind": "map", "items": items, "concurrency": 1, "body": body, "next": "done"},
            done=END,
        )
        context = world({"processes/intake.yaml": spec})
        found = scope_at(context, manifest(context, "processes/intake.yaml"), "fin")
        assert found is not None
        return found.get("item", "none")

    assert item("${ [1, 2] }") == {"type": "integer"}
    assert item("${ [] }") == {}
    assert item("${ input.urgent }") == {}
    assert item("${ input.missing }") == {}


# --- other positions -------------------------------------------------------------------------


def test_initial_state_reads_the_input_only() -> None:
    context = world(LABORATORY)
    intake = manifest(context, "processes/batch-intake.yaml")
    assert process_scope(context, intake).initial().schemas() == {"input": INPUT}


def test_a_rejected_type_leaves_its_variable_unknown() -> None:
    spec = process(
        {
            "input": {"type": "string", "minLength": 3, "maxLength": 1},
            "output": {},
            "state": {"type": "string", "minLength": 3, "maxLength": 1},
            "initialState": "${ input }",
            "start": "done",
            "steps": {"done": {"kind": "end", "output": "${ input + state }"}},
        }
    )
    context = world({"processes/intake.yaml": spec})
    found = process_scope(context, manifest(context, "processes/intake.yaml"))
    assert found.initial().unknown == {"input"}
    done = found.process.steps[0]
    variables = found.variables(done)
    assert variables is not None
    assert variables.unknown == {"input", "state"}
    assert variables.types["input"] is ANYTHING
    assert [d.code for d in check({"processes/intake.yaml": spec})] == ["PGV010", "PGV010"]


def test_the_elements_of_a_composite_read_the_elements_before_them() -> None:
    composite = skill(
        "prepare",
        record({"sampleId": TEXT}),
        REG,
        kind="composite",
        steps=[
            {"id": "first", "uses": "ask@^1", "with": {}},
            {"id": "second", "uses": "missing@^1"},
        ],
        result="${ steps.first.output }",
    )
    context = world({"skills/prepare.yaml": composite, "skills/ask.yaml": skill("ask", None, REG)})
    prepare = manifest(context, "skills/prepare.yaml")
    assert element_variables(context, prepare, 0).schemas() == {
        "input": record({"sampleId": TEXT}),
        "steps": steps_of(),
    }
    every = element_variables(context, prepare, 2)
    assert every.schemas()["steps"] == steps_of(
        first=record({"output": REG}), second=record({"output": {}})
    )
    assert every.unknown == {"steps.second"}
    assert every.steps == {"first", "second"}
    assert input_variables(context, prepare).schemas() == {"input": record({"sampleId": TEXT})}
    bare = world({"skills/ask.yaml": skill("ask", None, REG)})
    assert input_variables(bare, manifest(bare, "skills/ask.yaml")).schemas() == {
        "input": {"type": "object", "additionalProperties": False}
    }


def _trigger(spec: JsonObject, name: str = "start-intake") -> JsonObject:
    return {
        "apiVersion": API,
        "kind": "Trigger",
        "metadata": {"name": name},
        "spec": {"target": {"process": "intake", "channel": "stable"}, **spec},
    }


def _context_of(spec: JsonObject, **others: JsonValue) -> JsonValue:
    context = world({"triggers/t.yaml": _trigger(spec), **others})
    found = trigger_context(context, manifest(context, "triggers/t.yaml"))
    return None if found is None else found.schema


STAMP: JsonObject = {"type": "string", "format": "date-time"}


def test_the_context_of_each_type_of_trigger() -> None:
    hook: JsonObject = {"type": "webhook", "signature": {"scheme": "none"}}
    assert _context_of(hook) == record(
        {
            "payload": {},
            "headers": {"type": "object", "additionalProperties": TEXT},
            "receivedAt": STAMP,
        }
    )
    event: JsonObject = {"type": "event", "topic": "lab.samples", "payload": REG}
    assert _context_of(event) == record(
        {"payload": REG, "topic": TEXT, "id": TEXT, "publishedAt": STAMP}
    )
    every: JsonObject = {"type": "schedule", "schedule": {"type": "interval", "interval": "1m"}}
    assert _context_of(every) == record({"scheduledFor": STAMP, "firedAt": STAMP})
    poll: JsonObject = {
        "type": "condition",
        "source": {"uses": "ask@^1"},
        "interval": "1m",
        "condition": "${ true }",
    }
    assert _context_of(poll, **{"skills/ask.yaml": skill("ask", None, REG)}) == record(
        {"value": REG, "observedAt": STAMP}
    )
    assert _context_of(poll) is None
    assert _context_of({"type": "api", "mode": "sync"}) is None
    rejected: JsonObject = {
        "type": "event",
        "topic": "lab.samples",
        "payload": {"type": "string", "minLength": 2, "maxLength": 1},
    }
    assert _context_of(rejected) is None


def _watched(state: JsonValue = None) -> JsonObject:
    spec: JsonObject = {
        "input": {},
        "output": {},
        "start": "done",
        "steps": {"done": {"kind": "end", "output": {}}},
    }
    if state is not None:
        spec["state"] = state
        spec["initialState"] = {}
    return process(spec, name="watched")


def test_the_context_of_a_state_trigger_follows_its_events() -> None:
    def state(events: list[JsonValue], watched: JsonObject) -> JsonObject:
        found = _context_of(
            {"type": "state", "process": "watched", "events": events},
            **{"processes/watched.yaml": watched},
        )
        assert isinstance(found, dict)
        return found

    failed = state(["run-failed"], _watched())
    assert failed["required"] == ["event", "run"]
    assert at(failed, "properties", "event") == {"type": "string", "enum": ["run-failed"]}
    assert at(failed, "properties", "run", "required") == ["id", "process", "version", "error"]
    mixed = state(["run-failed", "step-failed"], _watched(record({})))
    assert mixed["required"] == ["event", "run", "state"]
    assert at(mixed, "properties", "run", "required") == ["id", "process", "version"]
    assert at(mixed, "properties", "step", "required") == ["id"]
    steps = state(["step-completed"], _watched())
    assert steps["required"] == ["event", "run", "step"]
    assert "error" not in as_object(at(steps, "properties", "run", "properties"))
    started = state(["run-started"], _watched())
    assert "step" not in as_object(started["properties"])
    bad = record({"a": {"type": "string", "minLength": 2, "maxLength": 1}})
    assert (
        _context_of(
            {"type": "state", "process": "watched", "events": ["run-started"]},
            **{"processes/watched.yaml": _watched(bad)},
        )
        is None
    )
    assert _context_of({"type": "state", "process": "watched", "events": ["run-started"]}) is None


def _package(trigger_types: JsonObject) -> JsonObject:
    return {
        "apiVersion": API,
        "kind": "Package",
        "metadata": {"name": "lab-chat", "version": "1.0.0"},
        "spec": {"triggerTypes": trigger_types},
    }


def test_the_context_of_a_channel_trigger_is_declared_by_a_package() -> None:
    declaration: JsonObject = {
        "description": "A mention.",
        "config": record({}),
        "context": record({"payload": REG}),
    }
    spec: JsonObject = {"type": "channel", "channel": "lab-chat/mention", "config": {}}
    found = _context_of(spec, **{"processgrid.yaml": _package({"lab-chat/mention": declaration})})
    assert found == record({"payload": REG})
    assert _context_of(spec) is None
    other = _package({"lab-chat/other": declaration})
    assert _context_of(spec, **{"processgrid.yaml": other}) is None
    # A package the trigger does not see declares nothing for it.
    unseen = _package({"lab-chat/mention": declaration})
    assert _context_of(spec, **{"elsewhere/processgrid.yaml": unseen}) is None


@pytest.mark.parametrize("old", ["a", "z"])
def test_the_context_of_a_channel_trigger_is_of_the_version_selected(old: str) -> None:
    def declaring(version: str, payload: JsonObject) -> JsonObject:
        declaration: JsonObject = {
            "description": "A mention.",
            "config": record({}),
            "context": record({"payload": payload}),
        }
        found = _package({"lab-chat/mention": declaration})
        return {**found, "metadata": {"name": "lab-chat", "version": version}}

    lab: JsonObject = {
        **_package({}),
        "metadata": {"name": "lab", "version": "1.0.0"},
        "spec": {"dependencies": {"lab-chat": "^1"}},
    }
    trigger = _trigger({"type": "channel", "channel": "lab-chat/mention", "config": {}})
    context = world(
        {
            "lab/processgrid.yaml": lab,
            "lab/t.yaml": trigger,
            f"{old}/processgrid.yaml": declaring("1.0.0", REG),
            "m/processgrid.yaml": declaring("1.1.0", WEIGHED),
        }
    )
    found = trigger_variables(context, manifest(context, "lab/t.yaml"))
    assert found.schemas() == {"trigger": record({"payload": WEIGHED})}


def test_a_trigger_reads_only_trigger() -> None:
    context = world({"triggers/t.yaml": _trigger({"type": "api", "mode": "sync"})})
    found = trigger_variables(context, manifest(context, "triggers/t.yaml"))
    assert found.schemas() == {"trigger": {}}
    assert found.unknown == {"trigger"}


def test_every_place_of_a_manifest_that_holds_expressions_is_listed() -> None:
    context = world(LABORATORY)
    found = [
        (p.pointer, p.requires)
        for p in places(context, manifest(context, "processes/batch-intake.yaml"))
    ]
    assert found == [
        ("/spec/initialState", None),
        ("/spec/steps/register/with", None),
        ("/spec/steps/weighAll/items", "list"),
        ("/spec/steps/weighAll/body/steps/weigh/with", None),
        ("/spec/steps/weighAll/body/steps/weighed/output", None),
        ("/spec/steps/review/cases/0/when", "bool"),
        ("/spec/steps/recheck/title", "text"),
        ("/spec/steps/recheck/assignees/0", "string"),
        ("/spec/steps/accept/output", None),
        ("/spec/steps/reportFault/fail/message", "text"),
    ]
    agent: JsonObject = {
        "apiVersion": API,
        "kind": "Environment",
        "metadata": {"name": "bench"},
        "spec": {},
    }
    bench = world({"e.yaml": agent})
    assert places(bench, manifest(bench, "e.yaml")) == ()


def test_a_code_skill_and_a_parallel_step_hold_no_expression_of_their_own() -> None:
    code = skill(
        "ask", None, REG, kind="code", runtime="python", function="ask", source={"file": "ask.py"}
    )
    context = world({"skills/ask.yaml": code})
    assert places(context, manifest(context, "skills/ask.yaml")) == ()
    spec = _routes(
        first={**_branches(left={"a": "${ input.urgent }"}, right=1), "next": "done"}, done=END
    )
    context = world({"processes/intake.yaml": spec})
    found = [p.pointer for p in places(context, manifest(context, "processes/intake.yaml"))]
    assert found == [
        "/spec/steps/first/branches/left/steps/fin/output",
        "/spec/steps/first/branches/right/steps/fin/output",
        "/spec/steps/done/output",
    ]


def test_a_sub_graph_whose_result_has_no_type_gives_no_output() -> None:
    untyped = "${ nowhere }"
    body: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": untyped}}}
    mapped = _routes(
        first={"kind": "map", "items": "${ [1] }", "concurrency": 1, "body": body, "next": "done"},
        done=END,
    )
    parallel = _routes(first={**_branches(left=untyped, right=1), "next": "done"}, done=END)
    for spec in (mapped, parallel):
        context = world({"processes/intake.yaml": spec})
        found = scope_at(context, manifest(context, "processes/intake.yaml"), "done")
        assert found == {
            "input": record({"urgent": {"type": "boolean"}}),
            "steps": steps_of(first=record({"output": {}})),
        }


def test_the_sub_graph_of_an_unreachable_step_has_no_scope() -> None:
    body: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": {}}}}
    spec = _routes(
        first=END,
        spare={"kind": "map", "items": "${ [1] }", "concurrency": 1, "body": body, "next": "first"},
    )
    context = world({"processes/intake.yaml": spec})
    assert scope_at(context, manifest(context, "processes/intake.yaml"), "fin") is None


def test_an_agent_step_gives_the_output_of_its_agent() -> None:
    agent: JsonObject = {
        "apiVersion": API,
        "kind": "Agent",
        "metadata": {"name": "reader", "version": "1.0.0"},
        "spec": {
            "description": "Reads.",
            "model": {"connection": "reader"},
            "instructions": "Read.",
            "output": WEIGHED,
            "policy": {"maxTurns": 1},
        },
    }
    step: JsonObject = {"kind": "agent", "uses": "reader@^1"}
    assert _output_of(step, ("agents/reader.yaml", agent)) == WEIGHED


def test_every_process_and_trigger_has_a_scope_of_its_own() -> None:
    other = process(
        {
            "input": record({"count": {"type": "integer"}}),
            "output": {},
            "start": "done",
            "steps": {"done": END},
        },
        name="other",
    )
    context = world({**LABORATORY, "processes/other.yaml": other})
    first = scope_at(context, manifest(context, "processes/batch-intake.yaml"), "register")
    second = scope_at(context, manifest(context, "processes/other.yaml"), "done")
    assert first is not None
    assert second is not None
    assert (first["input"], second["input"]) == (INPUT, record({"count": {"type": "integer"}}))
    every: JsonObject = {"type": "schedule", "schedule": {"type": "interval", "interval": "1m"}}
    event: JsonObject = {"type": "event", "topic": "lab.samples", "payload": REG}
    both = world({"triggers/a.yaml": _trigger(every, "a"), "triggers/b.yaml": _trigger(event, "b")})
    contexts = [trigger_context(both, manifest(both, f"triggers/{n}.yaml")) for n in "ab"]
    names = [None if c is None else list(as_object(at(c.schema, "properties"))) for c in contexts]
    assert names == [
        ["scheduledFor", "firedAt"],
        ["payload", "topic", "id", "publishedAt"],
    ]


def test_a_rejected_input_type_leaves_input_unknown_everywhere() -> None:
    rejected: JsonObject = {"type": "string", "minLength": 3, "maxLength": 1}
    reads = "${ input.anything }"
    composite = skill(
        "prepare",
        rejected,
        REG,
        kind="composite",
        steps=[{"id": "a", "uses": "ask@^1", "with": {"x": reads}}],
        result="${ steps.a.output }",
    )
    prompt = skill(
        "ask",
        rejected,
        REG,
        kind="prompt",
        model={"connection": "a"},
        template="Ask.",
        variables={"v": reads},
    )
    typed_prompt = skill(
        "ask",
        record({"vialId": TEXT}),
        REG,
        kind="prompt",
        model={"connection": "a"},
        template="Ask.",
        variables={"v": reads},
    )
    assert [d.code for d in check({"c.yaml": composite, "s.yaml": skill("ask", None, REG)})] == [
        "PGV010"
    ]
    # The skills name a connection that no manifest declares: only the rules of types count here.
    assert [d.code for d in check({"s.yaml": prompt}, "PGV010", "PGV025")] == ["PGV010"]
    assert [(d.code, d.pointer) for d in check({"s.yaml": typed_prompt}, "PGV010", "PGV025")] == [
        ("PGX202", "/spec/implementation/variables/v")
    ]
    typed = skill(
        "prepare",
        record({"vialId": TEXT}),
        REG,
        kind="composite",
        steps=[{"id": "a", "uses": "ask@^1", "with": {"x": reads}}],
        result="${ steps.a.output }",
    )
    assert [
        (d.code, d.pointer) for d in check({"c.yaml": typed, "s.yaml": skill("ask", None, REG)})
    ] == [("PGX202", "/spec/implementation/steps/0/with/x")]
    initial = process(
        {
            "input": record({"vialId": TEXT}),
            "output": {},
            "state": record({"n": {}}),
            "initialState": {"n": reads},
            "start": "done",
            "steps": {"done": END},
        }
    )
    assert [(d.code, d.pointer) for d in check({"p.yaml": initial})] == [
        ("PGX202", "/spec/initialState/n")
    ]


def test_a_trigger_without_a_context_reads_trigger_unchecked() -> None:
    target = process({"input": {}, "output": {}, "start": "d", "steps": {"d": END}})

    def triggered(spec: JsonObject) -> list[tuple[str, str]]:
        found = check({"t.yaml": _trigger(spec), "p.yaml": target})
        return [(d.code, d.pointer) for d in found]

    event: JsonObject = {"type": "event", "topic": "lab.samples", "filter": "${ trigger.nowhere }"}
    assert triggered(event) == [("PGX202", "/spec/filter")]
    poll: JsonObject = {
        "type": "condition",
        "source": {"uses": "missing@^1"},
        "interval": "1m",
        "condition": "${ trigger.nowhere }",
    }
    assert triggered(poll) == [("PGV015", "/spec/source/uses")]


def test_the_whole_context_of_a_state_trigger() -> None:
    every_step: list[JsonValue] = [
        "step-completed",
        "step-failed",
        "task-answered",
        "task-created",
        "task-overdue",
    ]
    found = _context_of(
        {"type": "state", "process": "watched", "events": ["run-failed", *every_step]},
        **{"processes/watched.yaml": _watched(record({"n": {"type": "integer"}}))},
    )
    assert isinstance(found, dict)
    assert found["required"] == ["event", "run", "state"]
    run = as_object(at(found, "properties", "run"))
    assert list(as_object(run["properties"])) == ["id", "process", "version", "error"]
    assert at(run, "properties", "process") == TEXT
    assert at(run, "properties", "version") == TEXT
    run_id = Type(found, "/properties/run/properties/id").follow().schema
    assert at(run_id, "maxLength") == 128
    error = Type(found, "/properties/run/properties/error").follow().schema
    assert at(error, "required") == ["type"]
    step = as_object(at(found, "properties", "step"))
    assert list(as_object(step["properties"])) == ["id", "output", "error"]
    assert at(step, "properties", "output") == {}
    assert at(found, "properties", "state") == record({"n": {"type": "integer"}})
    steps_only = _context_of(
        {"type": "state", "process": "watched", "events": every_step},
        **{"processes/watched.yaml": _watched()},
    )
    assert at(steps_only, "required") == ["event", "run", "step"]


def test_nested_maps_read_every_item_and_the_inner_shadows_the_outer() -> None:
    inner_body: JsonObject = {"start": "fin", "steps": {"fin": END}}
    inner: JsonObject = {
        "kind": "map",
        "items": "${ ['a'] }",
        "as": "outer",
        "concurrency": 1,
        "body": inner_body,
        "next": "fin",
    }
    renamed: JsonObject = {**inner, "as": "inner"}

    def item_at(step: JsonObject) -> dict[str, JsonValue]:
        body: JsonObject = {"start": "nested", "steps": {"nested": step, "fin": END}}
        spec = _routes(
            first={
                "kind": "map",
                "items": "${ [1] }",
                "as": "outer",
                "concurrency": 1,
                "body": body,
                "next": "done",
            },
            done=END,
        )
        context = world({"processes/intake.yaml": spec})
        found = scope_at(context, manifest(context, "processes/intake.yaml"), "fin")
        assert found is not None
        return found

    assert item_at(inner)["outer"] == TEXT
    both = item_at(renamed)
    assert (both["outer"], both["inner"]) == ({"type": "integer"}, TEXT)


def test_a_branch_of_a_parallel_step_reads_the_steps_before_it() -> None:
    def branch(name: str) -> JsonObject:
        reads: JsonObject = {"kind": "end", "output": "${ steps.first.output.batchId }"}
        return {"start": name, "steps": {name: reads}}

    spec = _routes(
        first={**ASK, "next": "fan"},
        fan={
            "kind": "parallel",
            "branches": {"left": branch("l"), "right": branch("r")},
            "next": "done",
        },
        done=END,
    )
    assert check({"processes/intake.yaml": spec, "skills/ask.yaml": skill("ask", None, REG)}) == []


def test_a_failure_of_a_step_keeps_the_facts_before_it() -> None:
    errors: JsonObject = {"lost": {"description": "Lost."}}
    handled: JsonObject = {
        **ASK,
        "next": "done",
        "onError": {"error": "lost", "message": "${ steps.first.output.batchId }"},
    }
    spec = _routes(first={**ASK, "next": "second"}, second=handled, done=END)
    spec["spec"] = {**as_object(spec["spec"]), "errors": errors}
    assert check({"processes/intake.yaml": spec, "skills/ask.yaml": skill("ask", None, REG)}) == []


def test_a_sub_graph_without_typed_outputs_is_not_warned_about() -> None:
    errors: JsonObject = {"lost": {"description": "Lost."}}
    ends: list[JsonObject] = [
        {"kind": "end", "output": "${ nowhere }"},
        {"kind": "end", "fail": {"error": "lost"}},
    ]
    for end in ends:
        body: JsonObject = {"start": "fin", "steps": {"fin": end}}
        spec = _routes(
            first={
                "kind": "map",
                "items": "${ [1] }",
                "concurrency": 1,
                "body": body,
                "next": "done",
            },
            done=END,
        )
        spec["spec"] = {**as_object(spec["spec"]), "errors": errors}
        found = [d.code for d in check({"processes/intake.yaml": spec})]
        assert "PGV024" not in found


def test_an_assignment_may_read_a_field_that_is_absent() -> None:
    """A plain path alone assigns nothing then, and anything else needs a value.

    By every rule, and by the rule of expressions alone: no other has read the string before it.
    """
    note: JsonObject = {"note": TEXT}

    def assigned(text: str, *codes: str) -> list[tuple[str, str]]:
        steps: JsonObject = {
            "keep": {"kind": "set", "assign": {"note": text}, "next": "done"},
            "done": {"kind": "end", "output": "${ state.note }"},
        }
        spec: JsonObject = {
            "input": record(note, []),
            "output": TEXT,
            "state": record(note),
            "initialState": {"note": ""},
            "start": "keep",
            "steps": steps,
        }
        return [(d.code, d.pointer) for d in check({"p.yaml": process(spec)}, *codes)]

    for codes in ((), ("PGV025",)):
        assert assigned("${ input.note }", *codes) == []
        found = assigned("${ input.note + '.' }", *codes)
        assert found == [("PGX205", "/spec/steps/keep/assign/note")]
