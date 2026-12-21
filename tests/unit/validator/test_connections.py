"""The rules of connections, secrets and effects, and what they rest on: declarations, calls and
the environment checked for."""

from decimal import Decimal

import pytest
from tests.unit.validator.kinds_worlds import (
    MODEL,
    SCHEMAS,
    agent,
    call,
    check,
    code,
    composite,
    connection,
    context_of,
    element,
    environment,
    metric,
    model_connection,
    package,
    policy,
    process,
    prompt,
    remote,
    said,
    suite,
    trigger,
    where,
    world,
)

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, Fix, Replacement
from processgrid.core.validator import Environment, Link
from processgrid.core.validator.calls import effects_of, needs_of, reachable_skills
from processgrid.core.validator.context import Context
from processgrid.core.validator.deployment import (
    channels_of,
    checked,
    condition_sources,
    pointers,
    policies,
    principals,
    suites,
)
from processgrid.core.validator.engine import accept
from processgrid.core.validator.extensions import (
    available,
    closest,
    distance,
    is_closed_record,
    is_record,
    type_root,
    validate,
)
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.rules import connections, effects
from processgrid.core.validator.values import items, member, spec_of, text

BENCH = Environment("bench")
FREEZER: JsonObject = {
    "description": "A freezer.",
    "configuration": {
        "type": "object",
        "properties": {"unit": {"type": "string"}, "port": {"type": "integer", "maximum": 9}},
        "required": ["unit"],
        "additionalProperties": False,
    },
    "secrets": {
        "pin": {"description": "The code.", "required": True},
        "token": {"description": "A token."},
    },
}


def lab(**spec: JsonValue) -> JsonObject:
    """Return the descriptor of the package ``lab``, which declares ``lab/freezer``."""
    return package("lab", connectionTypes={"lab/freezer": FREEZER}, **spec)


def manifest(context: Context, source: str) -> Manifest:
    return next(m for m in context.manifests if m.source == source)


# --- Declarations --------------------------------------------------------------------------------


def test_a_manifest_sees_the_declarations_of_its_package_and_its_direct_dependencies() -> None:
    context = context_of(
        {
            "lab/processgrid.yaml": package(
                "lab", dependencies={"tools": "^1", "lab": "^1"}, effects=EFFECTS("lab/a.b")
            ),
            "lab/s.yaml": code("s"),
            "tools/processgrid.yaml": package("tools", effects=EFFECTS("tools/c.d")),
            "tools/s.yaml": code("t"),
            "free.yaml": code("free"),
        }
    )
    seen = available(context, manifest(context, "lab/s.yaml"), "effects")
    assert seen is not None
    assert sorted(seen) == ["lab/a.b", "tools/c.d"]
    declaration = seen["tools/c.d"]
    assert (declaration.name, declaration.holder.source) == ("tools/c.d", "tools/processgrid.yaml")
    assert declaration.pointer == "/spec/effects/tools~1c.d"
    assert declaration.value == {"description": "Does."}
    assert available(context, manifest(context, "tools/s.yaml"), "effects") == {
        "tools/c.d": seen["tools/c.d"]
    }
    assert available(context, manifest(context, "free.yaml"), "adapters") == {}
    with pytest.raises(ValueError, match="no package declares 'skills'"):
        available(context, manifest(context, "free.yaml"), "skills")


def EFFECTS(name: str) -> JsonValue:  # noqa: N802 - a constant-like maker of a declaration map
    return {name: {"description": "Does."}}


def test_what_a_manifest_sees_is_unknown_when_its_package_is_not_known() -> None:
    rejected: dict[str, JsonValue] = {
        "lab/processgrid.yaml": {**package("lab"), "spec": {"other": 1}}
    }
    context = context_of({"lab/s.yaml": code("s")})
    assert available(context, manifest(context, "lab/s.yaml"), "effects") == {}
    found, _ = accept(world({**rejected, "lab/s.yaml": code("s")}), SCHEMAS)
    assert available(found, manifest(found, "lab/s.yaml"), "effects") is None
    unselected = context_of(
        {"lab/processgrid.yaml": package("lab", dependencies={"tools": "^2"}), "lab/s.yaml": code()}
    )
    assert available(unselected, manifest(unselected, "lab/s.yaml"), "effects") is None


def test_the_closest_name_differs_by_at_most_a_third_of_its_characters() -> None:
    assert closest("network.raed", ["network.read", "network.write"]) == "network.read"
    assert closest("abc", ["abd", "abc"]) == "abc"
    assert closest("abcdef", ["abcxyz"]) is None
    assert closest("abcdef", ["abcdxy", "abcdey"]) == "abcdey"
    assert closest("abc", ["xbc", "ayc"]) == "xbc"
    assert closest("ab", ["abc"]) == "abc"
    assert closest("abcdefghi", ["abcdef"]) == "abcdef"
    assert closest("abc", []) is None


@pytest.mark.parametrize(
    ("first", "second", "apart"),
    [
        ("", "", 0),
        ("", "abc", 3),
        ("abc", "", 3),
        ("abc", "bc", 1),
        ("bc", "abc", 1),
        ("ab", "ba", 2),
        ("kitten", "sitting", 3),
    ],
)
def test_the_distance_of_two_names_counts_the_characters_changed(
    first: str, second: str, apart: int
) -> None:
    assert distance(first, second) == apart


TYPE_AT = "/spec/connectionTypes/lab~1freezer/configuration"


def typed(configuration: JsonValue) -> JsonObject:
    return package(
        "lab",
        connectionTypes={"lab/freezer": {"description": "A.", "configuration": configuration}},
    )


def root_of(configuration: JsonValue, files: dict[str, bytes | Link] | None = None) -> object:
    manifests = {"lab/processgrid.yaml": typed(configuration), "lab/types/m.schema.json": code()}
    context = context_of(manifests, files=files)
    found = type_root(context, manifest(context, "lab/processgrid.yaml"), TYPE_AT)
    return None if found is None else (found.schema, found.pointer)


RECORD: JsonObject = {"type": "object", "properties": {}, "additionalProperties": False}


