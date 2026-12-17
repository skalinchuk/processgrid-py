"""The manifests of a run: found by their pins, and every reference resolved through them."""

import pytest
from tests.unit.interpreter.runs import SCHEMAS, manifest, pin, process, skill, started, uses

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.events import EventRunStarted, RunPin, model_json, read_event
from processgrid.core.interpreter.manifests import (
    Manifests,
    PinnedManifest,
    Program,
    UnusableManifestError,
)

END: JsonObject = {"kind": "end", "output": {}}
NUMBER: JsonObject = {"type": "number"}
TEXT: JsonObject = {"type": "string"}


def program(
    manifests: list[tuple[str, JsonObject]], pins: list[JsonObject], *, package: str = "lab"
) -> Program:
    first = read_event(started(pins, package=package))
    assert isinstance(first, EventRunStarted)
    return Manifests([PinnedManifest(*each) for each in manifests], SCHEMAS).program(first)


def calling(*references: str, kind: str = "skill") -> JsonObject:
    """Return a process whose steps call ``references``, one after another."""
    steps: JsonObject = {}
    for index, reference in enumerate(references):
        following = f"s{index + 1}" if index + 1 < len(references) else "done"
        steps[f"s{index}"] = {"kind": kind, "uses": reference, "next": following}
    return process({**steps, "done": END})


def test_a_reference_is_resolved_by_its_text_and_not_by_its_range_i_run_2() -> None:
    # 1.1.0 is the highest version that the range allows, and 2.0.0 is outside it.
    manifests = [("lab", calling("weigh@^1"))]
    manifests += [("lab", skill("weigh", version)) for version in ("1.0.0", "1.1.0", "2.0.0")]
    for version in ("1.0.0", "2.0.0"):
        found = program(manifests, [pin("weigh", version=version)])
        callee = found.callee(found.steps["s0"])
        assert model_json(callee.pin) == uses(pin("weigh", version=version))
        assert callee.manifest.value == skill("weigh", version)


def test_a_reference_is_resolved_for_the_package_that_writes_it_i_run_2() -> None:
    child = process({"s": {"kind": "skill", "uses": "weigh@^1", "next": "done"}, "done": END})
    child["metadata"] = {"name": "report", "version": "1.0.0"}
    manifests: list[tuple[str, JsonObject]] = [
        ("lab", calling("weigh@^1")),
        ("lab", skill("weigh")),
        ("soil", child),
        ("soil", skill("weigh")),
    ]
    pins = [pin("weigh", by="soil", package="soil"), pin("weigh")]
    found = program(manifests, pins)
    assert found.callee(found.steps["s0"]).pin.package == "lab"
    report = RunPin(
        kind="Process",
        package="soil",
        name="report",
        version="1.0.0",
        digest=str(pins[0]["digest"]),
    )
    assert [p.package for p in found.reached(report)] == ["soil"]


def test_a_reference_is_resolved_for_the_kind_of_its_position_i_run_2() -> None:
    child = calling("other@^1")
    child["metadata"] = {"name": "weigh", "version": "1.0.0"}
    manifests = [
        ("lab", calling("weigh@^1", kind="subprocess")),
        ("lab", skill("weigh")),
        ("lab", child),
    ]
    found = program(manifests, [pin("weigh"), pin("weigh", kind="Process")])
    assert found.callee(found.steps["s0"]).manifest.kind == "Process"


def test_a_process_is_found_by_its_package_i_decide_5() -> None:
    manifests = [("lab", calling("weigh@^1")), ("soil", calling("burn@^1"))]
    assert program(manifests, [], package="soil").process.value == calling("burn@^1")
    assert program(manifests, []).start == "s0"


def test_what_the_pins_do_not_give_is_refused_i_decide_6() -> None:
    manifests = [("lab", calling("weigh@^1"))]
    unresolved = program(manifests, [])
    with pytest.raises(ValueError, match=r"^no pin resolves weigh@\^1 of .*analysis"):
        unresolved.callee(unresolved.steps["s0"])
    with pytest.raises(ValueError, match=r"^no reference is at /spec/steps/done/uses of .*analys"):
        unresolved.callee(unresolved.steps["done"])
    missing = program(manifests, [pin("weigh")])
    lacking = r"^no manifest is given for the pinned "
    with pytest.raises(ValueError, match=lacking + r"Skill lab/weigh 1\.0\.0$"):
        missing.callee(missing.steps["s0"])
    with pytest.raises(ValueError, match=lacking + r"Process soil/analysis 1\.0\.0$"):
        program(manifests, [], package="soil")


