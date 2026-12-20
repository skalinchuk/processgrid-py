"""Secrets and payload capture (``E-RED``): what a history and its copies never show."""

import asyncio
import hashlib
import json
import time
from pathlib import Path
from urllib.parse import quote, quote_plus

import pytest
from tests.unit.runtime.bench import (
    EVENT_SCHEMA,
    TEXT,
    Bench,
    Journal,
    Package,
    call,
    code_skill,
    done,
    follows_the_interpreter,
    manifest,
    of,
    prepare,
    process,
    record,
    types,
    until,
)
from tests.unit.runtime.test_agents import MODEL, Answers, agent_package

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.ports import ModelRequest, ModelResponse, TypedError
from processgrid.runtime.capture import Capture, reduce
from processgrid.runtime.deployment import Deployment
from processgrid.runtime.failures import error_json
from processgrid.runtime.jsondata import write_json
from processgrid.runtime.redaction import Redactor

PASSWORD = "s3cr3t-Pa$$"  # noqa: S105 - of these tests alone
AWKWARD = "p@ss/wörd 1+\"'"
DATABASE: JsonObject = {"type": "lab/lims", "configuration": {"host": "lims.example"}}


def secretive(code: str, output_type: JsonValue = None, **environment: JsonValue) -> Package:
    """Return a package whose skill is given the secret ``lims/password``."""
    bound: JsonObject = {
        "connections": {"lims": {"connection": "lims-prod"}},
        "secretStore": {"store": "vault", "prefix": "lab"},
        **environment,
    }
    connection: JsonObject = {**DATABASE, "secrets": {"password": {"secret": "lims/password"}}}
    anything: JsonObject = {"type": "object", "additionalProperties": TEXT}
    output = anything if output_type is None else output_type
    declared: JsonObject = {
        "lab/lims": {
            "description": "A database.",
            "configuration": record(host=TEXT),
            "secrets": {"password": {"description": "Its password.", "required": True}},
        }
    }
    return Package(
        [
            code_skill("weigh", output_type=output, connections={"lims": "lab/lims"}),
            manifest("Environment", "bench", bound, None),
            manifest("Connection", "lims-prod", connection, None),
            process({"weigh": call("weigh"), "done": done("weigh")}, output_type=output),
        ],
        code,
        spec={"connectionTypes": declared},
    )


SECRETS = {"lab/lims/password": PASSWORD}
HEAD = """
import logging

def weigh(sample, call):
    password = call.connections["lims"].secrets["password"]
"""


