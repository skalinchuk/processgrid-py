"""The rules of versions in a registry and of channels: PGV058 to PGV064."""

import copy
from decimal import Decimal

import pytest
from tests.unit.validator.manifests import API, RECORD, skill
from tests.unit.validator.worlds import check, closed, context_of, told, where, world

from processgrid import _spec
from processgrid._spec import schema_set
from processgrid.cli.report import dump_json
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.digests import manifest_digest
from processgrid.core.schema.validation import SchemaSet
from processgrid.core.validator import (
    Environment,
    RegisteredVersion,
    Registry,
    Transition,
    World,
)
from processgrid.core.validator.deployment import (
    channel_versions,
    channels_of,
    checked,
)
from processgrid.core.validator.deployment import pointers as channel_pointers
from processgrid.core.validator.engine import accept, validate
from processgrid.core.validator.registered import after, applied, before, find
from processgrid.core.validator.registry import discover
from processgrid.core.validator.rules.versions import (
    TRANSITIONS,
    breaking,
    next_version,
    pointers_of_environment,
    previous,
    requested_transition,
    state_of,
)
from processgrid.core.validator.versions import Version

VERSIONS = ["PGV059", "PGV060", "PGV061", "PGV062"]
CHANNELS = ["PGV063", "PGV064"]
STATES = ["draft", "validated", "verified", "released", "deprecated", "retired"]


def process(version: str = "1.0.0", *, name: str = "log", errors: JsonValue = None) -> JsonObject:
    """Return a process that ends at once; with the error types ``errors`` when given."""
    spec: JsonObject = {
        "input": RECORD,
        "output": {"type": "object", "additionalProperties": False},
        "start": "done",
        "steps": {"done": {"kind": "end", "output": {}}},
    }
    if errors is not None:
        spec["errors"] = errors
    return {
        "apiVersion": API,
        "kind": "Process",
        "metadata": {"name": name, "version": version},
        "spec": spec,
    }


def agent(version: str = "1.0.0", name: str = "reader") -> JsonObject:
    """Return an agent without skills."""
    return {
        "apiVersion": API,
        "kind": "Agent",
        "metadata": {"name": name, "version": version},
        "spec": {
            "description": "Reads.",
            "model": {"connection": "reader-model"},
            "instructions": "Read.",
            "output": {"type": "string"},
            "policy": {"maxTurns": 1},
        },
    }


def environment(channels: JsonValue, name: str = "bench") -> JsonObject:
    """Return an environment with the channel pointers ``channels``."""
    return {
        "apiVersion": API,
        "kind": "Environment",
        "metadata": {"name": name},
        "spec": {"channels": channels},
    }


def policy(environments: list[JsonValue], *, unreleased: bool, name: str = "p") -> JsonObject:
    """Return a policy of ``environments`` that requires the static gate."""
    return {
        "apiVersion": API,
        "kind": "Policy",
        "metadata": {"name": name},
        "spec": {
            "environments": environments,
            "allowUnreleased": unreleased,
            "gates": {"static": {}},
        },
    }


def registry(
    *versions: tuple[JsonValue, str], to: tuple[str, str, str, str] | None = None
) -> Registry:
    """Return a registry of the manifests and states ``versions``, with the transition ``to``."""
    return Registry(
        tuple(RegisteredVersion(manifest, state) for manifest, state in versions),
        Transition(*to) if to is not None else None,
    )


# --- PGV058 ------------------------------------------------------------------------------------


def test_a_number_that_does_not_survive_canonical_json_is_reported() -> None:
    exact = skill(input_type={"type": "integer", "maximum": 9007199254740993})
    found = check(["PGV058"], {"a.yaml": exact})
    assert where(found) == [("PGV058", "a.yaml", "/spec/input/maximum")]
    assert found[0].severity == "error"
    assert (
        check(
            ["PGV058"], {"a.yaml": skill(input_type={"type": "number", "maximum": Decimal("0.1")})}
        )
        == []
    )
    long = skill(input_type={"type": "number", "minimum": Decimal("0.10000000000000000001")})
    assert where(check(["PGV058"], {"a.yaml": long})) == [
        ("PGV058", "a.yaml", "/spec/input/minimum")
    ]


# --- the registry ------------------------------------------------------------------------------