def test_the_root_of_a_type_is_found_through_its_references() -> None:
    assert root_of(RECORD) == (RECORD, TYPE_AT)
    chained: JsonValue = {"$defs": {"A": {"$ref": "#/$defs/B"}, "B": RECORD}, "$ref": "#/$defs/A"}
    assert root_of(chained) == (RECORD, TYPE_AT + "/$defs/B")
    files: dict[str, bytes | Link] = {
        "lab/types/a.schema.json": b'{"$defs": {"A": {"$ref": "b.schema.json"}}}',
        "lab/types/b.schema.json": b'{"type": "object", "properties": {},'
        b' "additionalProperties": false}',
    }
    assert root_of({"$ref": "types/a.schema.json#/$defs/A"}, files) == (RECORD, None)
    union: JsonValue = {
        "anyOf": [
            {"$ref": "types/b.schema.json"},
            {"type": "array", "prefixItems": [{"$ref": "#/$defs/N"}], "items": False},
        ],
        "$defs": {"N": {"type": "null"}},
    }
    # The root is the type itself, with the schema of the file carried among its definitions.
    carried: JsonValue = {
        "anyOf": [{"$ref": "#/$defs/file0"}, union["anyOf"][1]],  # type: ignore[call-overload,index]
        "$defs": {"N": {"type": "null"}, "file0": RECORD},
    }
    assert root_of(union, files) == (carried, TYPE_AT)
    # A value that looks like a reference, but is not a schema, is not followed.
    missing: JsonValue = {"$ref": "types/missing.schema.json"}
    looking: list[JsonValue] = [
        {**RECORD, "default": {"a": missing}},
        {**RECORD, "default": missing},
        {"type": "string", "examples": [missing]},
    ]
    for data in looking:
        assert root_of(data, files) == (data, TYPE_AT), data
    # A type the profile rejects is not used.
    assert root_of({"type": "string", "minLength": 2, "maxLength": 1}) is None


def test_a_type_whose_files_cannot_be_used_has_no_root() -> None:
    files: dict[str, bytes | Link] = {
        "lab/types/a.schema.json": b'{"$ref": "b.schema.json"}',
        "lab/types/b.schema.json": b'{"$ref": "a.schema.json"}',
        "lab/types/c.schema.json": b'{"$defs": {}}',
        "lab/types/text.schema.json": b"not json",
        "lab/types/open.schema.json": b'{"type": "object"}',
        "lab/types/bounds.schema.json": b'{"type": "string", "minLength": 2, "maxLength": 1}',
        "outside.schema.json": b'{"type": "string"}',
    }
    for reference in (
        "types/a.schema.json",
        "types/c.schema.json#/$defs/missing",
        "types/missing.schema.json",
        "types/text.schema.json",
        "types/open.schema.json",
        "types/m.schema.json",
        "types/bounds.schema.json",
        "../outside.schema.json",
        "../../outside.schema.json",
    ):
        assert root_of({"$ref": reference}, files) is None, reference
    # Every reference is followed, in a member, an item or a schema of its own.
    referring: list[JsonValue] = [
        {"type": "array", "items": {"$ref": "types/missing.schema.json"}},
        {"anyOf": [{"type": "null"}, {"$ref": "types/missing.schema.json"}]},
        {**RECORD, "properties": {"a": {"$ref": "types/missing.schema.json"}}},
        {"$ref": "#/$defs/A", "$defs": {"A": RECORD, "B": {"$ref": "types/missing.schema.json"}}},
    ]
    for schema in referring:
        assert root_of(schema, files) is None, schema
    # Without the files of the package, a reference to a file is not followed.
    assert root_of({"$ref": "types/c.schema.json"}) is None


def test_a_value_is_validated_against_a_type_of_a_declaration() -> None:
    files: dict[str, bytes | Link] = {"lab/k.schema.json": b'{"type": "integer"}'}
    context = context_of({"lab/processgrid.yaml": typed({"$ref": "k.schema.json"})}, files=files)
    holder = manifest(context, "lab/processgrid.yaml")
    assert validate(context, holder, TYPE_AT, 3) == ()
    found = validate(context, holder, TYPE_AT, "x")
    assert [(d.code, d.pointer) for d in found or ()] == [("PGS002", "")]
    without = context_of({"lab/processgrid.yaml": typed({"$ref": "k.schema.json"})})
    assert validate(without, manifest(without, "lab/processgrid.yaml"), TYPE_AT, 3) is None


def test_a_record_has_a_boolean_additional_properties_and_a_closed_record_false() -> None:
    assert is_record(RECORD)
    assert is_closed_record(RECORD)
    assert is_record({**RECORD, "additionalProperties": True})
    assert not is_closed_record({**RECORD, "additionalProperties": True})
    assert not is_record({"type": "object", "additionalProperties": {"type": "string"}})
    assert not is_record({"type": "string"})
    assert not is_record({"type": "object"})
    assert not is_record(True)
    assert not is_closed_record({"type": "array", "additionalProperties": False})


# --- Calls ---------------------------------------------------------------------------------------


def test_the_members_of_a_manifest_are_read_whatever_they_hold() -> None:
    assert member({"a": {"b": 1}}, "a") == {"b": 1}
    assert member({"a": 1}, "a") == {}
    assert member([1], "a") == {}
    assert text({"a": "x"}, "a") == "x"
    assert text({"a": 1}, "a") is None
    assert text("a", "a") is None
    assert items({"a": [1]}, "a") == [1]
    assert items({"a": 1}, "a") == []
    assert items([1], "a") == []


