"""The rules of packages: PGV065 to PGV072 and PGV121."""

import json

import pytest
from tests.unit.validator.manifests import package, process, skill
from tests.unit.validator.worlds import SCHEMAS, check, closed, told, where

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Fix, Replacement
from processgrid.core.validator import Link, World, validate
from processgrid.core.validator.content import package_digest_of
from processgrid.core.validator.engine import accept
from processgrid.core.validator.rules.packages import closed_record

PACKAGES = ["PGV065", "PGV066", "PGV067", "PGV068", "PGV069", "PGV070", "PGV071", "PGV072"]


def test_a_package_manifest_elsewhere_than_the_descriptor_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(),
        "lab/extra/package.yaml": package("extra"),
    }
    found = check(PACKAGES, manifests, files={})
    assert where(found) == [("PGV065", "lab/extra/package.yaml", "")]
    assert told(found) == [
        (
            "A Package manifest is only the file processgrid.yaml at the root of the package.",
            "Move the descriptor to processgrid.yaml at the root.",
        )
    ]
    assert check(PACKAGES, manifests) == []
    assert check(PACKAGES, {"lab/processgrid.yaml": package()}, files={}) == []


def test_a_descriptor_inside_another_package_is_the_root_of_its_own() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"sub": "^1"}),
        "lab/sub/processgrid.yaml": package("sub", exports={"skills": ["measure-ph"]}),
        "lab/sub/s.yaml": skill(),
        "top/processgrid.yaml": package("top"),
    }
    assert check(PACKAGES, manifests, files={}) == []
    context, _ = accept(World.from_case({"manifests": manifests, "files": {}}), SCHEMAS)
    owners = {m.source: m.root for m in context.manifests}
    assert owners["lab/sub/s.yaml"] == "lab/sub"
    nested = {"processgrid.yaml": package("top"), "lab/processgrid.yaml": package()}
    assert check(PACKAGES, nested, files={}) == []


def test_a_path_of_manifests_that_does_not_exist_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(manifests=["skills", "processes", "one.yaml", "x"]),
        "lab/skills/a.yaml": skill(),
        "lab/one.yaml": skill("one"),
    }
    files = {"lab/x/readme.md": b"x", "lab/processesx": b"no"}
    found = check(PACKAGES, manifests, files=files)
    assert where(found) == [("PGV066", "lab/processgrid.yaml", "/spec/manifests/1")]
    assert told(found) == [
        (
            "The path 'processes' does not exist in the package.",
            "Correct the path, or remove it.",
        )
    ]
    top: dict[str, JsonValue] = {"processgrid.yaml": package(manifests=["skills", "gone"])}
    found = check(PACKAGES, top, files={"skills/a.md": b"x"})
    assert where(found) == [("PGV066", "processgrid.yaml", "/spec/manifests/1")]
    assert check(PACKAGES, {"processgrid.yaml": package()}, files={}) == []
    assert check(PACKAGES, top) == []


def test_a_package_that_depends_on_itself_is_reported() -> None:
    found = check(PACKAGES, {"processgrid.yaml": package(dependencies={"lab": "^1"})})
    assert where(found) == [("PGV067", "processgrid.yaml", "/spec/dependencies/lab")]
    assert told(found) == [
        (
            "The package depends on itself through lab.",
            "Remove the dependency that closes the cycle.",
        )
    ]


def test_every_entry_of_a_longer_cycle_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "a/processgrid.yaml": package("a", dependencies={"b": "^1", "d": "^1"}),
        "b/processgrid.yaml": package("b", dependencies={"c": "^1"}),
        "c/processgrid.yaml": package("c", dependencies={"a": "^1", "d": "^1"}),
        "d/processgrid.yaml": package("d", dependencies={"e": "^1"}),
    }
    found = check(PACKAGES, manifests)
    assert where(found) == [
        ("PGV067", "a/processgrid.yaml", "/spec/dependencies/b"),
        ("PGV067", "b/processgrid.yaml", "/spec/dependencies/c"),
        ("PGV067", "c/processgrid.yaml", "/spec/dependencies/a"),
    ]
    assert told(found)[0][0] == "The package depends on itself through 'b'."