def test_the_versions_registered_before_skip_what_is_no_version() -> None:
    entries = registry(
        (skill(version="1.0.0"), "released"),
        ("not a manifest", "draft"),
        (environment({}), "draft"),
        ({"kind": "Skill", "metadata": {"version": "1.0.0"}}, "draft"),
        ({"kind": "Skill", "metadata": {"name": "a", "version": "one"}}, "draft"),
        ({"kind": "Skill", "metadata": {"name": "a"}}, "draft"),
        ({"kind": "Skill", "metadata": {"name": 5, "version": "1.0.0"}}, "draft"),
        ({"kind": "Skill", "metadata": {"name": "a", "version": 1}}, "draft"),
    )
    found = list(before(context_of({}, registry=entries)))
    assert [(e.kind, e.name, str(e.version), e.state) for e in found] == [
        ("Skill", "measure-ph", "1.0.0", "released")
    ]
    assert found[0].manifest is None
    assert list(before(context_of({}))) == []


def test_the_manifests_applied_join_the_registry() -> None:
    old = skill(version="1.0.0")
    entries = registry((old, "released"), (skill(version="2.0.0+a"), "verified"))
    manifests: dict[str, JsonValue] = {
        "a.yaml": skill(version="1.0.0"),
        "b.yaml": skill(version="1.1.0"),
        "c.yaml": skill(version="2.0.0+b"),
        "d.yaml": environment({}),
    }
    context = context_of(manifests, registry=entries)
    found = after(context)
    assert [(str(e.version), e.state, e.manifest and e.manifest.source) for e in found] == [
        ("1.0.0", "released", "a.yaml"),
        ("2.0.0+a", "verified", None),
        ("1.1.0", "draft", "b.yaml"),
        ("2.0.0+b", "draft", "c.yaml"),
    ]
    assert found[0].value is old
    assert found[2].value == manifests["b.yaml"]
    # The versions are kept under the key of their own computation.
    assert context.memo((applied,), lambda: ()) is found
    one = find(context, "Skill", "measure-ph", Version(2, 0, 0))
    assert one is not None
    assert str(one.version) == "2.0.0+b"
    assert find(context, "Skill", "measure-ph", Version(3, 0, 0)) is None
    assert find(context, "Skill", "other", Version(1, 0, 0)) is None
    assert find(context, "Agent", "measure-ph", Version(1, 0, 0)) is None


# --- PGV059 and PGV060 -------------------------------------------------------------------------


def test_a_version_applied_again_with_another_digest_is_reported() -> None:
    old = skill(template="Old.")
    new = skill(template="New.")
    found = check(VERSIONS, {"a.yaml": new}, registry=registry((old, "draft")))
    assert where(found) == [("PGV059", "a.yaml", "/metadata/version")]
    assert told(found) == [
        (
            f"Skill 'measure-ph' 1.0.0 is already applied with the digest"
            f" {manifest_digest(old)}; this one has {manifest_digest(new)}.",
            "Give the changed manifest a new version.",
        )
    ]
    assert check(VERSIONS, {"a.yaml": new}, registry=registry((new, "draft"))) == []
    others = registry((skill("other", template="Old."), "draft"), (skill("1.0.1"), "draft"))
    assert check(VERSIONS, {"a.yaml": new}, registry=others) == []
    as_agent = {**old, "kind": "Agent"}
    assert check(VERSIONS, {"a.yaml": new}, registry=registry((as_agent, "draft"))) == []


def test_a_digest_that_cannot_be_compared_is_not_reported() -> None:
    old = skill(template="Old.")
    in_file = skill(input_type={"$ref": "types/r.schema.json"})
    files = {"types/r.schema.json": b'{"type": "number"}'}
    assert (
        check(VERSIONS, {"a.yaml": in_file}, files=files, registry=registry((old, "draft"))) == []
    )
    inexact = skill(input_type={"type": "integer", "maximum": 9007199254740993})
    assert check(VERSIONS, {"a.yaml": skill()}, registry=registry((inexact, "draft"))) == []
    assert check(VERSIONS, {"a.yaml": inexact}, registry=registry((old, "draft"))) == []


def test_a_version_that_differs_only_in_build_metadata_is_reported() -> None:
    entries = registry((skill(version="1.0.0+b1"), "draft"))
    found = check(VERSIONS, {"a.yaml": skill(version="1.0.0+b2")}, registry=entries)
    assert ("PGV060", "a.yaml", "/metadata/version") in where(found)
    assert (
        "1.0.0+b2 differs from 1.0.0+b1 only in build metadata.",
        "Increase the version.",
    ) in told(found)
    assert check(VERSIONS, {"a.yaml": skill(version="1.0.0+b1")}, registry=entries) == []
    assert check(VERSIONS, {"a.yaml": skill(version="1.0.1")}, registry=entries) == []
    assert check(VERSIONS, {"a.yaml": skill("other", "1.0.0+b2")}, registry=entries) == []


