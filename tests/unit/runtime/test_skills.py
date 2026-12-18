"""How each implementation of a skill is run: code, composites and prompts."""

import asyncio
from decimal import Decimal
from pathlib import Path

import pytest
from tests.unit.runtime.bench import (
    NUMBER,
    TEXT,
    VIAL,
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
from tests.unit.runtime.test_agents import ENVIRONMENT, MODEL, Answers

from processgrid.core._json import JsonObject, JsonValue
from processgrid.ports import ModelResponse, ToolCall
from processgrid.runtime.deployment import InvalidPackageError


def one_skill(skill: JsonObject, code: str = "", **files: str) -> Package:
    """Return a package whose process calls ``skill``, with files by names that stand for paths."""
    metadata, spec = skill["metadata"], skill["spec"]
    assert isinstance(metadata, dict)
    assert isinstance(spec, dict)
    name = str(metadata["name"])
    checked = process(
        {"work": call(name), "done": done("work")},
        input_type=spec["input"],
        output_type=spec["output"],
    )
    return Package([skill, checked], code, files)


def run(package: Package, path: Path, value: object = None, **adapters: object) -> JsonObject:
    """Return the final event of a run of ``package``."""
    deployment = prepare(package, path)

    async def main() -> JsonObject:
        bench = Bench(**adapters)  # type: ignore[arg-type]  # the adapters of the bench
        final = await bench.final(await bench.start(deployment, value))
        await bench.history()
        return final

    return asyncio.run(main())


def test_code_is_given_the_key_the_attempt_and_the_connections(tmp_path: Path) -> None:
    code = """
def weigh(sample, call):
    lims = call.connections["lims"]
    assert "hidden" not in repr(call)
    return f"{call.key} {call.attempt} {lims.name} {lims.type} {lims.configuration['host']}"
"""
    declared: JsonObject = {
        "lab/lims": {
            "description": "A database.",
            "configuration": record(host=TEXT),
            "secrets": {"password": {"description": "One.", "required": True}},
        }
    }
    connection: JsonObject = {
        "type": "lab/lims",
        "configuration": {"host": "lims.example"},
        "secrets": {"password": {"secret": "password"}},
    }
    bound: JsonObject = {
        "connections": {"lims": {"connection": "lims-prod"}},
        "secretStore": {"store": "vault"},
    }
    package = one_skill(code_skill("weigh", connections={"lims": "lab/lims"}), code)
    package.manifests += [
        manifest("Connection", "lims-prod", connection, None),
        manifest("Environment", "bench", bound, None),
    ]
    package.spec = {"connectionTypes": declared}
    final = run(package, tmp_path, secrets={"password": "hidden"})
    assert final["output"] == "r1/work#1 1 lims-prod lab/lims lims.example"
    final = run(package, tmp_path / "again")
    message = "The secret 'password' is not there."
    assert final["error"] == {"type": "unavailable", "message": message}


def test_code_of_several_files(tmp_path: Path) -> None:
    """The entry module finds the modules that the skill includes, and no other."""
    skill = code_skill("weigh")
    spec = skill["spec"]
    assert isinstance(spec, dict)
    code = spec["implementation"]
    assert isinstance(code, dict)
    code["source"] = {
        "file": "../src/lab/entry.py",
        "include": [
            {"file": f"../src/lab/{name}.py"} for name in ("__init__", "units", "deep/scale")
        ],
    }
    files = {
        "src/lab/__init__.py": "UNIT = 'g'\n",
        "src/lab/units.py": "from . import UNIT\n\ndef write(x):\n    return f'{x} {UNIT}'\n",
        "src/lab/deep/scale.py": "from lab import units\nfrom ..units import write as again\n"
        "assert again is units.write\n",
        "src/lab/unlisted.py": "",
        "src/lab/entry.py": """
import decimal
import lab.units
import os.path
from .deep.scale import again
from .units import write
from .deep import scale

def weigh(sample):
    assert lab.units.write is write is again is scale.again
    if sample["vial"] == "other":
        from . import unlisted
    if sample["vial"] == "none":
        from .unlisted import x
    return write(decimal.Decimal("1.50"))
""",
    }
    package = one_skill(skill, **files)
    assert run(package, tmp_path)["output"] == "1.50 g"
    for vial, message in (
        ("other", "ImportError: cannot import name 'unlisted'"),
        ("none", "ImportError: the skill includes no module 'lab.unlisted'"),
    ):
        error = run(package, tmp_path / vial, {"vial": vial})["error"]
        assert isinstance(error, dict)
        assert str(error["message"]).startswith(message)


def several(entry: str, **modules: str) -> Package:
    """Return a package whose skill ``weigh`` includes ``modules`` beside its entry module."""
    skill = code_skill("weigh")
    spec = skill["spec"]
    assert isinstance(spec, dict)
    code = spec["implementation"]
    assert isinstance(code, dict)
    included: list[JsonValue] = [{"file": f"../src/{name}.py"} for name in modules]
    code["source"] = {"file": "../src/code.py", "include": included}
    return one_skill(skill, entry, **{f"src/{name}.py": text for name, text in modules.items()})


def test_calls_at_once_import_a_module_whole(tmp_path: Path) -> None:
    """A module that takes its time is run once, and no call finds it half run."""
    package = several(
        "def weigh(i):\n    from scale import show\n    return show(i)\n",
        scale="import time\ntime.sleep(0.2)\ndef show(i):\n    return i['vial']\n",
    )
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        bench = Bench()
        runs = [await bench.start(deployment, run=f"r{number}") for number in range(5)]
        assert [(await bench.final(run)).get("output") for run in runs] == ["V-1"] * 5

    asyncio.run(main())


def test_modules_that_import_each_other_in_two_threads(tmp_path: Path) -> None:
    """Each thread begins with another one; neither waits for what the other holds."""
    other = "import time\ntime.sleep(0.1)\nimport {0}\ndef show():\n    return '{0}'\n"
    package = several(
        "def weigh(i):\n    if i['vial'] == 'a':\n        import a as found\n"
        "    else:\n        import b as found\n    return found.show()\n",
        a=other.format("b"),
        b=other.format("a"),
    )
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        bench = Bench()
        runs = [await bench.start(deployment, {"vial": each}, run=each) for each in ("a", "b")]
        assert [(await bench.final(run)).get("output") for run in runs] == ["b", "a"]

    asyncio.run(main())


@pytest.mark.parametrize(
    ("function", "code", "message"),
    [
        (
            "Scale.weigh",
            "class Scale:\n    @staticmethod\n    def weigh(i):\n        return ''",
            None,
        ),
        ("weigh", "import os", "the code has no function 'weigh'."),
        ("weigh", "from os.path import join as weigh", "the code has no function 'weigh'."),
        ("weigh", "weigh = 1", "the code has no function 'weigh'."),
        ("Scale.weigh", "Scale = 1", "the code has no class 'Scale'."),
        (
            "Scale.weigh",
            "class Scale:\n    def weigh(i):\n        return ''",
            "the code has no function 'Scale.weigh'.",
        ),
        ("weigh", "raise ValueError('no scale')", "ValueError: no scale"),
        ("weigh", "def", "SyntaxError: invalid syntax"),
    ],
)
def test_the_function_is_one_of_the_code(
    function: str, code: str, message: str | None, tmp_path: Path
) -> None:
    skill = code_skill("weigh")
    spec = skill["spec"]
    assert isinstance(spec, dict)
    implementation = spec["implementation"]
    assert isinstance(implementation, dict)
    implementation["function"] = function
    final = run(one_skill(skill, code + "\n"), tmp_path)
    if message is None:
        assert final["output"] == ""
    else:
        error = final["error"]
        assert isinstance(error, dict)
        assert error["type"] == "execution-failed"
        assert str(error["message"]).startswith(message)


def test_code_that_is_not_that_of_the_pin_is_not_run(tmp_path: Path) -> None:
    """The specification: verification before delivery."""
    deployment = prepare(one_skill(code_skill("weigh"), "def weigh(i): return ''"), tmp_path)
    content = deployment.contents["Skill", "lab", "weigh", "1.0.0"]
    assert isinstance(content.files, dict)
    content.files[next(iter(content.files))] = b"def weigh(i): return 'other'"

    async def main() -> None:
        bench = Bench()
        error = (await bench.final(await bench.start(deployment)))["error"]
        message = "The code is not that of the pinned skill."
        assert error == {"type": "execution-failed", "message": message}

    asyncio.run(main())


def composite(result: str, *steps: JsonObject, output: JsonValue = None) -> JsonObject:
    spec: JsonObject = {
        "description": "Works in steps.",
        "input": VIAL,
        "output": TEXT if output is None else output,
        "effects": [],
        "implementation": {"kind": "composite", "steps": list[JsonValue](steps), "result": result},
    }
    return manifest("Skill", "prepare", spec)


def test_a_composite_runs_its_elements_in_order(tmp_path: Path) -> None:
    code = """
def weigh(sample, call):
    return {"grams": len(sample["vial"]), "key": call.key}

def show(weight):
    return f"{weight['grams']} g, {weight['key']}"
"""
    weight = record(grams=NUMBER, key=TEXT)
    package = one_skill(
        composite(
            "${ input.vial + ': ' + steps.show.output }",
            {"id": "first", "uses": "weigh@^1", "with": "${ input }"},
            {
                "id": "show",
                "uses": "show@^1",
                "with": {"grams": "${ steps.first.output.grams }", "key": "of ${ input.vial }"},
            },
        ),
        code,
    )
    package.manifests += [
        code_skill("weigh", output_type=weight),
        code_skill("show", input_type=weight),
    ]
    assert run(package, tmp_path)["output"] == "V-1: 3 g, of V-1"


def test_the_input_of_an_element_may_hold_a_list(tmp_path: Path) -> None:
    """Each item of a list is evaluated, in its order, and a literal is taken as it is."""
    marks: JsonObject = {"type": "array", "items": TEXT}
    package = one_skill(
        composite(
            "${ steps.join.output }",
            {
                "id": "join",
                "uses": "join@^1",
                "with": {"marks": ["${ input.vial }", "of ${ input.vial }", "x"], "times": 2},
            },
        ),
        "def join(i):\n    return '|'.join(i['marks'] * i['times'])\n",
    )
    package.manifests.append(code_skill("join", input_type=record(marks=marks, times=NUMBER)))
    assert run(package, tmp_path)["output"] == "V-1|of V-1|x|V-1|of V-1|x"


def test_the_failure_of_an_element_is_that_of_the_composite(tmp_path: Path) -> None:
    package = one_skill(
        composite("${ steps.a.output }", {"id": "a", "uses": "weigh@^1", "with": "${ input }"}),
        "def weigh(i):\n    raise ValueError('broken')\n",
    )
    package.manifests.append(code_skill("weigh"))
    message = "ValueError: broken"
    assert run(package, tmp_path)["error"] == {"type": "execution-failed", "message": message}

    package.manifests[0] = composite(
        "${ string(1 / (size(input.vial) - 3)) }",
        {"id": "a", "uses": "weigh@^1", "with": "${ input }"},
    )
    package.code = "def weigh(i): return ''\n"
    failed = run(package, tmp_path / "2")["error"]
    assert isinstance(failed, dict)
    assert failed["type"] == "expression-error"
    assert "payload" in failed


def prompt(template: JsonValue, variables: JsonObject, output: JsonValue = None) -> Package:
    skill: JsonObject = {
        "description": "Classifies.",
        "input": record(note=TEXT, grams={"type": "number"}, urgent={"type": "boolean"}),
        "output": TEXT if output is None else output,
        "effects": ["model.invoke"],
        "connections": {"assistant": "model-provider"},
        "implementation": {
            "kind": "prompt",
            "model": {"connection": "assistant", "parameters": {"temperature": 0}},
            "template": template,
            "variables": variables,
        },
    }
    package = one_skill(manifest("Skill", "classify", skill))
    package.manifests += [
        manifest("Environment", "bench", ENVIRONMENT, None),
        manifest("Connection", "model", MODEL, None),
    ]
    return package


NOTE: JsonObject = {"note": "{{urgent}}", "grams": Decimal("2.5"), "urgent": True}


def test_a_prompt_is_one_call_of_a_model(tmp_path: Path) -> None:
    """Each placeholder becomes the text of its variable, and the text is not read again."""
    package = prompt(
        {"file": "../prompts/classify.md"},
        {
            "note": "${ input.note }",
            "mass": "${ input.grams }",
            "urgent": "${ input.urgent }",
            "all": "${ {'b': [1], 'a': input.note} }",
            "count": "3",
        },
    )
    package.files = {
        "prompts/classify.md": "{{note}} {{mass}} {{ urgent }} {{all}} {{count}} ${ x }"
    }
    models = Answers(["fine"])
    assert run(package, tmp_path, NOTE, models=models)["output"] == "fine"
    (request,) = models.requests
    text = '{{urgent}} 2.5 true {"a":"{{urgent}}","b":[1]} 3 ${ x }'
    assert request.instructions == text
    assert (request.caller, request.key, request.turn) == ("classify", "r1/work#1", 1)
    assert (request.tools, request.turns, request.output) == ((), (), TEXT)
    assert request.parameters == {"temperature": 0}


def test_a_variable_without_a_value_leaves_no_text(tmp_path: Path) -> None:
    package = prompt("[{{note}}] [{{mass}}]", {"note": "${ input.note }", "mass": "1"})
    for each in package.manifests:
        if each["kind"] in ("Skill", "Process"):
            spec = each["spec"]
            assert isinstance(spec, dict)
            spec["input"] = {**record(note=TEXT), "required": []}
    models = Answers(["fine"])
    assert run(package, tmp_path, {}, models=models)["output"] == "fine"
    assert models.requests[0].instructions == "[] [1]"


@pytest.mark.parametrize(
    ("answer", "kind"),
    [
        (7, "output-invalid"),
        (ModelResponse(tool_calls=(ToolCall("x", {}),)), "output-invalid"),
        (ModelResponse(), "execution-failed"),
        (OSError("gone"), "execution-failed"),
    ],
)
def test_a_bad_answer_fails_a_prompt(answer: JsonValue, kind: str, tmp_path: Path) -> None:
    final = run(prompt("Classify.", {}), tmp_path, NOTE, models=Answers([answer]))
    error = final["error"]
    assert isinstance(error, dict)
    assert error["type"] == kind


def test_without_a_model_a_prompt_is_unavailable(tmp_path: Path) -> None:
    error = run(prompt("Classify.", {}), tmp_path, NOTE)["error"]
    message = "No model provider for 'example' is configured."
    assert error == {"type": "unavailable", "message": message}


def test_a_package_that_is_not_valid_is_refused_with_its_diagnostics(tmp_path: Path) -> None:
    with pytest.raises(InvalidPackageError) as refused:
        prepare(prompt("Classify {{who}}.", {}), tmp_path)
    assert refused.value.diagnostics
    assert refused.value.diagnostics[0].code in str(refused.value)