UNRESOLVED = "Widen one of the ranges, or publish a version that satisfies them."


def test_a_dependency_no_version_satisfies_is_reported_in_its_graph() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"units": "^2", "tools": "^1"}),
        "tools/processgrid.yaml": package("tools", "1.2.0", dependencies={"units": "^2.1"}),
        "bench/processgrid.yaml": package("bench", dependencies={"units": "^3"}),
        "units/processgrid.yaml": package("units"),
    }
    found = check(PACKAGES, manifests, files={})
    assert where(found) == [
        ("PGV068", "bench/processgrid.yaml", "/spec/dependencies/units"),
        ("PGV068", "lab/processgrid.yaml", "/spec/dependencies/units"),
        ("PGV068", "tools/processgrid.yaml", "/spec/dependencies/units"),
    ]
    # Each graph names the ranges of its own descriptors: "bench" is not in the graph of "lab".
    assert told(found) == [
        ("No version of 'units' satisfies ^3.", UNRESOLVED),
        ("No version of 'units' satisfies ^2 and ^2.1.", UNRESOLVED),
        ("No version of 'units' satisfies ^2 and ^2.1.", UNRESOLVED),
    ]
    assert check(PACKAGES, manifests) == []


def test_only_the_ranges_of_the_selected_versions_are_counted() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"vendor": "^1"}),
        "vendor-old/processgrid.yaml": package("vendor", "1.0.0", dependencies={"units": "^2"}),
        "vendor-new/processgrid.yaml": package("vendor", "1.1.0", dependencies={"units": "^1"}),
        "units/processgrid.yaml": package("units", "1.0.0"),
    }
    # vendor 1.1.0 is selected, and asks for units ^1: the range of vendor 1.0.0 takes no part.
    assert check(PACKAGES, manifests, files={}) == []
    manifests["units/processgrid.yaml"] = package("units", "3.0.0")
    found = check(PACKAGES, manifests, files={})
    assert where(found) == [
        ("PGV068", "vendor-new/processgrid.yaml", "/spec/dependencies/units"),
    ]
    assert told(found) == [("No version of 'units' satisfies ^1.", UNRESOLVED)]


def test_packages_that_nothing_depends_on_select_apart() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"units": "^1"}),
        "bench/processgrid.yaml": package("bench", dependencies={"units": "^2"}),
        "units/processgrid.yaml": package("units", "1.0.0"),
        "units2/processgrid.yaml": package("units", "2.0.0"),
    }
    assert check(PACKAGES, manifests, files={}) == []


def test_a_selection_is_made_again_from_the_ranges_of_what_it_selects() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"a": "^1", "b": "^1"}),
        "a/processgrid.yaml": package("a", dependencies={"b": "<1.5.0"}),
        "b/processgrid.yaml": package("b", "1.0.0"),
        "b2/processgrid.yaml": package("b", "1.5.0", dependencies={"c": "^9"}),
    }
    # b 1.5.0 is the highest for lab alone, but a excludes it, and with it its range on c.
    assert check(PACKAGES, manifests, files={}) == []
    manifests["a/processgrid.yaml"] = package("a", dependencies={"b": "<1.6.0"})
    found = check(PACKAGES, manifests, files={})
    assert where(found) == [("PGV068", "b2/processgrid.yaml", "/spec/dependencies/c")]


def test_a_chain_of_dependencies_is_followed_to_its_end() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"a": "^1"}),
        "a/processgrid.yaml": package("a", dependencies={"b": "^1"}),
        "b/processgrid.yaml": package("b", dependencies={"c": "^2"}),
        "c/processgrid.yaml": package("c"),
    }
    found = check(PACKAGES, manifests, files={})
    assert where(found) == [("PGV068", "b/processgrid.yaml", "/spec/dependencies/c")]


