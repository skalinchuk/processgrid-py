"""Loading a package, and what the engine says it cannot run."""

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import TypedDict

import pytest
from tests.unit.runtime.bench import (
    TEXT,
    Bench,
    Package,
    call,
    code_skill,
    done,
    manifest,
    prepare,
    process,
    record,
)
from tests.unit.runtime.test_agents import agent_package

from processgrid.authoring import addition_of, skill
from processgrid.core._json import JsonObject
from processgrid.runtime.deployment import Addition, Deployment, InvalidPackageError, Support, load
from processgrid.runtime.directories import PathError

STEPS: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}


def runs_none(package: str, name: str) -> bool:
    """Run no skill."""
    del package, name
    return False


def nothing() -> Support:
    """Return what an engine without adapters can do."""

    async def secret(_: str) -> None:
        return None

    return Support(runs=runs_none, serves=lambda _: False, secret=secret)


def codes(deployment: Deployment, support: Support) -> list[tuple[str, str]]:
    process = deployment.processes("check")[-1]
    found = asyncio.run(deployment.obstacles(process, support))
    return [(each.code, each.pointer) for each in found]


def test_a_dependency_is_read_from_the_directory_beside(tmp_path: Path) -> None:
    """Its skills, its schema files and the digests of both."""
    skill = code_skill("weigh", input_type={"$ref": "../types/vial.schema.json"})
    vial = json.dumps(
        {
            **record(vial={"$ref": "#/$defs/Id"}, next={"$ref": "#/$defs/Next"}),
            "required": ["vial"],
            "$defs": {"Id": {"$ref": "id.schema.json"}, "Next": record()},
        }
    )
    files = {"types/vial.schema.json": vial, "types/id.schema.json": json.dumps(TEXT)}
    other = Package([skill], "def weigh(i): return i['vial']\n", files, "tools")
    other.spec = {"exports": {"skills": ["weigh"]}}
    other.write(tmp_path)
    checked = process({"weigh": call("weigh"), "done": done("weigh")})
    package = Package([checked], spec={"dependencies": {"tools": "^1"}})
    deployment = prepare(package, tmp_path)
    assert deployment.contents["Skill", "tools", "weigh", "1.0.0"].is_intact()

    async def main() -> None:
        bench = Bench()
        assert (await bench.final(await bench.start(deployment)))["output"] == "V-1"

    asyncio.run(main())


def test_types_of_schema_files_hold_for_values_and_expressions(tmp_path: Path) -> None:
    """An input is checked against them, and so is every edge and expression over them."""
    vials: JsonObject = {"type": "array", "items": TEXT, "minItems": 1}
    file = {"types/vials.schema.json": json.dumps(vials)}
    taken: JsonObject = record(vials={"$ref": "../types/vials.schema.json"})

    def package(expression: str) -> Package:
        skill = code_skill("weigh", input_type=record(vials=vials))
        step: JsonObject = {**call("weigh"), "with": {"vials": expression}}
        steps: JsonObject = {"weigh": step, "done": done("weigh")}
        checked = process(steps, input_type=taken)
        return Package([skill, checked], "def weigh(i): return i['vials'][0]\n", file)

    # A list that "filter" gives has no least length, so the edge does not hold.
    with pytest.raises(InvalidPackageError) as refused:
        prepare(package("${ input.vials.filter(v, v != '') }"), tmp_path / "edge")
    assert [found.code for found in refused.value.diagnostics] == ["PGV021"]
    deployment = prepare(package("${ input.vials }"), tmp_path / "path")
    found = deployment.processes("check")[-1]
    assert deployment.admits_input(found, {"vials": ["V-1"]})
    assert not deployment.admits_input(found, {"vials": []})
    assert not deployment.admits_input(found, {"vials": [1]})

    async def main() -> None:
        bench = Bench()
        run = await bench.start(deployment, {"vials": ["V-1"]})
        assert (await bench.final(run))["output"] == "V-1"

    asyncio.run(main())
    with pytest.raises(InvalidPackageError) as refused:
        prepare(package("${ input.vials.map(v, v + 1) }"), tmp_path / "wrong")
    assert {found.code[:3] for found in refused.value.diagnostics} == {"PGX"}


def test_a_dependency_that_is_not_there_is_reported(tmp_path: Path) -> None:
    package = Package([process(STEPS)], spec={"dependencies": {"tools": "^1"}})
    with pytest.raises(InvalidPackageError) as refused:
        prepare(package, tmp_path)
    assert "tools" in str(refused.value)


def test_the_environment_is_the_only_one_or_the_one_that_is_named(tmp_path: Path) -> None:
    environments = [manifest("Environment", name, {}, None) for name in ("prod", "test")]
    package = Package([code_skill("weigh"), process(STEPS), *environments])
    root = package.write(tmp_path)
    with pytest.raises(PathError, match="several environments, name one of: prod, test"):
        asyncio.run(load(root))
    with pytest.raises(PathError, match="no environment 'stage'"):
        asyncio.run(load(root, environment="stage"))
    assert asyncio.run(load(root, environment="test")).environment.name == "test"
    without = Package([code_skill("weigh"), process(STEPS)], name="without")
    assert prepare(without, tmp_path).environment.name == "local"