def test_two_manifests_of_one_pin_are_refused_i_decide_5() -> None:
    with pytest.raises(ValueError, match=r"^two manifests are given for Skill lab weigh 1\.0\.0$"):
        Manifests([PinnedManifest("lab", skill("weigh"))] * 2, SCHEMAS)
    Manifests([PinnedManifest(name, skill("weigh")) for name in ("lab", "soil")], SCHEMAS)


def test_the_program_of_a_run_is_kept_for_the_pins_of_the_run() -> None:
    manifests = Manifests(
        [
            PinnedManifest("lab", calling("weigh@^1")),
            PinnedManifest("lab", skill("weigh")),
            PinnedManifest("lab", skill("weigh", "1.1.0")),
        ],
        SCHEMAS,
    )
    runs = [read_event(started([pin("weigh", version=version)])) for version in ("1.0.0", "1.1.0")]
    programs: list[Program] = []
    for run in [*runs, *runs]:
        assert isinstance(run, EventRunStarted)
        programs.append(manifests.program(run))
    assert programs[0] is programs[2]
    assert programs[1] is programs[3]
    versions = [p.callee(p.steps["s0"]).pin.version for p in programs]
    assert versions == ["1.0.0", "1.1.0"] * 2


def test_a_child_run_has_the_pins_its_process_reaches_i_run_3() -> None:
    def child(name: str, *references: tuple[str, str]) -> JsonObject:
        steps: JsonObject = {
            f"{name}{i}": {"kind": kind, "uses": reference, "next": "done"}
            for i, (kind, reference) in enumerate(references)
        }
        value = process({**steps, "done": END})
        value["metadata"] = {"name": name, "version": "1.0.0"}
        return value

    manifests: list[tuple[str, JsonObject]] = [
        ("lab", calling("report@^1", kind="subprocess")),
        ("lab", child("report", ("skill", "weigh@^1"), ("subprocess", "archive@^1"))),
        # A process that calls itself is reached once.
        ("lab", child("archive", ("skill", "store@^1"), ("subprocess", "archive@^1"))),
        *[("lab", skill(name)) for name in ("weigh", "store", "notify")],
    ]
    pins = [
        pin("store"),
        pin("notify"),
        pin("archive", kind="Process"),
        pin("report", kind="Process"),
        pin("weigh"),
    ]
    found = program(manifests, pins)
    report = found.callee(found.steps["s0"]).pin
    assert [p.name for p in found.reached(report)] == ["store", "archive", "weigh"]
    assert [model_json(p) for p in found.reached(report)] == [pins[0], pins[2], pins[4]]


def having(name: str, *effects: str) -> JsonObject:
    """Return the skill ``name`` with ``effects``."""
    value = skill(name)
    spec = value["spec"]
    assert isinstance(spec, dict)
    return {**value, "spec": {**spec, "effects": list[JsonValue](effects)}}


def test_the_effects_of_a_manifest_are_those_it_has_as_a_skill() -> None:
    inner = manifest("Agent", "inner", {"skills": ["weigh@^1"], "policy": {"maxTurns": 1}})
    outer = calling("inner@^1", kind="agent")
    outer["metadata"] = {"name": "outer", "version": "1.0.0"}
    manifests = [
        ("lab", calling("outer@^1", kind="subprocess")),
        *[("lab", each) for each in (outer, inner, having("weigh", "message.send"))],
    ]
    pins = [pin("outer", kind="Process"), pin("inner", kind="Agent"), pin("weigh")]
    found = program(manifests, pins)
    called = found.callee(found.steps["s0"]).manifest
    assert found.effects(called) == {"model.invoke", "message.send"}
    within = found.resolve(found.resolve(called, "/spec/steps/s0/uses").manifest, "/spec/skills/0")
    assert found.effects(within.manifest) == {"message.send"}


def test_the_effects_go_by_the_pins_and_not_by_a_range_i_run_2() -> None:
    """Each package has a skill of one name, and only the one of ``soil`` sends messages."""
    agent = manifest("Agent", "inner", {"skills": ["weigh@^1"], "policy": {"maxTurns": 1}})
    silent, sending = having("weigh"), having("weigh", "message.send")
    newer: JsonObject = {
        **having("weigh", "secrets.read"),
        "metadata": {"name": "weigh", "version": "1.1.0"},
    }
    manifests: list[tuple[str, JsonObject]] = [
        ("lab", calling("inner@^1", kind="agent")),
        ("lab", silent),
        ("soil", agent),
        ("soil", sending),
        ("soil", newer),
    ]
    pins = [
        pin("inner", kind="Agent", package="soil"),
        pin("weigh"),
        pin("weigh", package="soil", by="soil"),
    ]
    found = program(manifests, pins)
    assert found.effects(found.callee(found.steps["s0"]).manifest) == {
        "model.invoke",
        "message.send",
    }
    lacking = program(manifests, pins[:2])
    # A call that no pin resolves is refused, and its effects are not left out.
    with pytest.raises(ValueError, match=r"^no pin resolves weigh@\^1 of .*inner"):
        lacking.effects(lacking.callee(lacking.steps["s0"]).manifest)