def test_a_dependency_whose_descriptor_was_not_accepted_is_not_known() -> None:
    rejected = package("vendor", exports={"skills": ["measure-ph"]})
    rejected["spec"] = {"bogus": True}
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"vendor": "^1"}),
        "lab/p.yaml": process(),
        "vendor/s.yaml": skill(),
        "vendor/processgrid.yaml": rejected,
    }
    found = check([*PACKAGES, "PGV015"], manifests, files={})
    assert [d for d in found if d.code.startswith("PGV")] == []


@pytest.mark.parametrize("where_unreadable", ["vendor", "other"])
def test_a_descriptor_that_cannot_be_read_makes_no_package_to_depend_on(
    where_unreadable: str,
) -> None:
    # The case has no descriptor at its root: no package is named vendor, and the skill beside it
    # lies in no package, so lab can see it through no dependency.
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"vendor": "^1"}),
        "lab/p.yaml": process(),
        "vendor/s.yaml": skill(),
    }
    files: dict[str, bytes | Link] = {f"{where_unreadable}/processgrid.yaml": b"a: [\n"}
    found = check([*PACKAGES, "PGV015"], manifests, files=files)
    assert where(found) == [
        ("PGV015", "lab/p.yaml", "/spec/steps/measure/uses"),
        ("PGV068", "lab/processgrid.yaml", "/spec/dependencies/vendor"),
    ]


def test_a_rejected_descriptor_of_a_version_out_of_range_hides_no_missing_dependency() -> None:
    def dependency(version: str, text: str) -> list[tuple[str, str | None, str]]:
        rejected = package("vendor", version)
        rejected["spec"] = {"bogus": True}
        manifests: dict[str, JsonValue] = {
            "lab/processgrid.yaml": package(dependencies={"vendor": text}),
            "vendor/processgrid.yaml": rejected,
        }
        found = check(PACKAGES, manifests, files={})
        return [place for place in where(found) if place[0].startswith("PGV")]

    missing = [("PGV068", "lab/processgrid.yaml", "/spec/dependencies/vendor")]
    assert dependency("1.0.0", "^2") == missing
    assert dependency("2.1.0", "^2") == []


def test_a_dependency_whose_descriptor_is_another_package_s_is_reported() -> None:
    rejected = package("tools")
    rejected["spec"] = {"bogus": True}
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"vendor": "^1"}),
        "lab/p.yaml": process(),
        "tools/processgrid.yaml": rejected,
    }
    found = check([*PACKAGES, "PGV015"], manifests, files={})
    assert [(d.code, d.source) for d in found if d.code.startswith("PGV")] == [
        ("PGV015", "lab/p.yaml"),
        ("PGV068", "lab/processgrid.yaml"),
    ]


def test_an_export_that_names_no_manifest_of_the_package_is_reported() -> None:
    exports: JsonValue = {"skills": ["measure-ph", "check", "gone"], "processes": ["check"]}
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(exports=exports),
        "lab/skills/a.yaml": skill(),
        "lab/skills/b.yaml": skill("weigh"),
        "lab/processes/c.yaml": process(),
        "other/processgrid.yaml": package("other"),
        "other/skills/gone.yaml": skill("gone"),
    }
    found = check(PACKAGES, manifests)
    assert where(found) == [
        ("PGV069", "lab/processgrid.yaml", "/spec/exports/skills/1"),
        ("PGV069", "lab/processgrid.yaml", "/spec/exports/skills/2"),
    ]
    assert told(found) == [
        (
            "The package holds no Skill named 'check'.",
            "Export a manifest of the package: measure-ph, weigh.",
        ),
        (
            "The package holds no Skill named 'gone'.",
            "Export a manifest of the package: measure-ph, weigh.",
        ),
    ]
    empty = check(PACKAGES, {"processgrid.yaml": package(exports={"agents": ["a"]})})
    assert told(empty) == [
        ("The package holds no Agent named 'a'.", "Export a manifest of the package: none is held.")
    ]