# --- PGV061 ------------------------------------------------------------------------------------


@pytest.mark.parametrize("state", STATES)
@pytest.mark.parametrize("to", STATES)
def test_only_the_transitions_of_the_lifecycle_are_allowed(state: str, to: str) -> None:
    entries = registry((skill(), state), to=("Skill", "measure-ph", "1.0.0", to))
    found = check(VERSIONS, {"a.yaml": skill()}, registry=entries)
    allowed = {
        "draft": {"validated", "retired"},
        "validated": {"verified", "retired"},
        "verified": {"released", "retired"},
        "released": {"deprecated"},
        "deprecated": {"released", "retired"},
        "retired": set[str](),
    }
    if to in allowed[state]:
        assert found == []
        return
    assert where(found) == [("PGV061", "a.yaml", "/metadata/version")]
    fix = (
        f"Move the version only to {', '.join(sorted(allowed[state]))}."
        if allowed[state]
        else "A version that is retired changes its state no more."
    )
    assert told(found) == [(f"The transition from {state} to {to} is not allowed.", fix)]


def test_the_table_of_transitions() -> None:
    assert set(TRANSITIONS) == set(STATES)


def test_a_version_being_applied_is_a_draft() -> None:
    to = ("Skill", "measure-ph", "1.0.0", "released")
    found = check(VERSIONS, {"a.yaml": skill()}, registry=registry(to=to))
    assert told(found) == [
        (
            "The transition from draft to released is not allowed.",
            "Move the version only to retired, validated.",
        )
    ]


@pytest.mark.parametrize(
    "to",
    [
        ("Skill", "measure-ph", "one", "released"),
        ("Skill", "measure-ph", "2.0.0", "released"),
        ("Skill", "other", "1.0.0", "released"),
        ("Skill", "measure-ph", "3.0.0", "released"),
    ],
)
def test_a_transition_of_a_version_not_being_applied_is_not_checked(
    to: tuple[str, str, str, str],
) -> None:
    entries = registry((skill(version="3.0.0"), "draft"), to=to)
    assert check(VERSIONS, {"a.yaml": skill()}, registry=entries) == []
    assert requested_transition(context_of({"a.yaml": skill()})) is None


def test_a_version_a_channel_points_to_is_not_retired() -> None:
    channels: JsonValue = {"processes": {"log": {"stable": "1.0.0"}}}
    manifests: dict[str, JsonValue] = {"a.yaml": process(), "env.yaml": environment(channels)}
    entries = registry((process(), "deprecated"), to=("Process", "log", "1.0.0", "retired"))
    found = check(VERSIONS, manifests, registry=entries)
    assert where(found) == [("PGV061", "a.yaml", "/metadata/version")]
    assert told(found) == [
        (
            "The transition from deprecated to retired is not allowed: a channel of bench"
            " points to it.",
            "Point the channels to another version first.",
        )
    ]
    variants: list[JsonValue] = [
        {"processes": {"log": {"stable": "1.0.1"}}},
        {"processes": {"other": {"stable": "1.0.0"}}},
        {"agents": {"log": {"stable": "1.0.0"}}},
    ]
    for pointers in variants:
        manifests["env.yaml"] = environment(pointers)
        assert check(VERSIONS, manifests, registry=entries) == []


def test_a_version_an_agent_channel_points_to_is_not_retired() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": agent(),
        "env.yaml": environment({"agents": {"reader": {"stable": "1.0.0+x"}}}),
        "other.yaml": environment({"agents": {"reader": {"canary": "1.0.0"}}}, name="lab"),
        "p.yaml": process(),
    }
    entries = registry((agent(), "draft"), to=("Agent", "reader", "1.0.0", "retired"))
    assert told(check(VERSIONS, manifests, registry=entries)) == [
        (
            "The transition from draft to retired is not allowed: a channel of bench, lab"
            " points to it.",
            "Point the channels to another version first.",
        )
    ]


def test_a_skill_has_no_channel_and_can_be_retired() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": skill(),
        "env.yaml": environment({"processes": {"measure-ph": {"stable": "1.0.0"}}}),
    }
    entries = registry((skill(), "draft"), to=("Skill", "measure-ph", "1.0.0", "retired"))
    assert check(VERSIONS, manifests, registry=entries) == []


# --- PGV062 ------------------------------------------------------------------------------------