def test_an_agent_and_a_process_have_the_effects_and_needs_of_what_they_call() -> None:
    context = context_of(
        {
            "ask.yaml": prompt("ask", effects=["model.invoke", "network.read"]),
            "store.yaml": code("store", effects=["database.write"], connections={"db": "lab/db"}),
            "reader.yaml": agent(
                "reader", skills=["ask@^1", "missing@^1"], guardrails=["store@^1"]
            ),
            "chain.yaml": composite("chain", [element("a", "store@^1")], connections={"x": "t"}),
            "intake.yaml": process(
                "intake",
                call("agent", "reader@^1"),
                call("skill", "chain@^1"),
                call("skill", "intake@^1"),
                call("skill", "late@^1"),
            ),
            "late.yaml": code("late"),
            "plain.yaml": process("plain", call("skill", "store@^1")),
            "solo.yaml": agent("solo", skills=["store@^1"]),
            "ping.yaml": agent("ping", skills=["pong@^1"]),
            "pong.yaml": agent("pong", skills=["ping@^1"]),
        }
    )
    reader = effects_of(context, manifest(context, "reader.yaml"))
    assert reader.effects == {"model.invoke", "network.read", "database.write"}
    assert reader.complete is False
    intake = effects_of(context, manifest(context, "intake.yaml"))
    assert intake.effects == {"model.invoke", "network.read", "database.write"}
    assert intake.complete is False
    solo = effects_of(context, manifest(context, "solo.yaml"))
    assert (solo.effects, solo.complete) == (frozenset({"model.invoke", "database.write"}), True)
    # A cycle of calls adds nothing once it comes back.
    ping = effects_of(context, manifest(context, "ping.yaml"))
    assert (ping.effects, ping.complete) == (frozenset({"model.invoke"}), True)
    ping_needs = needs_of(context, manifest(context, "ping.yaml"))
    assert [(n.name, n.manifest.name) for n in ping_needs.needs] == [
        ("model", "ping"),
        ("model", "pong"),
    ]
    assert ping_needs.complete is True
    plain = effects_of(context, manifest(context, "plain.yaml"))
    assert (plain.effects, plain.complete) == (frozenset({"database.write"}), True)
    chain = effects_of(context, manifest(context, "chain.yaml"))
    assert (chain.effects, chain.complete) == (frozenset(), True)
    needs = needs_of(context, manifest(context, "intake.yaml"))
    assert [(n.name, n.type, n.manifest.name) for n in needs.needs] == [
        ("model", "model-provider", "reader"),
        ("model", "model-provider", "ask"),
        ("db", "lab/db", "store"),
        ("x", "t", "chain"),
    ]
    assert needs.names() == ["model", "db", "x"]
    assert needs.complete is False
    plain_needs = needs_of(context, manifest(context, "plain.yaml"))
    assert (plain_needs.names(), plain_needs.complete) == (["db"], True)
    order = reachable_skills(context, manifest(context, "intake.yaml"))
    assert [m.name for m in order] == ["ask", "store", "chain", "late"]
    assert [m.name for m in reachable_skills(context, manifest(context, "ping.yaml"))] == []
    assert [m.name for m in reachable_skills(context, manifest(context, "ask.yaml"))] == ["ask"]


def test_a_manifest_of_another_kind_makes_no_call_and_needs_its_own_connections_only() -> None:
    context = context_of({"c.yaml": model_connection(), "t.yaml": code("t", connections=MODEL)})
    assert effects_of(context, manifest(context, "c.yaml")).effects == frozenset()
    assert needs_of(context, manifest(context, "c.yaml")).needs == ()
    assert spec_of(manifest(context, "c.yaml"))["type"] == "model-provider"
    assert needs_of(context, manifest(context, "t.yaml")).names() == ["model"]


# --- The environment checked for -----------------------------------------------------------------


def test_the_environment_checked_for_is_the_one_the_context_names() -> None:
    manifests = {"bench.yaml": environment("bench"), "prod.yaml": environment("prod")}
    assert checked(context_of(manifests)) == ()
    found = checked(context_of(manifests, environment=BENCH))
    assert [m.source for m in found] == ["bench.yaml"]


def test_a_channel_points_to_the_version_it_names() -> None:
    context = context_of(
        {
            "intake.yaml": process("intake"),
            "reader.yaml": agent("reader"),
            "bench.yaml": environment(
                "bench",
                channels={
                    "processes": {"intake": {"stable": "1.0.0", "canary": "2.0.0"}},
                    "agents": {"reader": {"stable": "1.0.0+build"}, "nobody": {"stable": "1.0.0"}},
                },
            ),
        }
    )
    bench = manifest(context, "bench.yaml")
    found = [
        (p.pointer, p.kind, p.name, p.channel, None if p.target is None else p.target.source)
        for p in pointers(context, bench)
    ]
    assert found == [
        ("/spec/channels/processes/intake/stable", "Process", "intake", "stable", "intake.yaml"),
        ("/spec/channels/processes/intake/canary", "Process", "intake", "canary", None),
        ("/spec/channels/agents/reader/stable", "Agent", "reader", "stable", "reader.yaml"),
        ("/spec/channels/agents/nobody/stable", "Agent", "nobody", "stable", None),
    ]
    assert channels_of(context, bench, "Process", "intake") == ["stable", "canary"]
    assert channels_of(context, bench, "Agent", "intake") == []


def test_what_runs_in_an_environment_comes_from_its_own_package() -> None:
    context = context_of(
        {
            "lab/processgrid.yaml": package("lab"),
            "lab/reader.yaml": agent("reader"),
            "lab/judge.yaml": prompt("judge"),
            "lab/bench.yaml": environment(
                "bench", channels={"agents": {"reader": {"stable": "1.0.0"}}}
            ),
            "lab/applies.yaml": policy(
                "applies",
                ["bench"],
                evaluation={"suites": ["accuracy", "unpointed", "nowhere", "speed"]},
                drift={
                    "suite": "accuracy",
                    "metrics": ["m"],
                    "window": "1d",
                    "maxDrift": Decimal("0.1"),
                },
            ),
            "lab/elsewhere.yaml": policy(
                "elsewhere", ["prod"], evaluation={"suites": ["accuracy"]}
            ),
            "lab/accuracy.yaml": suite(
                "accuracy", "reader@^1", metrics={"m": metric("deterministic", "judge@^1")}
            ),
            "lab/unpointed.yaml": suite("unpointed", "reader@^2", metrics={}),
            "lab/speed.yaml": suite("speed", "reader@^1"),
            "lab/poll.yaml": trigger(
                "poll",
                "condition",
                source={"uses": "judge@^1", "with": {}},
                interval="1m",
                condition="${ true }",
            ),
            "lab/manual.yaml": trigger("manual", "manual"),
            "other/processgrid.yaml": package("other"),
            "other/foreign.yaml": policy("foreign", ["bench"], evaluation={"suites": ["accuracy"]}),
        }
    )
    bench = manifest(context, "lab/bench.yaml")
    assert [p.name for p in policies(context, bench)] == ["applies"]
    assert [s.name for s in suites(context, bench)] == ["accuracy", "speed"]
    assert [(s.name, t) for s, t in condition_sources(context, bench)] == [("judge", "poll")]