@pytest.mark.parametrize(
    "rejected",
    [
        {"kind": "Skill", "metadata": {"name": "gone"}},
        {"kind": "Skill", "metadata": {}},
        {"metadata": {"name": "gone"}},
    ],
)
def test_an_export_of_a_rejected_manifest_is_not_reported(rejected: JsonObject) -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(exports={"skills": ["gone"]}),
        "lab/skills/a.yaml": rejected,
    }
    assert [d.code for d in check(PACKAGES, manifests) if d.code.startswith("PGV")] == []


def test_an_export_of_a_rejected_manifest_of_another_kind_or_package_is_reported() -> None:
    for name, kind in (("lab/skills/a.yaml", "Agent"), ("other/a.yaml", "Skill")):
        manifests: dict[str, JsonValue] = {
            "lab/processgrid.yaml": package(exports={"skills": ["gone"]}),
            "other/processgrid.yaml": package("other"),
            name: {"kind": kind, "metadata": {"name": "gone"}},
        }
        assert [d.code for d in check(PACKAGES, manifests) if d.code.startswith("PGV")] == [
            "PGV069"
        ]
    manifests = {
        "lab/processgrid.yaml": package(exports={"skills": ["gone"]}),
        "lab/a.yaml": {"kind": "Skill", "metadata": {"name": "other"}},
    }
    assert [d.code for d in check(PACKAGES, manifests) if d.code.startswith("PGV")] == ["PGV069"]


def two_vendors(beta_exports: JsonValue) -> dict[str, JsonValue]:
    return {
        "lab/processgrid.yaml": package(dependencies={"alpha": "^1", "beta": "^1", "lab": "^1"}),
        "alpha/processgrid.yaml": package("alpha", exports={"skills": ["measure-ph", "a"]}),
        "alpha/a.yaml": skill(),
        "alpha/b.yaml": skill("a"),
        "beta/processgrid.yaml": package("beta", exports=beta_exports),
        "beta/a.yaml": skill(version="2.0.0"),
        "beta/b.yaml": skill("a"),
    }


def test_two_dependencies_that_export_one_manifest_are_both_reported() -> None:
    found = check(PACKAGES, two_vendors({"skills": ["measure-ph", "a"]}))
    assert [x for x in where(found) if x[0] == "PGV070"] == [
        ("PGV070", "lab/processgrid.yaml", "/spec/dependencies/alpha"),
        ("PGV070", "lab/processgrid.yaml", "/spec/dependencies/beta"),
    ]
    assert [t for d, t in zip(found, told(found), strict=True) if d.code == "PGV070"] == [
        ("'alpha' and 'beta' both export the Skill 'a'.", "Depend on only one of them."),
        ("'beta' and 'alpha' both export the Skill 'a'.", "Depend on only one of them."),
    ]


def test_a_manifest_one_dependency_holds_privately_is_not_exported_twice() -> None:
    found = check(PACKAGES, two_vendors({}))
    assert [d.code for d in found if d.code == "PGV070"] == []
    unresolved = two_vendors({"skills": ["a"]})
    unresolved["lab/processgrid.yaml"] = package(dependencies={"alpha": "^1", "beta": "^2"})
    assert [d.code for d in check(PACKAGES, unresolved) if d.code == "PGV070"] == []


DECLARED: JsonValue = {"description": "Declared."}