OPERATOR = closed(vialId={"type": "string"}, operator={"type": "string"})


def test_a_breaking_change_released_within_the_caret_range_is_reported() -> None:
    new = skill(version="1.1.0", input_type=OPERATOR)
    entries = registry(
        (skill(version="1.0.0"), "released"),
        (new, "verified"),
        to=("Skill", "measure-ph", "1.1.0", "released"),
    )
    found = check(VERSIONS, {"a.yaml": new}, registry=entries)
    assert where(found) == [
        ("PGV061", "a.yaml", "/metadata/version"),
        ("PGV062", "a.yaml", "/metadata/version"),
    ]
    why = "the previous input type is not assignable to the new one"
    assert told(found) == [
        (
            f"The transition from verified to released is not allowed: the change from 1.0.0 is"
            f" breaking ({why}).",
            "Release the change as 2.0.0.",
        ),
        (
            f"The change from 1.0.0 is breaking ({why}), but 1.1.0 satisfies ^1.0.0.",
            "Release the change as 2.0.0.",
        ),
    ]


@pytest.mark.parametrize(
    ("old", "new", "breaks"),
    [
        ("1.0.0", "2.0.0", False),
        ("1.0.0", "2.0.0-rc.1", False),
        ("1.0.0", "1.5.0-rc.1", True),
        ("0.3.1", "0.3.2", True),
        ("0.3.1", "0.4.0", False),
        ("0.0.3", "0.0.4", False),
    ],
)
def test_the_caret_range_of_the_previous_version(old: str, new: str, breaks: bool) -> None:
    changed = skill(version=new, input_type=OPERATOR)
    entries = registry(
        (skill(version=old), "released"),
        (changed, "verified"),
        to=("Skill", "measure-ph", new, "released"),
    )
    codes = [d.code for d in check(VERSIONS, {"a.yaml": changed}, registry=entries)]
    assert codes == (["PGV061", "PGV062"] if breaks else [])


def test_a_compatible_change_or_none_to_compare_with_is_released() -> None:
    same = skill(version="1.1.0")
    to = ("Skill", "measure-ph", "1.1.0", "released")
    compatible = registry((skill(version="1.0.0"), "released"), (same, "verified"), to=to)
    assert check(VERSIONS, {"a.yaml": same}, registry=compatible) == []
    changed = skill(version="1.1.0", input_type=OPERATOR)
    unreleased = registry((skill(version="1.0.0"), "verified"), (changed, "verified"), to=to)
    assert check(VERSIONS, {"a.yaml": changed}, registry=unreleased) == []
    deprecated = registry((skill(version="1.0.0"), "deprecated"), (changed, "verified"), to=to)
    assert [d.code for d in check(VERSIONS, {"a.yaml": changed}, registry=deprecated)] == [
        "PGV061",
        "PGV062",
    ]
    to_deprecated = registry(
        (skill(version="1.0.0"), "released"),
        (changed, "released"),
        to=("Skill", "measure-ph", "1.1.0", "deprecated"),
    )
    assert check(VERSIONS, {"a.yaml": changed}, registry=to_deprecated) == []


def test_a_version_that_cannot_be_compared_is_released() -> None:
    to = ("Skill", "measure-ph", "1.1.0", "released")
    changed = skill(version="1.1.0", input_type=OPERATOR)
    invalid: JsonObject = {**skill(version="1.0.0"), "spec": {}}
    entries = registry((invalid, "released"), (changed, "verified"), to=to)
    assert check(VERSIONS, {"a.yaml": changed}, registry=entries) == []
    unprofiled = skill(version="1.0.0", input_type={"type": "string", "pattern": "(a"})
    entries = registry((unprofiled, "released"), (changed, "verified"), to=to)
    assert check(VERSIONS, {"a.yaml": changed}, registry=entries) == []
    broken = skill(version="1.1.0", input_type={"type": "string", "minLength": 3, "maxLength": 2})
    entries = registry((skill(version="1.0.0"), "released"), (broken, "verified"), to=to)
    assert check(VERSIONS, {"a.yaml": broken}, registry=entries) == []


def test_the_previous_version_is_the_highest_released_one_below() -> None:
    entries = registry(
        (skill(version="0.9.0"), "retired"),
        (skill(version="1.0.0"), "deprecated"),
        (skill(version="1.1.0-rc.1"), "released"),
        (skill(version="1.2.0"), "verified"),
        (skill(version="2.0.0"), "released"),
        (skill("other", "1.5.0"), "released"),
        ({**skill(version="1.6.0"), "kind": "Agent"}, "released"),
    )
    context = context_of({}, registry=entries)
    found = previous(context, "Skill", "measure-ph", Version(2, 0, 0))
    assert found is not None
    assert str(found.version) == "1.0.0"
    lowest = previous(context, "Skill", "measure-ph", Version(1, 0, 0))
    assert lowest is not None
    assert str(lowest.version) == "0.9.0"
    assert previous(context, "Skill", "measure-ph", Version(0, 9, 0)) is None


