"""Where a manifest refers to manifests and files, and what each position allows."""

from processgrid.core._json import JsonObject
from processgrid.core.validator.positions import (
    CALLABLE,
    FileReference,
    Reference,
    file_references,
    references,
)


def manifest(kind: str, spec: JsonObject) -> JsonObject:
    return {"kind": kind, "spec": spec}


def found(kind: str, spec: JsonObject) -> list[tuple[str, str, tuple[str, ...], bool]]:
    return [(r.pointer, r.text, r.kinds, r.ranged) for r in references(manifest(kind, spec))]


def test_a_reference_has_a_name_and_a_range() -> None:
    reference = Reference("/x", "measure-ph@>=1.0.0 <2", CALLABLE, ranged=True)
    assert (reference.name, reference.range) == ("measure-ph", ">=1.0.0 <2")
    name = Reference("/x", "bench", ("Environment",), ranged=False)
    assert (name.name, name.range) == ("bench", None)
    assert Reference("/x", "bench", ("Skill",), ranged=True).range is None


def test_the_steps_of_a_process_in_every_graph() -> None:
    spec: JsonObject = {
        "steps": {
            "a": {"kind": "skill", "uses": "s@^1"},
            "b": {"kind": "agent", "uses": "g@^1"},
            "c": {"kind": "subprocess", "uses": "p@^1"},
            "d": {
                "kind": "map",
                "body": {"steps": {"e": {"kind": "skill", "uses": "t@^1"}}},
            },
            "f": {
                "kind": "parallel",
                "branches": {
                    "left": {"steps": {"g/h": {"kind": "agent", "uses": "u@^1"}}},
                    "right": {"steps": {"i": {"kind": "end"}}},
                },
            },
            "j": {"kind": "branch"},
            "k": {"kind": "skill", "uses": 3},
            "l": "not a step",
        }
    }
    assert found("Process", spec) == [
        ("/spec/steps/a/uses", "s@^1", CALLABLE, True),
        ("/spec/steps/b/uses", "g@^1", ("Agent",), True),
        ("/spec/steps/c/uses", "p@^1", ("Process",), True),
        ("/spec/steps/d/body/steps/e/uses", "t@^1", CALLABLE, True),
        ("/spec/steps/f/branches/left/steps/g~1h/uses", "u@^1", ("Agent",), True),
    ]
    assert found("Process", {}) == []


def test_the_elements_of_a_composite_skill() -> None:
    spec: JsonObject = {
        "implementation": {"kind": "composite", "steps": [{"uses": "a@^1"}, {"uses": "b@1.0.0"}]}
    }
    assert found("Skill", spec) == [
        ("/spec/implementation/steps/0/uses", "a@^1", CALLABLE, True),
        ("/spec/implementation/steps/1/uses", "b@1.0.0", CALLABLE, True),
    ]
    assert found("Skill", {"implementation": {"kind": "prompt", "steps": [{"uses": "a@^1"}]}}) == []


def test_the_skills_and_guardrails_of_an_agent() -> None:
    spec: JsonObject = {
        "skills": ["a@^1"],
        "policy": {"guardrails": [{"uses": "g@^1", "check": "input"}]},
    }
    assert found("Agent", spec) == [
        ("/spec/skills/0", "a@^1", CALLABLE, True),
        ("/spec/policy/guardrails/0/uses", "g@^1", CALLABLE, True),
    ]


def test_the_targets_and_sources_of_triggers() -> None:
    target: JsonObject = {"process": "intake", "channel": "stable"}
    assert found("Trigger", {"type": "api", "target": target}) == [
        ("/spec/target/process", "intake", ("Process",), False)
    ]
    condition: JsonObject = {"type": "condition", "target": target, "source": {"uses": "c@^1"}}
    assert found("Trigger", condition)[1:] == [("/spec/source/uses", "c@^1", ("Skill",), True)]
    state: JsonObject = {"type": "state", "target": target, "process": "other"}
    assert found("Trigger", state)[1:] == [("/spec/process", "other", ("Process",), False)]


def test_the_target_and_metrics_of_a_suite() -> None:
    spec: JsonObject = {
        "target": {"kind": "process", "uses": "p@^1"},
        "metrics": {"match": {"uses": "m@^1"}},
    }
    assert found("EvalSuite", spec) == [
        ("/spec/target/uses", "p@^1", ("Process",), True),
        ("/spec/metrics/match/uses", "m@^1", ("Skill",), True),
    ]
    agent: JsonObject = {"target": {"kind": "agent", "uses": "a@^1"}}
    assert found("EvalSuite", agent) == [("/spec/target/uses", "a@^1", ("Agent",), True)]
    assert found("EvalSuite", {"target": {"kind": "other", "uses": "a@^1"}}) == []


def test_the_bindings_and_channels_of_an_environment() -> None:
    spec: JsonObject = {
        "connections": {"lims": {"connection": "lims-primary"}},
        "channels": {"processes": {"intake": {}}, "agents": {"reader": {}}},
    }
    assert found("Environment", spec) == [
        ("/spec/connections/lims/connection", "lims-primary", ("Connection",), False),
        ("/spec/channels/processes/intake", "intake", ("Process",), False),
        ("/spec/channels/agents/reader", "reader", ("Agent",), False),
    ]


def test_the_environments_and_suites_of_a_policy() -> None:
    spec: JsonObject = {
        "environments": ["prod"],
        "gates": {
            "evaluation": {"suites": ["a"]},
            "performance": {"suites": ["b"]},
            "drift": {"suite": "c"},
        },
    }
    assert found("Policy", spec) == [
        ("/spec/environments/0", "prod", ("Environment",), False),
        ("/spec/gates/evaluation/suites/0", "a", ("EvalSuite",), False),
        ("/spec/gates/performance/suites/0", "b", ("EvalSuite",), False),
        ("/spec/gates/drift/suite", "c", ("EvalSuite",), False),
    ]


def test_kinds_without_references() -> None:
    assert found("Connection", {"type": "x"}) == []
    assert found("Package", {"dependencies": {"a": "^1"}}) == []
    assert references([]) == ()
    # A name that is not a string is no name: the schema has rejected it already.
    assert found("Policy", {"environments": [3]}) == []


def test_the_file_references_of_skills_agents_and_suites() -> None:
    prompt: JsonObject = {"implementation": {"kind": "prompt", "template": {"file": "p.md"}}}
    assert file_references(manifest("Skill", prompt)) == (
        FileReference("/spec/implementation/template/file", "p.md", text=True),
    )
    inline: JsonObject = {"implementation": {"kind": "prompt", "template": "Hello."}}
    assert file_references(manifest("Skill", inline)) == ()
    code: JsonObject = {
        "implementation": {
            "kind": "code",
            "source": {"file": "../src/a.py", "include": [{"file": "b.py"}]},
        }
    }
    assert file_references(manifest("Skill", code)) == (
        FileReference("/spec/implementation/source/file", "../src/a.py", text=False),
        FileReference("/spec/implementation/source/include/0/file", "b.py", text=False),
    )
    agent: JsonObject = {"instructions": {"file": "i.md"}}
    assert file_references(manifest("Agent", agent)) == (
        FileReference("/spec/instructions/file", "i.md", text=True),
    )
    assert file_references(manifest("Agent", {"instructions": "Read."})) == ()
    suite: JsonObject = {"dataset": {"file": "d.jsonl"}}
    assert file_references(manifest("EvalSuite", suite)) == (
        FileReference("/spec/dataset/file", "d.jsonl", text=False),
    )
    assert file_references(manifest("Process", {})) == ()