@pytest.mark.parametrize(
    ("member", "name"),
    [
        ("effects", "centrifuge.start"),
        ("effects", "tools/centrifuge.start"),
        ("connectionTypes", "lims"),
        ("triggerTypes", "chat/mention"),
        ("adapters", "tools/http"),
        ("adapters", "labs/http"),
    ],
)
def test_a_declared_name_outside_the_namespace_of_the_package_is_reported(
    member: str, name: str
) -> None:
    declarations: dict[str, JsonObject] = {
        "effects": {"lab/door.open": DECLARED},
        "connectionTypes": {
            "lab/store": {"description": "A store.", "configuration": closed()},
        },
        "triggerTypes": {
            "lab/ping": {"description": "A ping.", "config": closed(), "context": closed()}
        },
        "adapters": {"lab/call": {"description": "Calls.", "configuration": closed()}},
    }
    own = declarations[member]
    declared = own[next(iter(own))]
    spec: dict[str, JsonValue] = dict(declarations)
    spec[member] = {**own, name: declared}
    descriptor = package("lab", "1.0.0", **spec)
    found = check(PACKAGES, {"processgrid.yaml": descriptor})
    pointer = f"/spec/{member}/{name.replace('/', '~1')}"
    assert where(found) == [("PGV071", "processgrid.yaml", pointer)]
    local = name.rsplit("/", maxsplit=1)[-1]
    assert found[0].message == f"'{name}' is not in the namespace of the package 'lab'."
    assert found[0].fix == Fix(
        f"Name it 'lab/{local}'.",
        Replacement(f"/spec/{member}", {**own, f"lab/{local}": declared}),
    )


def test_names_in_the_namespace_of_the_package_are_not_reported() -> None:
    descriptor = package(effects={"lab/door.open": DECLARED})
    assert check(PACKAGES, {"processgrid.yaml": descriptor}) == []


def test_a_symbolic_link_in_a_package_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(),
        "inner/processgrid.yaml": package("inner"),
    }
    files: dict[str, bytes | Link] = {
        "lab/docs/guide.md": b"Guide.",
        "lab/docs/latest.md": Link("guide.md"),
        "inner/x.md": Link("y.md"),
        "outside.md": Link("lab/docs/guide.md"),
    }
    found = check(PACKAGES, manifests, files=files)
    assert where(found) == [
        ("PGV072", "inner/processgrid.yaml", ""),
        ("PGV072", "lab/processgrid.yaml", ""),
    ]
    assert told(found) == [
        (
            "The package contains the symbolic link 'x.md'.",
            "Replace the link with the file it points to.",
        ),
        (
            "The package contains the symbolic link 'docs/latest.md'.",
            "Replace the link with the file it points to.",
        ),
    ]
    top = check(PACKAGES, {"processgrid.yaml": package()}, files={"a/b.md": Link("c")})
    assert told(top)[0][0] == "The package contains the symbolic link 'a/b.md'."
    assert check(PACKAGES, manifests) == []


def adapter(configuration: JsonValue) -> JsonObject:
    return package(adapters={"lab/http": {"description": "Calls.", "configuration": configuration}})


CONFIGURATION = "/spec/adapters/lab~1http/configuration"


@pytest.mark.parametrize(
    "configuration",
    [
        {"type": "object", "properties": {}, "additionalProperties": True},
        {"type": "object", "additionalProperties": {"type": "string"}},
        {"type": "string"},
        {"$defs": {"C": {"type": "string"}}, "$ref": "#/$defs/C"},
    ],
)
def test_an_adapter_configuration_that_is_not_a_closed_record_is_reported(
    configuration: JsonValue,
) -> None:
    found = check(["PGV121"], {"processgrid.yaml": adapter(configuration)})
    assert where(found) == [("PGV121", "processgrid.yaml", CONFIGURATION)]
    assert told(found) == [
        (
            "The configuration of the adapter 'lab/http' is not a closed record.",
            "Write the configuration as an object with 'additionalProperties: false'.",
        )
    ]


@pytest.mark.parametrize(
    "configuration",
    [
        closed(operation={"type": "string"}),
        {"$defs": {"C": closed()}, "$ref": "#/$defs/C"},
        {"$ref": "types/c.schema.json"},
        {"$ref": "#/$defs/none"},
        {"type": "string", "minLength": 3, "maxLength": 2},
    ],
)
def test_a_closed_configuration_or_one_that_is_not_checked_is_not_reported(
    configuration: JsonValue,
) -> None:
    found = check(["PGV121"], {"processgrid.yaml": adapter(configuration)})
    assert where(found) == []