@pytest.mark.parametrize(
    ("version", "following"),
    [(Version(1, 4, 2), "2.0.0"), (Version(0, 3, 1), "0.4.0"), (Version(0, 0, 3), "0.0.4")],
)
def test_the_next_version_a_breaking_change_needs(version: Version, following: str) -> None:
    assert next_version(version) == following


def spec(data: JsonObject, **members: JsonValue) -> JsonObject:
    """Return ``data`` with the members of its ``spec`` replaced."""
    return {**data, "spec": {**data["spec"], **members}}  # type: ignore[dict-item] # a spec is an object


def test_what_makes_a_change_breaking() -> None:
    old = skill()
    assert breaking(old, old) is None
    assert breaking(old, spec(old, input=OPERATOR)) == (
        "the previous input type is not assignable to the new one"
    )
    wider: JsonObject = {**RECORD, "properties": {"vialId": {"type": "string"}, "note": {}}}
    assert breaking(old, spec(old, input=wider)) is None
    assert breaking(old, spec(old, output={"type": "string"})) == (
        "the new output type is not assignable to the previous one"
    )
    assert breaking(old, spec(old, output={"type": "integer"})) is None
    assert breaking(old, spec(old, effects=["network.read", "model.invoke", "database.read"])) == (
        "it has the new effects database.read, network.read"
    )
    assert breaking(old, spec(old, effects=[])) is None
    assert breaking(spec(old, effects=None), spec(old, effects=None)) is None
    assert breaking(spec(old, effects=None), old) == "it has the new effects model.invoke"
    as_agent = {**old, "kind": "Agent"}
    assert breaking(as_agent, spec(as_agent, effects=["network.read"])) is None


def test_an_input_left_out_is_the_closed_empty_object() -> None:
    old = skill()
    del old["spec"]["input"]  # type: ignore[union-attr, arg-type] # a spec is an object
    empty = spec(old, input={"type": "object", "additionalProperties": False})
    assert breaking(old, empty) is None
    assert breaking(empty, old) is None
    assert breaking(old, skill()) == "the previous input type is not assignable to the new one"
    assert breaking(skill(), old) == "the previous input type is not assignable to the new one"


def test_a_type_left_out_or_in_a_file_is_not_compared() -> None:
    old = skill()
    without = spec(old)
    del without["spec"]["output"]  # type: ignore[union-attr, arg-type] # a spec is an object
    assert breaking(old, without) is None
    assert breaking(without, old) is None
    in_file = spec(old, input={"$ref": "types/r.schema.json"})
    assert breaking(in_file, spec(old, input=OPERATOR)) is None
    assert breaking(old, in_file) is None


NUMBER: JsonObject = {"description": "Failed.", "payload": {"type": "number"}}


def test_what_makes_a_change_of_error_types_breaking() -> None:
    old = process(errors={"jammed": NUMBER})
    assert breaking(old, old) is None
    assert breaking(process(), process(errors={"jammed": NUMBER})) == (
        "it can fail with the new error type 'jammed'"
    )
    assert breaking(old, process()) is None
    retyped = process(errors={"jammed": {"description": "x", "payload": {"type": "string"}}})
    assert breaking(old, retyped) == (
        "the payload of the error type 'jammed' is not assignable to the previous one"
    )
    narrower = process(errors={"jammed": {"description": "x", "payload": {"type": "integer"}}})
    assert breaking(old, narrower) is None
    bare = process(errors={"jammed": {"description": "x"}})
    assert breaking(old, bare) is None
    assert breaking(bare, old) is None
    in_file = process(errors={"jammed": {"description": "x", "payload": {"$ref": "e.json"}}})
    assert breaking(in_file, retyped) is None
    assert breaking(retyped, in_file) is None


def test_a_changed_process_is_reported_through_its_error_types() -> None:
    new = process("1.1.0", errors={"jammed": NUMBER})
    entries = registry(
        (process("1.0.0"), "released"),
        (new, "verified"),
        to=("Process", "log", "1.1.0", "released"),
    )
    found = check(["PGV062"], {"a.yaml": new}, registry=entries)
    assert told(found) == [
        (
            "The change from 1.0.0 is breaking (it can fail with the new error type 'jammed'),"
            " but 1.1.0 satisfies ^1.0.0.",
            "Release the change as 2.0.0.",
        )
    ]


