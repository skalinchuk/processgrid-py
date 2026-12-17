"""``@skill``: the manifest it makes, and how the function is called."""

import asyncio
import inspect
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from tests.unit.authoring import units, weighing
from tests.unit.runtime.bench import TEXT, Package, process, record

from processgrid import Call, Engine, InvalidPackageError, SkillError, skill
from processgrid.authoring import addition_of
from processgrid.runtime.deployment import load

if TYPE_CHECKING:
    from processgrid.core._json import JsonObject


def test_the_manifest_of_a_function() -> None:
    addition = addition_of(weighing.weigh_sample)
    assert addition.manifest["metadata"] == {"name": "weigh-sample", "version": "1.0.0"}
    spec = addition.manifest["spec"]
    assert isinstance(spec, dict)
    assert spec["description"] == "Weigh a sample."
    assert spec["effects"] == ["network.read"]
    assert spec["implementation"] == {
        "kind": "code",
        "runtime": "python",
        "function": "weigh_sample",
        "source": {"file": "weighing.py", "include": [{"file": "units.py"}]},
    }
    given = spec["input"]
    assert isinstance(given, dict)
    assert given["required"] == ["id", "weightInKg"]
    assert given["additionalProperties"] is True
    assert addition.files == {
        "weighing.py": Path(inspect.getfile(weighing)).read_bytes(),
        "units.py": Path(inspect.getfile(units)).read_bytes(),
    }
    named = addition_of(weighing.add).manifest
    assert named["metadata"] == {"name": "add-up", "version": "2.1.0"}
    # The function is what it was.
    assert weighing.Scale.tare(weighing.Sample(id="S-1", weightInKg=Decimal(2))) == "S-1"


def chain() -> Package:
    """Return a package whose process calls the skills of ``weighing``."""
    sample = record(id=TEXT, weightInKg={"type": "number"})
    weight = record(sample=TEXT, grams={"type": "integer"}, key=TEXT)
    steps: JsonObject = {
        "weigh": {
            "kind": "skill",
            "uses": "weigh-sample@^1",
            "with": "${ input }",
            "next": "done",
        },
        "done": {"kind": "end", "output": "${ steps.weigh.output }"},
    }
    tare: JsonObject = {
        "tare": {"kind": "skill", "uses": "tare@^1", "with": "${ input }", "next": "add"},
        "add": {"kind": "skill", "uses": "add-up@^2", "with": [1, 2], "next": "done"},
        "done": {"kind": "end", "output": "${ steps.tare.output + string(steps.add.output) }"},
    }
    return Package(
        [
            process(steps, input_type=sample, output_type={**weight, "additionalProperties": True}),
            process(tare, name="tare-scale", input_type=sample),
        ]
    )


SKILLS = (weighing.weigh_sample, weighing.add, weighing.Scale.tare)


def test_a_decorated_function_is_run(tmp_path: Path) -> None:
    package = chain().write(tmp_path)

    async def main() -> None:
        async with Engine() as engine:
            await engine.load(package, skills=SKILLS)
            run = await engine.start("check", {"id": "S-1", "weightInKg": 0.25})
            output = {"sample": "S-1", "grams": 250, "key": f"{run}/weigh#1"}
            assert await engine.result(run) == output
            # Which code ran is pinned by its digest, and this covers the bytes of the files.
            pins = (await engine.history(run))[0]["pins"]
            assert isinstance(pins, list)
            assert len(pins) == 1

    asyncio.run(main())


def test_the_digest_covers_the_source(tmp_path: Path) -> None:
    """The same skill with one byte of an included file changed has another digest."""
    package = chain().write(tmp_path)
    additions = [addition_of(each) for each in SKILLS]
    key = ("Skill", "lab", "weigh-sample", "1.0.0")

    def digest() -> str:
        return asyncio.run(load(package, additions=additions)).contents[key].digest

    before = digest()
    assert digest() == before
    files = dict(additions[0].files)
    files["units.py"] += b"#"
    additions[0] = replace(additions[0], files=files)
    assert digest() != before


def test_values_that_the_type_refuses(tmp_path: Path) -> None:
    """A check that the schema cannot state, and a result of another type, are typed failures."""
    package = chain().write(tmp_path)

    async def main() -> None:
        async with Engine() as engine:
            await engine.load(package, skills=SKILLS)
            for name, value, message in (
                (
                    "check",
                    {"id": "S-1", "weightInKg": 4711},
                    "input-invalid: The input is not a Sam",
                ),
                ("tare-scale", {"id": "wrong", "weightInKg": 2}, "output-invalid: What was retur"),
            ):
                run = await engine.start(name, value)
                with pytest.raises(Exception, match=message) as failed:
                    await engine.result(run)
                # The message says what is wrong and not what the value was.
                assert "4711" not in str(failed.value)
            run = await engine.start("tare-scale", {"id": "S-1", "weightInKg": 2})
            assert await engine.result(run) == "S-13"

    asyncio.run(main())


@skill(effects=["no.such-effect"], description="Does something odd.")
def odd(value: str) -> str:
    return value


def test_an_effect_that_is_not_known_is_refused_when_the_package_is_loaded(
    tmp_path: Path,
) -> None:
    package = chain().write(tmp_path)
    with pytest.raises(InvalidPackageError, match=r"no\.such-effect"):
        asyncio.run(Engine().load(package, skills=[*SKILLS, odd]))


def _no_input() -> str:
    return ""


def _two_inputs(a: str, b: Call, c: str) -> str:
    return a + c + b.key


def _annotated(a: str) -> str:
    """Take its annotations from ``_with``."""
    return a


def _with(**annotations: object) -> object:
    """Return a function with other annotations, as an author may write them."""

    def own(a: str) -> str:
        return _annotated(a)

    own.__annotations__ = annotations
    return own


def _not_json(a: str) -> type:
    return type(a)


def _bare(a: str) -> str:
    return a


@pytest.mark.parametrize(
    ("function", "message"),
    [
        (_no_input, "must take its input"),
        (_two_inputs, "must take its input"),
        (_with(), "must annotate"),
        (_with(a="Nothing", **{"return": str}), "cannot be read"),
        (_not_json, "has no JSON Schema"),
        (_bare, "needs a docstring"),
        (_with(a=str), "must annotate"),
    ],
)
def test_a_function_that_cannot_be_a_skill(function: object, message: str) -> None:
    with pytest.raises(SkillError, match=message):
        skill(effects=[])(function)


def test_code_without_a_source_file_is_refused() -> None:
    scope: dict[str, object] = {}
    exec("def made(a: str) -> str:\n    'Made.'\n    return a\n", scope)  # noqa: S102 - the case

    def inner(a: str) -> str:
        """Is in a function."""
        return a

    with pytest.raises(SkillError, match="in no source file"):
        skill(effects=[])(scope["made"])
    with pytest.raises(SkillError, match="not at the top level"):
        skill(effects=[])(inner)
    with pytest.raises(SkillError, match=r"includes nothing\.py, which cannot be read"):
        skill(effects=[], include=["nothing.py"], description="It.")(_bare)
    with pytest.raises(SkillError, match="is not decorated with @skill"):
        addition_of(_bare)