def test_the_principals_of_an_environment_are_its_list_or_else_its_hosts() -> None:
    listed: dict[str, JsonValue] = {"bench.yaml": environment("bench", principals=["user:a"])}
    unlisted: dict[str, JsonValue] = {"bench.yaml": environment("bench")}
    host = Environment("bench", principals=frozenset({"user:b"}))
    cases: tuple[tuple[dict[str, JsonValue], Environment | None, set[str]], ...] = (
        (listed, host, {"user:a"}),
        (unlisted, host, {"user:b"}),
        (unlisted, None, set()),
    )
    for manifests, given, expected in cases:
        context = context_of(manifests, environment=given)
        assert principals(context, manifest(context, "bench.yaml")) == expected


# --- Connections and secrets ---------------------------------------------------------------------


def test_a_connection_type_is_built_in_or_declared_by_an_available_package() -> None:
    found = check(
        connections,
        {
            "lab/processgrid.yaml": lab(),
            "lab/a.yaml": connection("a", "lab/freezer", configuration={"unit": "u"}, secrets=PIN),
            "lab/b.yaml": connection("b", "lab/fridge"),
            "lab/c.yaml": code("c", connections={"m": "model-provider", "f": "lab/fridge"}),
            "free.yaml": connection("free", "lab/freezer"),
        },
    )
    assert where(found) == [
        ("PGV037", "free.yaml", "/spec/type"),
        ("PGV037", "lab/b.yaml", "/spec/type"),
        ("PGV037", "lab/c.yaml", "/spec/connections/f"),
    ]
    assert said(found)[1] == (
        "PGV037",
        "The connection type 'lab/fridge' is not declared by an available package.",
        "Depend on the package that declares 'lab/fridge', or use a declared type:"
        " model-provider, lab/freezer.",
    )
    assert said(found)[0][2] == (
        "Depend on the package that declares 'lab/freezer', or use a declared type: model-provider."
    )


PIN: JsonObject = {"pin": {"secret": "freezer/pin"}}


def test_an_unknown_package_reports_no_connection_type() -> None:
    manifests = {
        "lab/processgrid.yaml": package("lab", dependencies={"tools": "^1"}),
        "lab/b.yaml": connection("b", "lab/fridge"),
    }
    assert check(connections, manifests) == []


def test_a_configuration_is_valid_against_the_schema_of_its_type() -> None:
    found = check(
        connections,
        {
            "lab/processgrid.yaml": lab(),
            "lab/a.yaml": connection("a", "lab/freezer", configuration={"port": 10}, secrets=PIN),
            "lab/b.yaml": connection("b", "lab/freezer", secrets=PIN),
            "lab/c.yaml": connection("c", "lab/freezer", configuration={"unit": "u"}, secrets=PIN),
            "lab/m.yaml": connection("m", "model-provider", configuration={"provider": "x"}),
            "lab/n.yaml": connection("n", "model-provider"),
            "lab/o.yaml": model_connection("o"),
        },
    )
    assert where([d for d in found if d.code == "PGV038"]) == [
        ("PGV038", "lab/a.yaml", "/spec/configuration"),
        ("PGV038", "lab/a.yaml", "/spec/configuration/port"),
        ("PGV038", "lab/b.yaml", "/spec"),
        ("PGV038", "lab/m.yaml", "/spec/configuration"),
        ("PGV038", "lab/n.yaml", "/spec"),
    ]
    by = {(d.source, d.pointer): d for d in found}
    port = by[("lab/a.yaml", "/spec/configuration/port")]
    assert port.message == (
        "The configuration is not valid for 'lab/freezer': Number is out of range:"
        " 10 is greater than the maximum 9."
    )
    assert port.fix == Fix("Write the configuration as the schema of 'lab/freezer' requires.")
    assert by[("lab/b.yaml", "/spec")].message == (
        "The configuration is not valid for 'lab/freezer': Required property is missing:"
        ' the required members ["unit"] are missing.'
    )
    assert by[("lab/n.yaml", "/spec")].message == (
        "The configuration is not valid for 'model-provider': Required property is missing:"
        ' the required members ["provider", "model"] are missing.'
    )


def test_a_fix_of_a_configuration_is_the_fix_of_its_violation_when_it_has_one() -> None:
    plain = Diagnostic(code="PGS001", severity="error", pointer="", message="m")
    fixed = Diagnostic(code="PGS005", severity="error", pointer="", message="m", fix=Fix("Do."))
    assert connections.schema_fix((plain, fixed), "'t'") == "Do."
    assert connections.schema_fix((plain,), "'t'") == (
        "Write the configuration as the schema of 't' requires."
    )


def test_a_configuration_of_a_type_that_cannot_be_used_is_not_checked() -> None:
    manifests = {
        "lab/processgrid.yaml": typed({"$ref": "missing.schema.json"}),
        "lab/a.yaml": connection("a", "lab/freezer", configuration={"x": 1}),
    }
    assert check(connections, manifests, files={}) == []


def test_every_secret_is_declared_and_every_required_one_given() -> None:
    found = check(
        connections,
        {
            "lab/processgrid.yaml": lab(),
            "lab/a.yaml": connection(
                "a",
                "lab/freezer",
                configuration={"unit": "u"},
                secrets={"pin": {"secret": "p"}, "code": {"secret": "c"}, "token": {"secret": "t"}},
            ),
            "lab/b.yaml": connection("b", "lab/freezer", configuration={"unit": "u"}),
            "lab/c.yaml": connection(
                "c", "lab/freezer", configuration={"unit": "u"}, secrets={"token": {"secret": "t"}}
            ),
            "lab/m.yaml": connection(
                "m",
                "model-provider",
                configuration={"provider": "x", "model": "y"},
                secrets={"key": {"secret": "k"}},
            ),
        },
    )
    assert where(found) == [
        ("PGV039", "lab/a.yaml", "/spec/secrets/code"),
        ("PGV040", "lab/b.yaml", "/spec"),
        ("PGV040", "lab/c.yaml", "/spec/secrets"),
        ("PGV039", "lab/m.yaml", "/spec/secrets/key"),
    ]
    assert said(found) == [
        (
            "PGV039",
            "The type 'lab/freezer' declares no secret 'code'.",
            "Use a secret the type declares: pin, token.",
        ),
        (
            "PGV040",
            "The secret 'pin' that 'lab/freezer' requires is not given.",
            "Add 'pin' to secrets as a secret reference.",
        ),
        (
            "PGV040",
            "The secret 'pin' that 'lab/freezer' requires is not given.",
            "Add 'pin' to secrets as a secret reference.",
        ),
        (
            "PGV039",
            "The type 'model-provider' declares no secret 'key'.",
            "Use a secret the type declares: credentials.",
        ),
    ]