# --- PGV063 and PGV064 -------------------------------------------------------------------------


BENCH = Environment("bench")
STABLE: JsonValue = {"processes": {"log": {"stable": "1.0.0"}}}


def channels(state: str | None, *extra: tuple[str, JsonValue]) -> list[tuple[str, str, str]]:
    manifests: dict[str, JsonValue] = {"p.yaml": process(), "env.yaml": environment(STABLE)}
    manifests.update(extra)
    versions = () if state is None else ((process(), state),)
    entries = registry(*versions)
    found = check(CHANNELS, manifests, environment=BENCH, registry=entries)
    return [(d.code, d.severity, d.message) for d in found]


def test_a_channel_points_to_a_released_version() -> None:
    assert channels("released") == []


def test_only_the_environment_of_the_package_meant_is_checked() -> None:
    """A dependency may have one of the same name; without a package, every one is checked."""

    def files(root: str) -> dict[str, bytes]:
        metadata: JsonObject = {"name": root, "version": "1.0.0"}
        descriptor: JsonObject = {"apiVersion": API, "kind": "Package", "metadata": metadata}
        manifests = {
            "processgrid.yaml": {**descriptor, "spec": {}},
            "manifests/p.yaml": process(),
            "manifests/env.yaml": environment(STABLE),
        }
        return {path: dump_json(value).encode() for path, value in manifests.items()}

    def found(meant: Environment) -> list[str | None]:
        world = World.from_packages(
            {root: files(root) for root in ("lab", "tools")}, environment=meant, registry=registry()
        )
        context, _ = accept(world, schema_set())
        sources = [manifest.source for manifest, *_ in pointers_of_environment(context)]
        assert sources == [manifest.source for manifest in checked(context)]
        return list(sources)

    both = ["lab/manifests/env.yaml", "tools/manifests/env.yaml"]
    assert found(Environment("bench")) == both
    assert found(Environment("bench", package="tools")) == both[1:]
    assert found(Environment("bench", package="lab")) == both[:1]
    assert found(Environment("bench", package="other")) == []
    assert found(Environment("other", package="lab")) == []


def test_a_channel_to_a_deprecated_version_is_warned_about() -> None:
    found = check(
        CHANNELS,
        {"p.yaml": process(), "env.yaml": environment(STABLE)},
        environment=BENCH,
        registry=registry((process(), "deprecated")),
    )
    assert where(found) == [("PGV064", "env.yaml", "/spec/channels/processes/log/stable")]
    assert found[0].severity == "warning"
    assert told(found) == [
        (
            "The channel 'stable' of 'log' points to the deprecated version 1.0.0.",
            "Point the channel to a released version.",
        )
    ]


UNRELEASED = "is released, or verified where the policy allows unreleased versions"


@pytest.mark.parametrize("state", ["draft", "validated", "verified", "retired"])
def test_a_channel_to_a_version_that_is_not_released_is_reported(state: str) -> None:
    found = check(
        CHANNELS,
        {"p.yaml": process(), "env.yaml": environment(STABLE)},
        environment=BENCH,
        registry=registry((process(), state)),
    )
    assert where(found) == [("PGV063", "env.yaml", "/spec/channels/processes/log/stable")]
    assert found[0].severity == "error"
    assert told(found) == [
        (
            f"The channel 'stable' of 'log' cannot point to 1.0.0: it is {state}.",
            f"Point the channel to a version that {UNRELEASED}.",
        )
    ]


def test_a_channel_to_a_version_being_applied_points_to_a_draft() -> None:
    assert channels(None) == [
        ("PGV063", "error", "The channel 'stable' of 'log' cannot point to 1.0.0: it is draft.")
    ]


def test_a_channel_to_a_version_that_does_not_exist_is_reported() -> None:
    found = check(
        CHANNELS,
        {"env.yaml": environment({"agents": {"reader": {"canary": "2.0.0"}}})},
        environment=BENCH,
        registry=registry((agent(), "released")),
    )
    assert where(found) == [("PGV063", "env.yaml", "/spec/channels/agents/reader/canary")]
    assert told(found) == [
        (
            "The channel 'canary' of 'reader' cannot point to 2.0.0: it does not exist.",
            "Point the channel to a version that exists.",
        )
    ]