def test_what_is_no_package_is_refused(tmp_path: Path) -> None:
    with pytest.raises(PathError, match="is not a directory"):
        asyncio.run(load(tmp_path / "nothing"))
    with pytest.raises(PathError, match=r"is not a package: it has no processgrid\.yaml"):
        asyncio.run(load(tmp_path))
    (tmp_path / "processgrid.yaml").write_text("[")
    with pytest.raises((PathError, InvalidPackageError)):
        asyncio.run(load(tmp_path))


def test_code_that_the_engine_cannot_run(tmp_path: Path) -> None:
    artifact: JsonObject = {
        "kind": "code",
        "runtime": "python",
        "function": "weigh",
        "artifact": {
            "name": "lab-tools",
            "version": "1.0.0",
            "digest": "sha256:" + "0" * 64,
            "module": "lab.tools",
        },
    }
    typescript: JsonObject = {
        "kind": "code",
        "runtime": "typescript",
        "function": "weigh",
        "source": {"file": "../src/code.ts"},
    }
    found: list[tuple[str, str]] = []
    for index, implementation in enumerate((artifact, typescript)):
        skill = code_skill("weigh")
        spec = skill["spec"]
        assert isinstance(spec, dict)
        spec["implementation"] = implementation
        package = Package([skill, process(STEPS)], files={"src/code.ts": ""}, name=f"lab{index}")
        deployment = prepare(package, tmp_path)
        found += codes(deployment, nothing())
        # An executor that runs the skill does not need its code.
        able = Support(lambda package, name: name == "weigh", lambda _: False, nothing().secret)
        assert codes(deployment, able) == []
    assert found == [
        ("PGV091", "/spec/implementation/artifact"),
        ("PGV091", "/spec/implementation/runtime"),
    ]


def test_a_model_that_the_engine_does_not_reach(tmp_path: Path) -> None:
    deployment = prepare(agent_package(), tmp_path)
    assert codes(deployment, nothing()) == [("PGV042", "/spec/configuration/provider")]
    serves = Support(runs_none, lambda name: name == "example", nothing().secret)
    assert codes(deployment, serves) == []


def test_a_secret_that_is_not_there(tmp_path: Path) -> None:
    secrets: JsonObject = {"password": {"description": "One.", "required": True}}
    declared: JsonObject = {
        "lab/lims": {"description": "It.", "configuration": record(), "secrets": secrets}
    }
    connection: JsonObject = {"type": "lab/lims", "secrets": {"password": {"secret": "lims"}}}
    bound: JsonObject = {
        "connections": {"lims": {"connection": "prod"}},
        "secretStore": {"store": "vault", "prefix": "lab"},
    }
    package = Package(
        [
            code_skill("weigh", connections={"lims": "lab/lims"}),
            process(STEPS),
            manifest("Connection", "prod", connection, None),
            manifest("Environment", "bench", bound, None),
        ],
        spec={"connectionTypes": declared},
    )
    deployment = prepare(package, tmp_path)
    assert codes(deployment, nothing()) == [("PGV041", "/spec/secrets/password/secret")]
    asked: list[str] = []

    async def secret(name: str) -> str:
        asked.append(name)
        return "value"

    assert codes(deployment, Support(runs_none, lambda _: False, secret)) == []
    assert asked == ["lab/lims"]


class Vial(TypedDict):
    vial: str


def weigh_two(sample: Vial) -> str:
    """Weigh a vial."""
    return f"two {sample['vial']} "


def weigh_three(sample: Vial) -> str:
    """Weigh a vial otherwise."""
    return f"three {sample['vial']}"


def added(version: str, function: Callable[[Vial], str]) -> Addition:
    """Return the skill ``weigh`` in ``version``, which is ``function``."""
    return addition_of(skill(name="weigh", version=version, effects=[])(function))


def test_a_skill_from_python_is_of_one_version(tmp_path: Path) -> None:
    """Another version of it, on the disk or from Python too, keeps its own code."""
    steps: JsonObject = {
        version: {**call("weigh", after=after), "uses": f"weigh@{version[1]}.0.0"}
        for version, after in (("v1", "v2"), ("v2", "v3"), ("v3", "done"))
    }
    outputs = "${ steps.v1.output + steps.v2.output + steps.v3.output }"
    steps["done"] = {"kind": "end", "output": outputs}
    package = Package([code_skill("weigh"), process(steps)], "def weigh(i):\n    return 'disk '\n")
    root = package.write(tmp_path)

    async def main() -> None:
        additions = [added("2.0.0", weigh_two), added("3.0.0", weigh_three)]
        deployment = await load(root, additions=additions)
        bench = Bench()
        final = await bench.final(await bench.start(deployment))
        assert final["output"] == "disk two V-1 three V-1"

        for twice in (
            [added("2.0.0", weigh_two), added("2.0.0", weigh_three)],
            [added("1.0.0", weigh_two)],
        ):
            with pytest.raises(InvalidPackageError, match="weigh"):
                await load(root, additions=twice)

    asyncio.run(main())


def test_the_newest_version_of_a_process_is_the_last(tmp_path: Path) -> None:
    old, new = process(STEPS), process(STEPS)
    metadata = old["metadata"]
    assert isinstance(metadata, dict)
    metadata["version"] = "0.9.0"
    files = {"manifests/old.yaml": json.dumps(old)}
    deployment = prepare(Package([code_skill("weigh"), new], files=files), tmp_path)
    assert [str(each.version) for each in deployment.processes("check")] == ["0.9.0", "1.0.0"]
    assert deployment.processes("other") == []