def seen_by_anybody(bench: Bench, final: JsonObject, history: list[JsonObject]) -> str:
    """Return everything that left the engine, as one text."""
    return write_json([final, *history, *(event for _, event in bench.telemetry.events)])


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (
            'return {"a": password, "b": f"pw={password};{password}", password: "key"}',
            {
                "output": {
                    "a": "[secret:lims/password]",
                    "b": "pw=[secret:lims/password];[secret:lims/password]",
                    "[secret:lims/password]": "key",
                }
            },
        ),
        (
            'raise ValueError(f"refused {password}!")',
            {
                "error": {
                    "type": "execution-failed",
                    "message": "ValueError: refused [secret:lims/password]!",
                }
            },
        ),
        (
            'raise ValueError("x" * 4090 + password)',
            {"error": {"type": "execution-failed", "message": "ValueError: " + "x" * 4084}},
        ),
    ],
)
def test_a_secret_is_replaced_before_the_result_is_recorded(
    body: str, expected: JsonObject, tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """E-RED-1, in strings, in names of members and in messages of errors."""
    deployment = prepare(secretive(f"{HEAD}    {body}\n"), tmp_path)

    async def main() -> None:
        store = Journal()
        bench = Bench(secrets=SECRETS, store=store)
        final = await bench.final(await bench.start(deployment))
        assert {name: final[name] for name in expected} == expected
        history = await bench.history()
        everything = seen_by_anybody(bench, final, history) + write_json([*store.grown("r1")])
        assert PASSWORD not in everything
        # What is compared is the text of JSON, which writes the secret as it is.
        assert json.dumps(PASSWORD) == f'"{PASSWORD}"'
        follows_the_interpreter(deployment.manifests, history)

    asyncio.run(main())
    assert PASSWORD not in caplog.text


def test_a_secret_is_replaced_in_what_a_model_and_a_person_say(tmp_path: Path) -> None:
    """E-RED-1 for the response of a model, the data of a signal and the reason of a person."""
    package = agent_package()
    connection: JsonObject = {
        "type": "model-provider",
        "configuration": {"provider": "example", "model": "example-2026-01-15"},
        "secrets": {"credentials": {"secret": "api-key"}},
    }
    environment: JsonObject = {
        "connections": {"assistant": {"connection": "model"}},
        "secretStore": {"store": "vault"},
    }
    package.manifests[1:3] = [
        manifest("Environment", "bench", environment, None),
        manifest("Connection", "model", connection, None),
    ]
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        go_on = asyncio.Event()

        class Leaks:
            def serves(self, provider: str) -> bool:
                return bool(provider)

            async def complete(self, request: ModelRequest) -> ModelResponse:
                key = await request.connection.credentials()
                await go_on.wait()
                return ModelResponse(output=f"my key is {key}")

        bench = Bench(models=Leaks(), secrets={"api-key": PASSWORD})
        run = await bench.start(deployment)
        await until(lambda: bench.redactor.text(PASSWORD) != PASSWORD)
        assert await bench.executor.signal(run, "go-on", {PASSWORD: [f"<{PASSWORD}>"]}, None)
        go_on.set()
        final = await bench.final(run)
        assert final["output"] == "my key is [secret:api-key]"
        history = await bench.history()
        hidden = "[secret:api-key]"
        assert of(history, "signal.received")[0]["payload"] == {hidden: [f"<{hidden}>"]}
        go_on.clear()
        again = await bench.start(deployment, {"vial": PASSWORD}, run="r2")
        await bench.executor.cancel(again, f"because {PASSWORD}", None)
        assert (await bench.final(again))["reason"] == f"because {hidden}"
        assert PASSWORD not in seen_by_anybody(bench, final, history + await bench.history("r2"))

    asyncio.run(main())


def test_an_output_is_of_its_type_after_the_replacement_too(tmp_path: Path) -> None:
    """E-RED-1 with E-HIST-8: a type that does not admit the replacement fails the step."""
    short: JsonObject = {"type": "string", "maxLength": 12}
    deployment = prepare(secretive(f"{HEAD}    return password\n", short), tmp_path)

    async def main() -> None:
        bench = Bench(secrets=SECRETS)
        final = await bench.final(await bench.start(deployment))
        error = final["error"]
        assert isinstance(error, dict)
        assert error["type"] == "output-invalid"
        assert "without the secret" in str(error["message"])

    asyncio.run(main())


def leaking(uses: str, **members: JsonValue) -> Package:
    """Return a package with a composite whose first element returns the secret.

    The second one, ``uses``, is given it: the process ``inner`` or the prompt ``show``.
    """
    sample = record(vial=TEXT)
    package = secretive(
        f"{HEAD}    return {{'vial': password}}\n\ndef shake(i):\n    return i['vial']\n",
        sample,
        **members,
    )
    elements: list[JsonValue] = [
        {"id": "one", "uses": "weigh@^1", "with": "${ input }"},
        {"id": "two", "uses": f"{uses}@^1", "with": "${ steps.one.output }"},
    ]
    both: JsonObject = {
        "description": "Both.",
        "input": sample,
        "output": TEXT,
        "effects": ["model.invoke"] if uses == "show" else [],
        "connections": {"lims": "lab/lims"},
        "implementation": {
            "kind": "composite",
            "steps": elements,
            "result": "${ steps.two.output }",
        },
    }
    inner: JsonObject = {"shake": call("shake"), "done": done("shake")}
    package.manifests[-1] = process({"both": call("both"), "done": done("both")})
    package.manifests += [
        manifest("Skill", "both", both),
        code_skill("shake"),
        process(inner, name="inner"),
    ]
    return package


def test_a_secret_goes_from_no_element_to_the_next(tmp_path: Path) -> None:
    """E-RED-1 for the history of a run that an element starts, and for its telemetry."""
    deployment = prepare(leaking("inner"), tmp_path)

    async def main() -> None:
        store = Journal()
        bench = Bench(secrets=SECRETS, store=store)
        final = await bench.final(await bench.start(deployment))
        hidden = "[secret:lims/password]"
        assert final["output"] == hidden
        (nested,) = {name for name, _ in store.appended} - {"r1"}
        assert store.grown(nested)[0]["input"] == {"vial": hidden}
        appended = [event for _, events in store.appended for event in events]
        assert PASSWORD not in seen_by_anybody(bench, final, appended)

    asyncio.run(main())


def test_a_secret_goes_from_no_element_to_a_model(tmp_path: Path) -> None:
    package = leaking("show")
    package.manifests.append(manifest("Connection", "model", MODEL, None))
    bound = package.manifests[1]["spec"]
    assert isinstance(bound, dict)
    assert isinstance(bound["connections"], dict)
    bound["connections"]["assistant"] = {"connection": "model"}
    both = package.manifests[4]["spec"]
    assert isinstance(both, dict)
    both["connections"] = {"lims": "lab/lims", "assistant": "model-provider"}
    show: JsonObject = {
        "description": "Shows.",
        "input": record(vial=TEXT),
        "output": TEXT,
        "effects": ["model.invoke"],
        "connections": {"assistant": "model-provider"},
        "implementation": {
            "kind": "prompt",
            "model": {"connection": "assistant"},
            "template": "Show {{ vial }}.",
            "variables": {"vial": "${ input.vial }"},
        },
    }
    package.manifests.append(manifest("Skill", "show", show))
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        models = Answers(["shown"])
        bench = Bench(secrets=SECRETS, models=models)
        assert (await bench.final(await bench.start(deployment)))["output"] == "shown"
        (request,) = models.requests
        assert request.instructions == "Show [secret:lims/password]."

    asyncio.run(main())


def test_an_input_is_of_its_type_after_the_replacement_too(tmp_path: Path) -> None:
    """That of a run which a caller starts, and that of one which a step starts."""
    short = record(vial={"type": "string", "maxLength": 5})
    ended: JsonObject = {"done": {"kind": "end", "output": "x"}}
    steps: JsonObject = {"work": call("inner"), "done": done("work")}
    package = Package(
        [process(steps, input_type=short), process(ended, name="inner", input_type=short)]
    )
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        bench = Bench()
        run = await bench.start(deployment)
        bench.redactor.add("pin", "V-1")
        error = (await bench.final(run))["error"]
        message = "The input of 'inner' is not of its input type without the secret in it."
        assert error == {"type": "input-invalid", "message": message}
        with pytest.raises(ValueError, match="not of the input type without the secret"):
            await bench.start(deployment, run="r2")
        assert await bench.store.read("r2") == ()

    asyncio.run(main())


def test_a_secret_is_replaced_after_a_restart_too(tmp_path: Path) -> None:
    """E-RED-1: the engine resolved it for the run, whichever process of the engine it was."""
    package = secretive(f"{HEAD}    return {{}}\n")
    until_told: JsonObject = {"type": "signal", "signal": "go-on", "payload": TEXT}
    package.manifests[-1] = process(
        {
            "weigh": call("weigh", after="wait"),
            "wait": {"kind": "wait", "until": until_told, "next": "done"},
            "done": done("wait"),
        }
    )
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        store = Journal()
        first = Bench(secrets=SECRETS, store=store)
        await first.executor.settled(await first.start(deployment))
        await first.executor.close()
        second = Bench(secrets=SECRETS, store=store)
        await second.executor.resume(deployment, "r1")
        run = second.executor.run("r1")
        assert await second.executor.signal(run, "go-on", f"pw {PASSWORD}", None)
        assert (await second.final(run))["output"] == "pw [secret:lims/password]"
        assert PASSWORD not in write_json([*store.grown("r1")])

    asyncio.run(main())


def test_what_a_person_says_of_himself_holds_no_secret(tmp_path: Path) -> None:
    """E-RED-1 also where a principal is expected."""
    steps: JsonObject = {
        "wait": {"kind": "wait", "until": {"type": "signal", "signal": "x"}, "next": "done"},
        "done": {"kind": "end", "output": "x"},
    }
    deployment = prepare(Package([process(steps)]), tmp_path)

    async def main() -> None:
        bench = Bench()
        bench.redactor.add("key", "hunter2")
        run = await bench.start(deployment)
        with pytest.raises(ValueError, match="/by"):
            await bench.executor.signal(run, "go-on", None, "user:hunter2")
        assert types(await bench.history())[-1] == "step.scheduled"

    asyncio.run(main())


@pytest.mark.parametrize(
    "written",
    [
        quote(AWKWARD),
        quote(AWKWARD, safe=""),
        quote_plus(AWKWARD),
        json.dumps(AWKWARD)[1:-1],
        json.dumps(AWKWARD, ensure_ascii=False)[1:-1],
        repr(AWKWARD)[1:-1],
    ],
)
def test_a_secret_is_found_as_messages_write_it(written: str) -> None:
    redactor = Redactor()
    redactor.add("key", AWKWARD)
    assert redactor.text(f"GET /?key={written}&x") == "GET /?key=[secret:key]&x"


def test_a_secret_with_what_cannot_be_written_is_replaced_in_an_error() -> None:
    redactor = Redactor()
    redactor.add("key", "a\udcffb")
    error = error_json(TypedError("unavailable", "no a\udcffb"), redactor)
    assert error == {"type": "unavailable", "message": "no [secret:key]"}


def test_the_longest_secret_is_replaced_whole() -> None:
    redactor = Redactor()
    assert redactor.text("abc") == "abc"
    redactor.add("empty", "")
    redactor.add("short", "abc")
    redactor.add("long", "abcdef")
    redactor.add("again", "abc")
    assert redactor.text("abcdefabc") == "[secret:long][secret:short]"
    assert redactor.value([1, None, True, {"abc": "abc"}]) == [
        1,
        None,
        True,
        {"[secret:short]": "[secret:short]"},
    ]


def test_a_secret_that_a_replacement_would_form_is_replaced_too() -> None:
    redactor = Redactor()
    redactor.add("one", "xx")
    redactor.add("two", "a[secret:one]b")
    assert redactor.text("axxb") == "[secret:two]"


# --- Payload capture -----------------------------------------------------------------------------


def captured(**modes: JsonValue) -> Package:
    """Return a package whose skill fails with a payload for the vial ``bad``."""
    code = """
from processgrid.ports import TypedError

def weigh(sample):
    if sample["vial"] == "bad":
        raise TypedError("lab/bad", "It is bad.", {"vial": "bad"})
    return "12 g"
"""
    environment = manifest("Environment", "bench", {"payloadCapture": dict(modes)}, None)
    steps: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    return Package([code_skill("weigh"), process(steps), environment], code)


def run_once(deployment: Deployment, vial: str) -> tuple[Bench, JsonObject, Journal]:
    store = Journal()

    async def main() -> tuple[Bench, JsonObject, Journal]:
        bench = Bench(store=store)
        return bench, await bench.final(await bench.start(deployment, {"vial": vial})), store

    return asyncio.run(main())


def test_everything_is_kept_in_the_mode_full(tmp_path: Path) -> None:
    """E-RED-2: the default; the history is not touched, and no event has ``redacted``."""
    deployment = prepare(captured(), tmp_path)
    bench, final, store = run_once(deployment, "V-1")
    history = asyncio.run(bench.history())
    assert final["output"] == "12 g"
    assert history == store.grown("r1")
    assert store.reduced == []
    assert not any("redacted" in event for event in history)


def test_a_payload_is_reduced_when_the_run_has_ended(tmp_path: Path) -> None:
    """E-RED-2 and E-RED-3: whole while the run goes on, and reduced in the store once it ended."""
    deployment = prepare(captured(inputs="digest", outputs="none"), tmp_path)
    bench, final, store = run_once(deployment, "V-1")
    # The interpreter and the caller have the value; E-RED-4.
    assert final["output"] == "12 g"
    grown = store.grown("r1")
    assert not any("redacted" in event for event in grown)
    follows_the_interpreter(deployment.manifests, grown)
    assert store.reduced == ["r1"]

    history = asyncio.run(bench.history())
    canonical = b'{"vial":"V-1"}'
    assert history[0]["redacted"] == {
        "/input": {
            "capture": "digest",
            "digest": "sha256:" + _sha256(canonical),
            "length": len(canonical),
        }
    }
    assert history[0]["input"] is None
    completed = of(history, "step.completed")[0]
    assert completed["output"] is None
    assert completed["redacted"] == {"/output": {"capture": "none"}}
    assert history[-1]["redacted"] == {"/output": {"capture": "none"}}
    # Nothing but payloads is reduced.
    for before, after in zip(grown, history, strict=True):
        assert {**after, "redacted": 0} == {**before, "redacted": 0} | {
            name: None for name in ("input", "output") if name in before
        }


def test_every_copy_that_leaves_a_running_engine_is_reduced(tmp_path: Path) -> None:
    """E-RED-2: telemetry, and the history asked for while the run still needs the values."""
    package = captured(inputs="none", outputs="none")
    steps: JsonObject = {
        "weigh": call("weigh", after="rest"),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
        "done": done("weigh"),
    }
    package.manifests[1] = process(steps)
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        bench = Bench()
        run = await bench.start(deployment)
        await until(lambda: any(event.type == "timer.started" for event in run.events))
        for copy in (await bench.executor.history(run), [e for _, e in bench.telemetry.events]):
            assert copy[0]["input"] is None
            assert of(copy, "step.completed")[0]["output"] is None
        assert (await bench.history())[0]["input"] == {"vial": "V-1"}
        await bench.advance(hours=1)
        assert (await bench.final(run))["output"] == "12 g"
        # The history that is kept is the one that is given out, and it is reduced once only.
        assert await bench.executor.history(run) == await bench.history()
        assert [event for _, event in bench.telemetry.events] == await bench.history()

    asyncio.run(main())


@pytest.mark.parametrize("vial", ["V-1", "bad"])
@pytest.mark.parametrize("mode", ["full", "digest", "none"])
def test_every_copy_of_a_history_is_valid(mode: str, vial: str, tmp_path: Path) -> None:
    """E-RED-5: the live history and the retained one are valid against the schema of events."""
    deployment = prepare(captured(inputs=mode, outputs=mode), tmp_path)
    bench, final, store = run_once(deployment, vial)
    retained = asyncio.run(bench.history())  # This validates it.
    for event in [*store.grown("r1"), final]:
        assert _spec.schema_set().validate(event, EVENT_SCHEMA) == ()
        assert "redacted" not in event
    assert types(retained) == types(store.grown("r1"))
    if vial == "bad" and mode == "none":
        error = of(retained, "run.failed")[0]["error"]
        assert error == {"type": "lab/bad", "message": "It is bad.", "payload": None}
        assert retained[-1]["redacted"] == {"/error/payload": {"capture": "none"}}


def test_each_payload_has_the_mode_that_the_table_gives_it() -> None:
    """E-RED-2 and E-RED-3: every payload value of every event, at its own place."""
    inputs = {
        "run.started": "input",
        "step.scheduled": "input",
        "agent.tool-call-requested": "arguments",
        "agent.approval-requested": "arguments",
        "agent.guardrail-requested": "value",
    }
    outputs = {
        "run.completed": "output",
        "step.completed": "output",
        "agent.model-call-completed": "output",
        "agent.tool-call-completed": "output",
        "agent.guardrail-completed": "verdict",
        "subprocess.completed": "output",
        "signal.received": "payload",
        "human-task.answered": "answer",
    }
    none: JsonObject = {"capture": "none"}
    for table, capture in ((inputs, Capture("none", "full")), (outputs, Capture("full", "none"))):
        other = Capture(capture.outputs, capture.inputs)
        for kind, name in table.items():
            event: JsonObject = {"type": kind, name: {"a": 1}}
            assert reduce(event, capture) == {
                "type": kind,
                name: None,
                "redacted": {f"/{name}": none},
            }
            assert reduce(event, other) == event
            assert reduce({"type": kind}, capture) == {"type": kind}
            assert event[name] == {"a": 1}
    started: JsonObject = {"type": "map.started", "items": [1, "b"]}
    assert reduce(started, Capture("none", "full")) == {
        "type": "map.started",
        "items": [None, None],
        "redacted": {"/items/0": none, "/items/1": none},
    }
    calls: JsonObject = {
        "type": "agent.model-call-completed",
        "toolCalls": [{"name": "a", "arguments": {}}],
    }
    assert reduce(calls, Capture("full", "none")) == {
        "type": "agent.model-call-completed",
        "toolCalls": [{"name": "a", "arguments": None}],
        "redacted": {"/toolCalls/0/arguments": none},
    }
    triggered: JsonObject = {"type": "run.started", "trigger": {"name": "t", "context": 1}}
    assert reduce(triggered, Capture("none", "full"))["redacted"] == {"/trigger/context": none}
    ended: JsonObject = {"type": "step.completed", "state": {}}
    assert reduce(ended, Capture("full", "none"))["redacted"] == {"/state": none}


def test_the_digest_is_that_of_the_specification() -> None:
    """E-RED-3: the digest of the JSON value, and the length of its canonical form."""
    reduced = reduce({"type": "run.started", "input": {"b": 1, "a": "é"}}, Capture("digest"))
    assert reduced["redacted"] == {
        "/input": {
            "capture": "digest",
            "digest": "sha256:" + _sha256('{"a":"é","b":1}'.encode()),
            "length": 16,
        }
    }


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def test_the_places_of_a_long_list_are_reduced_in_order() -> None:
    items: list[JsonValue] = [{"n": number} for number in range(12)]
    event: JsonObject = {"type": "map.started", "items": items}
    reduced = reduce(event, Capture("digest"))
    assert reduced["items"] == [None] * 12
    redacted = reduced["redacted"]
    assert isinstance(redacted, dict)
    assert list(redacted) == [f"/items/{index}" for index in range(12)]
    single = [reduce({"type": "run.started", "input": item}, Capture("digest")) for item in items]
    assert list(redacted.values()) == [_records(each)["/input"] for each in single]
    assert event == {"type": "map.started", "items": [{"n": number} for number in range(12)]}


def _records(event: JsonObject) -> JsonObject:
    found = event["redacted"]
    assert isinstance(found, dict)
    return found


def test_the_cost_of_a_reduction_grows_with_the_list_and_not_its_square() -> None:
    """Ten times the items take about ten times as long, where copies of the list take a hundred."""

    def cost(count: int) -> float:
        event: JsonObject = {"type": "map.started", "items": list[JsonValue](range(count))}

        def once() -> float:
            before = time.process_time()
            reduce(event, Capture("none"))
            return time.process_time() - before

        return min(once() for _ in range(5))

    assert cost(40_000) < 35 * cost(4_000)