def test_a_policy_that_allows_unreleased_versions_lets_a_channel_point_to_a_verified_one() -> None:
    allowing = ("policy.yaml", policy(["dev", "bench"], unreleased=True))
    assert channels("verified", allowing) == []
    assert channels("draft", allowing) != []
    assert channels("verified", ("policy.yaml", policy(["bench"], unreleased=False))) != []
    assert channels("verified", ("policy.yaml", policy(["dev"], unreleased=True))) != []
    assert channels("verified", ("other.yaml", environment({}, name="p"))) != []


def test_only_a_policy_of_the_package_of_the_environment_applies() -> None:
    descriptor: JsonObject = {
        "apiVersion": API,
        "kind": "Package",
        "metadata": {"name": "lab", "version": "1.0.0"},
        "spec": {},
    }
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": descriptor,
        "lab/p.yaml": process(),
        "lab/env.yaml": environment(STABLE),
        "other/processgrid.yaml": {**descriptor, "metadata": {"name": "o", "version": "1.0.0"}},
        "other/policy.yaml": policy(["bench"], unreleased=True),
    }
    entries = registry((process(), "verified"))
    found = check(CHANNELS, manifests, environment=BENCH, registry=entries)
    assert where(found) == [("PGV063", "lab/env.yaml", "/spec/channels/processes/log/stable")]
    manifests["lab/policy.yaml"] = manifests.pop("other/policy.yaml")
    assert check(CHANNELS, manifests, environment=BENCH, registry=entries) == []


def test_only_the_environment_checked_for_is_checked() -> None:
    manifests: dict[str, JsonValue] = {
        "env.yaml": environment(STABLE, name="lab"),
        "p.yaml": process(),
    }
    assert check(CHANNELS, manifests, environment=BENCH, registry=registry()) == []
    assert check(CHANNELS, manifests, registry=registry()) == []
    assert list(pointers_of_environment(context_of(manifests))) == []
    manifests["one.yaml"] = environment(STABLE)
    found = check(CHANNELS, manifests, environment=BENCH, registry=registry())
    assert where(found) == [("PGV063", "one.yaml", "/spec/channels/processes/log/stable")]


def test_a_channel_to_no_version_at_all_points_to_one_that_does_not_exist() -> None:
    # The schema of an environment admits versions only; the state is asked of any text.
    context = context_of({"p.yaml": process()}, registry=registry((process(), "released")))
    assert state_of(context, "Process", "log", "latest") is None
    assert state_of(context, "Process", "log", "1.0.0") == "released"


ROLLOUT: JsonObject = {
    "version": "1.0.0",
    "canary": {"version": "1.1.0", "percentage": 10},
    "shadow": "1.2.0",
}
POSITIONS = {"version": "/version", "canary": "/canary/version", "shadow": "/shadow"}


def rollout_schemas() -> SchemaSet:
    """Return the schemas, with a channel that may point to a rollout: a version with a canary and
    a shadow, as later releases of the specification write it."""
    files = {path: _spec.read(path) for path in _spec.files()}
    environment_schema = copy.deepcopy(files[ENVIRONMENT_SCHEMA])
    assert isinstance(environment_schema, dict)
    definitions = environment_schema["$defs"]
    assert isinstance(definitions, dict)
    pointers = definitions["pointers"]
    assert isinstance(pointers, dict)
    version: JsonObject = {"$ref": "common/version.schema.json"}
    pointers["additionalProperties"] = {
        "anyOf": [
            version,
            {
                "type": "object",
                "properties": {
                    "version": version,
                    "canary": {
                        "type": "object",
                        "properties": {"version": version, "percentage": {"type": "number"}},
                        "required": ["version", "percentage"],
                        "additionalProperties": False,
                    },
                    "shadow": version,
                },
                "required": ["version"],
                "additionalProperties": False,
            },
        ]
    }
    files[ENVIRONMENT_SCHEMA] = environment_schema
    return SchemaSet(files)


ENVIRONMENT_SCHEMA = "schemas/environment.schema.json"
ROLLOUT_SCHEMAS = rollout_schemas()


def rollout_findings(
    states: dict[str, str | None], pointer: JsonValue = ROLLOUT
) -> list[tuple[str, str | None, str, str]]:
    """Check a rollout whose versions, by position, are in ``states`` (``None``: none such)."""
    versions = {"version": "1.0.0", "canary": "1.1.0", "shadow": "1.2.0"}
    registered = tuple(
        (process(versions[position]), state)
        for position, state in states.items()
        if state is not None
    )
    manifests: dict[str, JsonValue] = {
        "p.yaml": process(),
        "env.yaml": environment({"processes": {"log": {"stable": pointer}}}),
    }
    rules = [registered for registered in discover() if registered.code in CHANNELS]
    found = validate(
        world(manifests, environment=BENCH, registry=registry(*registered)), ROLLOUT_SCHEMAS, rules
    )
    return [(d.code, d.pointer, d.severity, d.message) for d in found]