def test_what_a_closed_record_is() -> None:
    assert closed_record({"type": "object", "additionalProperties": False})
    assert not closed_record({"type": "object", "additionalProperties": 0})
    assert not closed_record({"type": "array", "additionalProperties": False})
    assert not closed_record(True)


def test_a_directory_listed_among_the_manifests_exists_without_a_file() -> None:
    listed = json.dumps(package(manifests=["schemas", "gone", "sche"])).encode()
    world = World.from_packages(
        {"lab": {"processgrid.yaml": listed}}, directories={"lab": ["schemas"]}
    )
    assert where(validate(world, SCHEMAS)) == [
        ("PGV066", "lab/processgrid.yaml", "/spec/manifests/1"),
        ("PGV066", "lab/processgrid.yaml", "/spec/manifests/2"),
    ]
    nested = World.from_packages(
        {"lab": {"processgrid.yaml": listed}}, directories={"lab": ["schemas/a", "sche"]}
    )
    assert where(validate(nested, SCHEMAS)) == [
        ("PGV066", "lab/processgrid.yaml", "/spec/manifests/1")
    ]


def test_an_empty_directory_changes_no_digest_of_a_package() -> None:
    contents = {"lab": {"processgrid.yaml": json.dumps(package()).encode(), "a.md": b"a"}}
    plain = accept(World.from_packages(contents), SCHEMAS)[0]
    more = accept(World.from_packages(contents, directories={"lab": ["empty"]}), SCHEMAS)[0]
    digest = package_digest_of(plain, plain.resolver.packages["lab"])
    assert digest is not None
    assert package_digest_of(more, more.resolver.packages["lab"]) == digest


def test_a_cycle_of_names_that_no_graph_has_is_not_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "alpha/processgrid.yaml": package("alpha", "1.0.0", dependencies={"beta": "1.0.0"}),
        "alpha2/processgrid.yaml": package("alpha", "2.0.0"),
        "beta/processgrid.yaml": package("beta", "1.0.0"),
        "beta2/processgrid.yaml": package("beta", "2.0.0", dependencies={"alpha": "2.0.0"}),
    }
    assert check(PACKAGES, manifests, files={}) == []
    # The selected beta 1.0.0 refers back: a package of one name is in a graph once.
    manifests["beta/processgrid.yaml"] = package("beta", "1.0.0", dependencies={"alpha": "1.0.0"})
    found = check(PACKAGES, manifests, files={})
    assert where(found) == [
        ("PGV067", "alpha/processgrid.yaml", "/spec/dependencies/beta"),
        ("PGV067", "beta/processgrid.yaml", "/spec/dependencies/alpha"),
    ]


def test_a_cycle_below_a_package_that_is_not_in_it_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"a": "^1", "tools": "^1"}),
        "a/processgrid.yaml": package("a", dependencies={"b": "^1", "tools": "^1"}),
        "b/processgrid.yaml": package("b", dependencies={"a": "^1", "gone": "^1"}),
        "tools/processgrid.yaml": package("tools"),
    }
    assert where(check(["PGV067"], manifests)) == [
        ("PGV067", "a/processgrid.yaml", "/spec/dependencies/b"),
        ("PGV067", "b/processgrid.yaml", "/spec/dependencies/a"),
    ]


def test_a_dependency_unresolved_in_two_graphs_is_reported_with_the_ranges_of_each() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"tools": "^1", "units": "^3"}),
        "bench/processgrid.yaml": package("bench", dependencies={"tools": "^1", "units": "^4"}),
        "hall/processgrid.yaml": package("hall", dependencies={"tools": "^1", "units": "^4"}),
        "tools/processgrid.yaml": package("tools", dependencies={"units": "^2"}),
    }
    found = check(["PGV068"], manifests, files={})
    assert [(d.source, d.message) for d in found if d.source == "tools/processgrid.yaml"] == [
        ("tools/processgrid.yaml", "No version of 'units' satisfies ^2 and ^3."),
        ("tools/processgrid.yaml", "No version of 'units' satisfies ^2 and ^4."),
    ]