def test_a_type_without_secrets_offers_none() -> None:
    bare: JsonObject = {"description": "A.", "configuration": RECORD}
    found = check(
        connections,
        {
            "lab/processgrid.yaml": package("lab", connectionTypes={"lab/bare": bare}),
            "lab/a.yaml": connection("a", "lab/bare", secrets=PIN),
        },
    )
    assert said(found) == [
        (
            "PGV039",
            "The type 'lab/bare' declares no secret 'pin'.",
            "Use a secret the type declares: none.",
        )
    ]


def stored(**spec: JsonValue) -> dict[str, JsonValue]:
    """Return a package whose environment ``bench`` binds ``freezer-a``, of the secret ``pin``."""
    return {
        "lab/processgrid.yaml": lab(),
        "lab/freezer-a.yaml": connection(
            "freezer-a", "lab/freezer", configuration={"unit": "u"}, secrets=PIN
        ),
        "lab/freezer-b.yaml": connection(
            "freezer-b", "lab/freezer", configuration={"unit": "u"}, secrets=PIN
        ),
        "lab/hook.yaml": trigger(
            "hook",
            "webhook",
            signature={
                "scheme": "hmac",
                "algorithm": "sha256",
                "header": "x-signature",
                "secret": {"secret": "hook/key"},
            },
        ),
        "lab/open.yaml": trigger("open", "webhook", signature={"scheme": "none"}),
        "lab/bench.yaml": environment(
            "bench",
            connections={
                "store": {"connection": "freezer-a"},
                "again": {"connection": "freezer-a"},
                "lost": {"connection": "missing"},
            },
            **spec,
        ),
    }


def test_every_secret_used_in_the_environment_exists_in_its_store() -> None:
    prefixed = stored(secretStore={"store": "vault", "prefix": "bench"})
    held = Environment("bench", secrets=frozenset({"bench/hook/key", "freezer/pin"}))
    found = check(connections, prefixed, environment=held)
    assert where(found) == [("PGV041", "lab/freezer-a.yaml", "/spec/secrets/pin/secret")]
    assert said(found) == [
        (
            "PGV041",
            "The secret 'freezer/pin' does not exist in the store 'vault' under the prefix"
            " 'bench' of the environment 'bench'.",
            "Create the secret in the store, or correct its name.",
        )
    ]
    plain = stored(secretStore={"store": "vault"})
    assert check(connections, plain, environment=held) == [
        d for d in check(connections, plain, environment=held) if d.source == "lab/hook.yaml"
    ]
    assert said(check(connections, plain, environment=held))[0][1] == (
        "The secret 'hook/key' does not exist in the store 'vault' of the environment 'bench'."
    )
    nothing = check(connections, stored(), environment=held)
    assert where(nothing) == [
        ("PGV041", "lab/freezer-a.yaml", "/spec/secrets/pin/secret"),
        ("PGV041", "lab/hook.yaml", "/spec/signature/secret/secret"),
    ]
    assert said(nothing)[0][1] == (
        "The secret 'freezer/pin' does not exist in no store of the environment 'bench'."
    )
    assert check(connections, plain) == []
    # Run without the context, the rule has nothing to check for.
    assert list(connections.secret_not_in_store(context_of(plain))) == []


def test_a_local_connection_name_is_a_connection_of_its_skill() -> None:
    found = check(
        connections,
        {
            "a.yaml": prompt("a", model="reader"),
            "b.yaml": remote("b", "lab/x", endpoint={"connection": "tools"}),
            "c.yaml": remote("c", "lab/x"),
            "d.yaml": composite(
                "d",
                [element("e", "a@^1", connections={"model": "llm", "other": "model"})],
                connections=MODEL,
            ),
            "e.yaml": prompt("e", connections={}, model="m"),
        },
    )
    assert where([d for d in found if d.code == "PGV043"]) == [
        ("PGV043", "a.yaml", "/spec/implementation/model/connection"),
        ("PGV043", "b.yaml", "/spec/implementation/endpoint/connection"),
        ("PGV043", "d.yaml", "/spec/implementation/steps/0/connections/model"),
        ("PGV043", "e.yaml", "/spec/implementation/model/connection"),
    ]
    by = {d.source: d for d in found if d.code == "PGV043"}
    assert by["a.yaml"].message == "'reader' is not a connection of this skill."
    assert by["a.yaml"].fix == Fix("Add 'reader' to connections, or use one of: model.")
    assert by["e.yaml"].fix == Fix("Add 'm' to connections, or use one of: none.")


def test_a_model_is_called_through_a_model_provider() -> None:
    found = check(
        connections,
        {
            "lab/processgrid.yaml": lab(),
            "lab/a.yaml": prompt("a", connections={"store": "lab/freezer"}, model="store"),
            "lab/b.yaml": prompt("b"),
            "lab/c.yaml": prompt("c", model="none"),
            "lab/d.yaml": code("d", connections={"store": "lab/freezer"}),
        },
    )
    assert [(d.source, d.message, d.fix) for d in found if d.code == "PGV044"] == [
        (
            "lab/a.yaml",
            "The connection 'store' is of the type 'lab/freezer', but a model is called through"
            " 'model-provider'.",
            Fix("Use a connection of the type model-provider."),
        )
    ]
    assert where([d for d in found if d.code == "PGV044"]) == [
        ("PGV044", "lab/a.yaml", "/spec/implementation/model/connection")
    ]