@pytest.mark.parametrize("position", ["version", "canary", "shadow"])
@pytest.mark.parametrize(
    ("state", "code", "reason"),
    [
        ("draft", "PGV063", "cannot point to {version}: it is draft."),
        (None, "PGV063", "cannot point to {version}: it does not exist."),
        ("deprecated", "PGV064", "points to the deprecated version {version}."),
    ],
)
def test_each_version_of_a_rollout_is_checked_where_it_is(
    position: str, state: str | None, code: str, reason: str
) -> None:
    states: dict[str, str | None] = dict.fromkeys(POSITIONS, "released")
    states[position] = state
    if position == "version" and state is None:
        # The process of the manifests is 1.0.0: what does not exist is another version.
        pointer: JsonObject = {**ROLLOUT, "version": "0.9.0"}
        version = "0.9.0"
    else:
        pointer = ROLLOUT
        version = {"version": "1.0.0", "canary": "1.1.0", "shadow": "1.2.0"}[position]
    found = rollout_findings(states, pointer)
    at = "/spec/channels/processes/log/stable" + POSITIONS[position]
    severity = "warning" if code == "PGV064" else "error"
    assert found == [
        (code, at, severity, f"The channel 'stable' of 'log' {reason.format(version=version)}")
    ]


def test_a_rollout_of_released_versions_is_allowed() -> None:
    assert rollout_findings(dict.fromkeys(POSITIONS, "released")) == []
    alone: JsonObject = {"version": "1.0.0"}
    assert rollout_findings({"version": "released"}, alone) == []
    assert rollout_findings({"version": "deprecated"}, alone) == [
        (
            "PGV064",
            "/spec/channels/processes/log/stable/version",
            "warning",
            "The channel 'stable' of 'log' points to the deprecated version 1.0.0.",
        )
    ]


def test_a_rollout_names_each_wrong_version() -> None:
    found = rollout_findings({"version": "released", "canary": "draft", "shadow": None})
    assert [(code, at) for code, at, _, _ in found] == [
        ("PGV063", "/spec/channels/processes/log/stable/canary/version"),
        ("PGV063", "/spec/channels/processes/log/stable/shadow"),
    ]


@pytest.mark.parametrize(
    ("pointed", "versions"),
    [
        ("1.0.0", [("", "1.0.0")]),
        ({"version": "1.0.0"}, [("/version", "1.0.0")]),
        (ROLLOUT, [("/version", "1.0.0"), ("/canary/version", "1.1.0"), ("/shadow", "1.2.0")]),
        ({"version": "1.0.0", "shadow": "1.2.0"}, [("/version", "1.0.0"), ("/shadow", "1.2.0")]),
        ({"canary": {"percentage": 5}}, []),
        ({"canary": "1.1.0"}, []),
    ],
)
def test_the_versions_a_channel_points_to(
    pointed: JsonValue, versions: list[tuple[str, str]]
) -> None:
    at = "/spec/channels/processes/log/stable"
    assert channel_versions(at, pointed) == [(at + where, text) for where, text in versions]


def test_a_channel_with_a_rollout_is_one_channel_with_a_pointer_for_each_version() -> None:
    log: JsonObject = {"stable": ROLLOUT, "next": "1.1.0"}
    manifests: dict[str, JsonValue] = {
        "p.yaml": process(),
        "q.yaml": process("1.1.0"),
        "env.yaml": environment({"processes": {"log": log}}),
    }
    context, _ = accept(world(manifests), ROLLOUT_SCHEMAS)
    bench = next(m for m in context.manifests if m.kind == "Environment")
    at = "/spec/channels/processes/log/"
    found = [
        (p.pointer, p.channel, None if p.target is None else p.target.source)
        for p in channel_pointers(context, bench)
    ]
    assert found == [
        (at + "stable/version", "stable", "p.yaml"),
        (at + "stable/canary/version", "stable", "q.yaml"),
        (at + "stable/shadow", "stable", None),
        (at + "next", "next", "q.yaml"),
    ]
    assert channels_of(context, bench, "Process", "log") == ["stable", "next"]