def test_the_types_of_the_manifests_admit_values() -> None:
    weigh = skill("weigh", input_type=TEXT, output_type=NUMBER)
    wait: JsonObject = {
        "kind": "wait",
        "until": {"type": "signal", "signal": "go", "payload": TEXT},
        "next": "count",
    }
    count: JsonObject = {
        "kind": "wait",
        "until": {"type": "signal", "signal": "count", "payload": NUMBER},
        "next": "done",
    }
    analysis = process(
        {
            "s0": {"kind": "skill", "uses": "weigh@^1", "next": "hold"},
            "hold": wait,
            "count": count,
            "done": END,
        },
        {"state": {"type": "boolean"}, "initialState": True},
        input_type=NUMBER,
        output_type=TEXT,
    )
    found = program([("lab", analysis), ("lab", weigh)], [pin("weigh")])
    called = found.callee(found.steps["s0"]).manifest
    assert [found.admits_input(called, v) for v in ("a", 1)] == [True, False]
    assert [found.admits_output(called, v) for v in ("a", 1)] == [False, True]
    assert [found.admits_input(found.process, v) for v in ("a", 1)] == [False, True]
    assert [found.admits_output(found.process, v) for v in ("a", 1)] == [True, False]
    assert [found.admits_state(v) for v in (True, 1)] == [True, False]
    at = "/spec/steps/hold/until/payload"
    assert [found.admits_at(at, v) for v in ("a", 1)] == [True, False]
    assert [found.admits_at(at.replace("hold", "count"), v) for v in ("a", 1)] == [False, True]
    assert found.stateful


def test_a_manifest_without_an_input_type_takes_the_empty_object() -> None:
    weigh = skill("weigh")
    spec = weigh["spec"]
    assert isinstance(spec, dict)
    del spec["input"]
    found = program([("lab", calling("weigh@^1")), ("lab", weigh)], [pin("weigh")])
    called = found.callee(found.steps["s0"]).manifest
    values: list[JsonValue] = [{}, {"a": 1}, None]
    assert [found.admits_input(called, v) for v in values] == [True, False, False]
    assert not found.stateful


def test_a_type_that_refers_to_a_file_is_refused() -> None:
    analysis = process({"done": END}, output_type={"$ref": "../schemas/report.json"})
    found = program([("lab", analysis)], [])
    message = (
        r"^the type at /spec/output of Process 'analysis' 1\.0\.0 in Process lab analysis 1\.0\.0 "
        r"cannot be used: it is not a schema of the type profile, or it refers to a schema file$"
    )
    with pytest.raises(UnusableManifestError, match=message):
        found.admits_output(found.process, {})


def test_the_variables_of_a_step_are_those_of_static_validation() -> None:
    analysis = process(
        {
            "weigh": {"kind": "skill", "uses": "weigh@^1", "next": "done", "onError": "report"},
            "report": END,
            "done": END,
            "nowhere": END,
        },
        {"state": NUMBER, "initialState": 0},
    )
    manifests = [("lab", analysis), ("lab", skill("weigh", output_type=NUMBER))]
    found = program(manifests, [pin("weigh")])

    def steps(step: str, *, failed: bool = False) -> object:
        variables = found.variables(found.steps[step], failed=failed)
        assert set(variables.types) == {"input", "state", "steps"}
        assert not variables.unknown
        record = variables.types["steps"].schema
        assert isinstance(record, dict)
        return record["required"]

    assert steps("weigh") == []
    assert found.variables(found.steps["weigh"]) is found.variables(
        found.steps["weigh"], failed=False
    )
    assert steps("weigh", failed=True) == ["weigh"]
    assert steps("done") == ["weigh"]
    assert set(found.initial_variables().types) == {"input"}
    with pytest.raises(ValueError, match=r"^the step nowhere cannot be reached$"):
        found.variables(found.steps["nowhere"])