def test_every_connection_an_element_needs_is_bound_and_only_those() -> None:
    found = check(
        connections,
        {
            "ask.yaml": prompt("ask"),
            "store.yaml": code("store", connections={"db": "lab/db", "log": "lab/log"}),
            "reader.yaml": agent("reader", skills=["missing@^1"]),
            "chain.yaml": composite(
                "chain",
                [
                    element("a", "ask@^1", connections={"model": "llm", "extra": "llm"}),
                    element("b", "store@^1", connections={"db": "nowhere"}),
                    element("c", "ask@^1"),
                    element("d", "reader@^1", connections={"unknown": "llm"}),
                    element("e", "missing@^1"),
                    element("f", "ask@^1", connections={"model": "db"}),
                ],
                connections={
                    "llm": "model-provider",
                    "log": "lab/log",
                    "model": "lab/x",
                    "db": "lab/db",
                },
            ),
        },
    )
    assert where([d for d in found if d.code in ("PGV045", "PGV046")]) == [
        ("PGV045", "chain.yaml", "/spec/implementation/steps/0/connections/extra"),
        ("PGV046", "chain.yaml", "/spec/implementation/steps/2"),
        ("PGV046", "chain.yaml", "/spec/implementation/steps/3"),
        ("PGV046", "chain.yaml", "/spec/implementation/steps/5"),
    ]
    assert said([d for d in found if d.code in ("PGV045", "PGV046")])[:2] == [
        (
            "PGV045",
            "The skill 'ask' needs no connection 'extra'.",
            "Use a local name of 'ask': model.",
        ),
        (
            "PGV046",
            "The connection 'model' of 'ask' is bound to nothing of the type 'model-provider'.",
            "Map 'model' in the element's connections to a connection of the type"
            " 'model-provider'.",
        ),
    ]


def test_an_element_whose_skill_needs_nothing_binds_nothing() -> None:
    found = check(
        connections,
        {
            "run.yaml": code("run"),
            "chain.yaml": composite(
                "chain", [element("a", "run@^1", connections={"x": "y"})], connections={"y": "t"}
            ),
        },
    )
    assert said([d for d in found if d.code == "PGV045"]) == [
        ("PGV045", "The skill 'run' needs no connection 'x'.", "Use a local name of 'run': none.")
    ]


def deployed(**spec: JsonValue) -> dict[str, JsonValue]:
    return {
        "ask.yaml": prompt("ask"),
        "store.yaml": code("store", connections={"db": "lab/db"}),
        "intake.yaml": process("intake", call("skill", "ask@^1"), call("skill", "store@^1")),
        "bench-model.yaml": model_connection(),
        "db.yaml": connection("db", "lab/db"),
        "bench.yaml": environment(
            "bench", channels={"processes": {"intake": {"stable": "1.0.0", "old": "0.1.0"}}}, **spec
        ),
    }


def bindings(
    manifests: dict[str, JsonValue], given: Environment | None = BENCH
) -> list[Diagnostic]:
    return [d for d in check(connections, manifests, environment=given) if d.code == "PGV047"]


def test_every_connection_needed_in_the_environment_is_bound_to_its_type() -> None:
    found = bindings(deployed())
    assert where(found) == [("PGV047", "bench.yaml", "/spec/connections")] * 2
    assert said(found) == [
        (
            "PGV047",
            "The connection 'db' that 'store' needs is not bound in the environment.",
            "Bind 'db' to a connection of the type 'lab/db'.",
        ),
        (
            "PGV047",
            "The connection 'model' that 'ask' needs is not bound in the environment.",
            "Bind 'model' to a connection of the type 'model-provider'.",
        ),
    ]
    wrong = deployed(connections={"model": {"connection": "db"}, "db": {"connection": "missing"}})
    found = bindings(wrong)
    assert where(found) == [("PGV047", "bench.yaml", "/spec/connections/model")]
    assert said(found)[0][1] == (
        "The connection 'model' that 'ask' needs is bound to 'db', of the type 'lab/db'."
    )
    right = deployed(
        connections={"model": {"connection": "bench-model"}, "db": {"connection": "db"}}
    )
    assert bindings(right) == []
    assert bindings(deployed(), None) == []


def test_a_suite_and_a_condition_trigger_need_their_connections_in_the_environment() -> None:
    manifests: dict[str, JsonValue] = {
        "reader.yaml": agent("reader", model="reader"),
        "judge.yaml": prompt(
            "judge", connections={"analyser": "model-provider", "db": "lab/db"}, model="analyser"
        ),
        "count.yaml": prompt("count", connections={"counter": "model-provider"}, model="counter"),
        "probe.yaml": code("probe", connections={"sensor": "lab/sensor"}),
        "missing-skill.yaml": suite(
            "missing-skill", "reader@^1", metrics={"m": metric("deterministic", "none@^1")}
        ),
        "accuracy.yaml": suite(
            "accuracy",
            "reader@^1",
            judge={"connection": "judge"},
            metrics={
                "lost": metric("model-judged", "none@^1"),
                "judged": metric("model-judged", "judge@^1"),
                "count": metric("deterministic", "count@^1"),
                "again": metric("deterministic", "count@^1"),
            },
        ),
        "poll.yaml": trigger(
            "poll", "condition", source={"uses": "probe@^1"}, interval="1m", condition="${ true }"
        ),
        "gate.yaml": policy(
            "gate", ["bench"], evaluation={"suites": ["accuracy", "missing-skill"]}
        ),
        "bench.yaml": environment(
            "bench",
            connections={"reader": {"connection": "m"}},
            channels={"agents": {"reader": {"stable": "1.0.0"}}},
        ),
        "m.yaml": model_connection("m"),
    }
    found = bindings(manifests)
    # The model of the skill of a model-judged metric is the judge, so it needs no binding.
    assert sorted(d.message for d in found) == [
        "The connection 'counter' that 'count' needs is not bound in the environment.",
        "The connection 'db' that 'judge' needs is not bound in the environment.",
        "The connection 'judge' that 'accuracy' needs is not bound in the environment.",
        "The connection 'sensor' that 'probe' needs is not bound in the environment.",
    ]
    assert [d.fix for d in found if "'judge' that" in d.message] == [
        Fix("Bind 'judge' to a connection of the type 'model-provider'.")
    ]


def test_a_declared_configuration_is_a_closed_record_without_the_secrets() -> None:
    found = check(
        connections,
        {
            "lab/processgrid.yaml": package(
                "lab",
                connectionTypes={
                    "lab/open": {
                        "description": "A.",
                        "configuration": {**RECORD, "additionalProperties": True},
                    },
                    "lab/map": {
                        "description": "A.",
                        "configuration": {
                            "type": "object",
                            "additionalProperties": {"type": "string"},
                        },
                    },
                    "lab/pin": {
                        "description": "A.",
                        "configuration": {
                            "$ref": "#/$defs/C",
                            "$defs": {
                                "C": {
                                    **RECORD,
                                    "properties": {
                                        "pin": {"type": "string"},
                                        "unit": {"type": "string"},
                                    },
                                }
                            },
                        },
                        "secrets": {"pin": {"description": "P."}},
                    },
                    "lab/filed": {
                        "description": "A.",
                        "configuration": {"$ref": "c.schema.json"},
                        "secrets": {"pin": {"description": "P."}},
                    },
                    "lab/broken": {
                        "description": "A.",
                        "configuration": {"$ref": "none.schema.json"},
                    },
                    "lab/fine": {"description": "A.", "configuration": RECORD},
                },
            ),
            "lab/s.yaml": code("s"),
        },
        files={
            "lab/c.schema.json": b'{"type": "object", "properties": {"pin": {"type": "string"}},'
            b' "additionalProperties": false}'
        },
    )
    assert where(found) == [
        ("PGV049", "lab/processgrid.yaml", "/spec/connectionTypes/lab~1filed/configuration"),
        ("PGV048", "lab/processgrid.yaml", "/spec/connectionTypes/lab~1map/configuration"),
        ("PGV048", "lab/processgrid.yaml", "/spec/connectionTypes/lab~1open/configuration"),
        (
            "PGV049",
            "lab/processgrid.yaml",
            "/spec/connectionTypes/lab~1pin/configuration/$defs/C/properties/pin",
        ),
    ]
    assert said(found)[1:3] == [
        (
            "PGV048",
            "The configuration of 'lab/map' is not a closed record.",
            "Write the configuration as an object with 'additionalProperties: false'.",
        ),
        (
            "PGV048",
            "The configuration of 'lab/open' is not a closed record.",
            "Write the configuration as an object with 'additionalProperties: false'.",
        ),
    ]
    assert said(found)[0] == (
        "PGV049",
        "'pin' is a secret of the type and cannot be a member of its configuration.",
        "Remove 'pin' from the configuration; it is given in secrets.",
    )


# --- Effects -------------------------------------------------------------------------------------


def test_every_effect_named_is_a_core_effect_or_declared_by_an_available_package() -> None:
    found = check(
        effects,
        {
            "lab/processgrid.yaml": package("lab", effects=EFFECTS("lab/oven.start")),
            "lab/s.yaml": code("s", effects=["network.raed", "lab/oven.start", "lab/zzzzzz.qqqqq"]),
            "lab/reader.yaml": agent("reader", skills=["s@^1"], approvals=["money.mvoe"]),
            "lab/bench.yaml": environment(
                "bench", effects={"allow": ["lab/oven.strat"], "deny": ["x.y"]}
            ),
            "free.yaml": code("free", effects=["lab/oven.start"]),
        },
    )
    undeclared = [d for d in found if d.code == "PGV050"]
    assert where(undeclared) == [
        ("PGV050", "free.yaml", "/spec/effects/0"),
        ("PGV050", "lab/bench.yaml", "/spec/effects/allow/0"),
        ("PGV050", "lab/bench.yaml", "/spec/effects/deny/0"),
        ("PGV050", "lab/reader.yaml", "/spec/policy/approvals/0/effect"),
        ("PGV050", "lab/s.yaml", "/spec/effects/0"),
        ("PGV050", "lab/s.yaml", "/spec/effects/2"),
    ]
    known = ", ".join(
        [
            "network.read",
            "network.write",
            "filesystem.read",
            "filesystem.write",
            "database.read",
            "database.write",
            "message.send",
            "money.move",
            "code.execute",
            "model.invoke",
            "lab/oven.start",
        ]
    )
    raed = undeclared[4]
    assert raed.message == (
        "'network.raed' is neither a core effect nor declared by an available package."
    )
    assert raed.fix == Fix(
        f"Use a declared effect: {known}.", Replacement("/spec/effects/0", "network.read")
    )
    assert undeclared[1].fix == Fix(
        f"Use a declared effect: {known}.",
        Replacement("/spec/effects/allow/0", "lab/oven.start"),
    )
    assert undeclared[5].fix == Fix(f"Use a declared effect: {known}.")
    assert undeclared[3].fix is not None
    assert undeclared[3].fix.replacement == Replacement(
        "/spec/policy/approvals/0/effect", "money.move"
    )


def test_an_unknown_package_reports_no_effect() -> None:
    manifests = {
        "lab/processgrid.yaml": package("lab", dependencies={"tools": "^1"}),
        "lab/s.yaml": code("s", effects=["x.y"]),
    }
    assert [d for d in check(effects, manifests) if d.code == "PGV054"] == []


def test_a_prompt_skill_declares_model_invoke() -> None:
    found = check(
        effects,
        {
            "a.yaml": prompt("a", effects=["network.read"]),
            "b.yaml": prompt("b"),
            "c.yaml": code("c"),
        },
    )
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV051",
            "a.yaml",
            "/spec/effects",
            "A prompt skill calls a model but does not declare 'model.invoke'.",
            Fix(
                "Add 'model.invoke' to effects.",
                Replacement("/spec/effects", ["network.read", "model.invoke"]),
            ),
        )
    ]


def test_a_composite_skill_declares_the_effects_of_its_elements() -> None:
    found = check(
        effects,
        {
            "ask.yaml": prompt("ask", effects=["model.invoke", "network.read"]),
            "store.yaml": code("store", effects=["database.write"]),
            "reader.yaml": agent("reader", skills=["store@^1"]),
            "chain.yaml": composite(
                "chain",
                [element("a", "ask@^1"), element("b", "reader@^1"), element("c", "missing@^1")],
                effects=["network.read"],
            ),
            "fine.yaml": composite(
                "fine", [element("a", "store@^1")], effects=["database.write", "x.y"]
            ),
            "run.yaml": code("run"),
        },
    )
    assert [
        (d.code, d.source, d.pointer, d.message, d.fix) for d in found if d.code == "PGV052"
    ] == [
        (
            "PGV052",
            "chain.yaml",
            "/spec/effects",
            "The effects 'database.write', 'model.invoke' of the elements are not declared.",
            Fix(
                "Add 'database.write', 'model.invoke' to effects.",
                Replacement("/spec/effects", ["network.read", "database.write", "model.invoke"]),
            ),
        )
    ]


def test_no_effect_is_both_allowed_and_denied() -> None:
    found = check(
        effects,
        {
            "bench.yaml": environment(
                "bench",
                effects={
                    "allow": ["network.read", "money.move"],
                    "deny": ["code.execute", "money.move"],
                },
            ),
            "prod.yaml": environment("prod", effects={"deny": ["money.move"]}),
        },
    )
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV053",
            "bench.yaml",
            "/spec/effects/deny/1",
            "'money.move' is both allowed and denied.",
            Fix("Remove 'money.move' from one of the lists."),
        )
    ]


def test_every_skill_reachable_from_a_channel_has_only_permitted_effects() -> None:
    manifests: dict[str, JsonValue] = {
        "ask.yaml": prompt("ask", effects=["model.invoke", "network.read"]),
        "send.yaml": code("send", effects=["network.write"]),
        "intake.yaml": process("intake", call("skill", "ask@^1"), call("subprocess", "child@^1")),
        "child.yaml": process("child", call("skill", "send@^1")),
        "bench.yaml": environment(
            "bench",
            channels={"processes": {"intake": {"stable": "1.0.0", "next": "9.0.0"}}},
            effects={"allow": ["model.invoke", "network.write"], "deny": ["network.write"]},
        ),
    }
    found = [d for d in check(effects, manifests, environment=BENCH) if d.code == "PGV054"]
    assert [(d.source, d.pointer, d.message) for d in found] == [
        (
            "bench.yaml",
            "/spec/channels/processes/intake/stable",
            "'ask', reachable from 'intake', has the effect 'network.read', which the environment"
            " does not permit.",
        ),
        (
            "bench.yaml",
            "/spec/channels/processes/intake/stable",
            "'send', reachable from 'intake', has the effect 'network.write', which the"
            " environment does not permit.",
        ),
    ]
    assert found[0].fix == Fix(
        "Allow 'network.read' in the environment, or point the channel to a version that does"
        " not need it."
    )
    assert [d for d in check(effects, manifests) if d.code == "PGV054"] == []


def test_an_approval_applies_to_an_effect_of_a_skill_or_guardrail() -> None:
    found = check(
        effects,
        {
            "lookup.yaml": code("lookup", effects=["database.read"]),
            "screen.yaml": code("screen", effects=["network.read"]),
            "a.yaml": agent(
                "a",
                skills=["lookup@^1"],
                guardrails=["screen@^1"],
                approvals=["database.read", "network.read", "money.move", "model.invoke"],
            ),
            "b.yaml": agent("b", skills=["missing@^1"], approvals=["money.move"]),
            "c.yaml": agent("c", skills=["b@^1"], approvals=["money.move"]),
            "d.yaml": agent("d", approvals=["money.move"]),
        },
    )
    assert [(d.code, d.severity, d.source, d.pointer) for d in found] == [
        ("PGV055", "warning", "a.yaml", "/spec/policy/approvals/2/effect"),
        ("PGV055", "warning", "a.yaml", "/spec/policy/approvals/3/effect"),
        ("PGV055", "warning", "d.yaml", "/spec/policy/approvals/0/effect"),
    ]
    assert said(found)[0] == (
        "PGV055",
        "No skill of the agent has the effect 'money.move'; the approval never applies.",
        "Remove 'money.move' from approvals, or check the list of skills.",
    )


def test_a_source_and_a_judge_change_nothing_and_a_deterministic_metric_has_no_effect() -> None:
    found = check(
        effects,
        {
            "read.yaml": code("read", effects=["network.read", "database.write", "message.send"]),
            "fine.yaml": code("fine", effects=["database.read", "filesystem.read", "model.invoke"]),
            "pure.yaml": code("pure"),
            "poll.yaml": trigger(
                "poll",
                "condition",
                source={"uses": "read@^1"},
                interval="1m",
                condition="${ true }",
            ),
            "calm.yaml": trigger(
                "calm",
                "condition",
                source={"uses": "fine@^1"},
                interval="1m",
                condition="${ true }",
            ),
            "lost.yaml": trigger(
                "lost",
                "condition",
                source={"uses": "none@^1"},
                interval="1m",
                condition="${ true }",
            ),
            "api.yaml": trigger("api", "api", mode="async"),
            "intake.yaml": process("intake"),
            "accuracy.yaml": suite(
                "accuracy",
                "intake@^1",
                kind="process",
                judge={"connection": "judge"},
                metrics={
                    "judged": metric("model-judged", "read@^1"),
                    "calm": metric("model-judged", "fine@^1"),
                    "count": metric("deterministic", "fine@^1"),
                    "pure": metric("deterministic", "pure@^1"),
                    "lost": metric("deterministic", "none@^1"),
                },
            ),
        },
    )
    assert where(found) == [
        ("PGV057", "accuracy.yaml", "/spec/metrics/count/uses"),
        ("PGV056", "accuracy.yaml", "/spec/metrics/judged/uses"),
        ("PGV056", "accuracy.yaml", "/spec/metrics/judged/uses"),
        ("PGV056", "poll.yaml", "/spec/source/uses"),
        ("PGV056", "poll.yaml", "/spec/source/uses"),
    ]
    assert said(found)[3] == (
        "PGV056",
        "'read' has the effect 'database.write', which may change something outside the engine.",
        "Use a skill whose effects are read-only.",
    )
    assert said(found)[0] == (
        "PGV057",
        "The metric skill 'fine' is deterministic but has the effects 'database.read',"
        " 'filesystem.read', 'model.invoke'.",
        "Use a skill that only computes, or make the metric model-judged.",
    )
