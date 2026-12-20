"""Runs that a run starts: child runs, and agents and processes in the place of a skill."""

import asyncio
from collections.abc import Sequence
from pathlib import Path

import pytest
from tests.unit.runtime.bench import (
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
    quiet,
    types,
    until,
    within,
)
from tests.unit.runtime.test_agents import Answers, agent_package, asks
from tests.unit.runtime.test_executor import Works, forever, weighed

from processgrid.adapters.memory import MemoryStore, RecordedSkillResult, ScriptedSkills
from processgrid.core._json import JsonObject, JsonValue
from processgrid.ports import SkillRequest, TypedError
from processgrid.runtime.capture import Capture, reduce
from processgrid.runtime.executor import EngineError


def parent(**members: JsonValue) -> Package:
    """Return a package whose process runs another, ``inner``, which calls a skill."""
    steps: JsonObject = {
        "inside": {
            "kind": "subprocess",
            "uses": "inner@^1",
            "with": "${ input }",
            "next": "done",
            **members,
        },
        "done": done("inside"),
    }
    if members.get("mode") == "detached":
        steps["done"] = {"kind": "end", "output": "left"}
    inner: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    return Package([code_skill("weigh"), process(steps), process(inner, name="inner")])


def test_a_child_run_gets_what_the_rule_says(tmp_path: Path) -> None:
    """C-APPLY-9 and C-APPLY-10, for a child that completes."""
    deployment = prepare(parent(), tmp_path)

    async def main() -> None:
        bench = Bench(executors=[Works(weighed)])
        assert (await bench.final(await bench.start(deployment)))["output"] == "weigh 1"
        history, child = await bench.history(), await bench.history("r1~1")
        started, first = of(history, "subprocess.started")[0], child[0]
        assert started["runId"] == "r1~1"
        pin = started["process"]
        assert isinstance(pin, dict)
        assert first["process"] == {name: pin[name] for name in pin if name != "kind"}
        assert first["input"] == {"vial": "V-1"}
        assert first["environment"] == history[0]["environment"]
        assert first["parent"] == {
            "runId": "r1",
            "activation": "inside#1",
            "attempt": 1,
            "mode": "sync",
        }
        assert "trigger" not in first
        pins = first["pins"]
        assert isinstance(pins, list)
        assert [each["reference"] for each in pins if isinstance(each, dict)] == ["weigh@^1"]
        ended = of(history, "subprocess.completed")[0]
        assert (ended["runId"], ended["output"]) == ("r1~1", "weigh 1")
        follows_the_interpreter(deployment.manifests, history)
        follows_the_interpreter(deployment.manifests, child)

    asyncio.run(main())


def test_the_failure_of_a_child_is_that_of_its_step(tmp_path: Path) -> None:
    """C-APPLY-10; each attempt is a run of its own with the input of the first (C-APPLY-9)."""
    deployment = prepare(parent(retry={"maxAttempts": 2}), tmp_path)

    async def main() -> None:
        async def broken(_: SkillRequest) -> JsonValue:
            raise TypedError("lab/broken", "It broke.", {"a": 1})

        bench = Bench(executors=[Works(broken)])
        final = await bench.final(await bench.start(deployment))
        error: JsonObject = {"type": "lab/broken", "message": "It broke.", "payload": {"a": 1}}
        assert final["error"] == error
        failed = of(await bench.history(), "subprocess.failed")
        assert [event["runId"] for event in failed] == ["r1~1", "r1~2"]
        assert (await bench.history("r1~2"))[0]["input"] == {"vial": "V-1"}
        follows_the_interpreter(deployment.manifests, await bench.history())

    asyncio.run(main())


def test_the_cancellation_of_a_parent_reaches_its_child(tmp_path: Path) -> None:
    """C-APPLY-11, and no result of the child in the parent, which has ended."""
    deployment = prepare(parent(), tmp_path)

    async def main() -> None:
        works = Works(forever)
        bench = Bench(executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        await bench.executor.cancel(run, None, "user:ada")
        assert (await bench.final(run))["type"] == "run.cancelled"
        child = bench.executor.run("r1~1")
        assert (await bench.final(child))["type"] == "run.cancelled"
        assert len(of(await bench.history("r1~1"), "run.cancel-requested")) == 1
        await quiet()
        assert types(await bench.history())[-1] == "run.cancelled"

    asyncio.run(main())


def test_a_child_that_is_being_created_is_cancelled_too(tmp_path: Path) -> None:
    """C-APPLY-11, when the request comes before the child run is in the store."""
    deployment = prepare(parent(), tmp_path)

    class Slow(Journal):
        async def read(self, run: str) -> tuple[JsonObject, ...]:
            await quiet()
            return await super().read(run)

    async def main() -> None:
        bench = Bench(store=Slow(), executors=[Works(forever)])
        run = await bench.start(deployment)
        await bench.executor.cancel(run, None, None)
        await bench.final(run)
        await until(lambda: "r1~1" in {name for name, _ in bench.telemetry.events})
        assert (await bench.final(bench.executor.run("r1~1")))["type"] == "run.cancelled"

    asyncio.run(main())


def test_a_child_that_is_cancelled_fails_its_step(tmp_path: Path) -> None:
    """C-APPLY-10, its third case."""
    deployment = prepare(parent(), tmp_path)

    async def main() -> None:
        works = Works(forever)
        bench = Bench(executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        await bench.executor.cancel(bench.executor.run("r1~1"), "Not needed.", None)
        error = (await bench.final(run))["error"]
        assert error == {"type": "cancelled", "message": "Not needed."}

    asyncio.run(main())


def test_the_end_of_a_detached_child_is_not_recorded_in_its_parent(tmp_path: Path) -> None:
    """C-APPLY-10, its last sentence."""
    deployment = prepare(parent(mode="detached"), tmp_path)

    async def main() -> None:
        bench = Bench(executors=[Works(weighed)])
        assert (await bench.final(await bench.start(deployment)))["output"] == "left"
        await until(lambda: "r1~1" in {name for name, _ in bench.telemetry.events})
        assert (await bench.final(bench.executor.run("r1~1")))["output"] == "weigh 1"
        assert not any(kind.startswith("subprocess.c") for kind in types(await bench.history()))

    asyncio.run(main())


@pytest.mark.parametrize("mode", ["sync", "detached"])
def test_a_child_that_cannot_be_created_fails_its_step(mode: str, tmp_path: Path) -> None:
    """C-APPLY-9, its last paragraph."""
    deployment = prepare(parent(mode=mode), tmp_path)

    class Full(MemoryStore):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if run != "r1":
                raise OSError("no space is left")
            await super().append(run, events)

    async def main() -> None:
        bench = Bench(store=Full())
        final = await bench.final(await bench.start(deployment))
        if mode == "sync":
            message = "The child run could not be created."
            assert final["error"] == {"type": "unavailable", "message": message}
        else:
            assert final["output"] == "left"

    asyncio.run(main())


def test_a_child_that_cannot_go_on_stops_its_parent(tmp_path: Path) -> None:
    """Nobody waits for ever for a run whose child the engine lost."""
    deployment = prepare(parent(), tmp_path)

    class Breaks(MemoryStore):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if run != "r1" and events[0]["type"] != "run.started":
                raise OSError("no space is left")
            await super().append(run, events)

    async def main() -> None:
        bench = Bench(store=Breaks())
        run = await bench.start(deployment)
        with pytest.raises(EngineError, match="no space is left"):
            await within(bench.executor.outcome(run))

    asyncio.run(main())


@pytest.mark.parametrize("ended", [True, False])
def test_a_child_is_taken_up_after_a_restart(tmp_path: Path, *, ended: bool) -> None:
    """C-APPLY-8 for a child run, also one that ended when nobody told its parent."""
    deployment = prepare(parent(), tmp_path)

    async def main() -> None:
        store, before = Journal(), Works(weighed if ended else forever)
        first = Bench(store=store, executors=[before])
        run = await first.start(deployment)
        if ended:
            await first.final(run)
        else:
            await until(lambda: bool(before.requests))
        await first.executor.close()
        left = MemoryStore()
        for name in ("r1", "r1~1"):
            events = store.grown(name)
            if name == "r1":
                events = events[: types(events).index("subprocess.started") + 1]
            await left.append(name, events)

        after = Works(weighed)
        second = Bench(store=left, executors=[after])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"
        assert len(after.requests) == (0 if ended else 1)
        assert len(of(await second.history("r1~1"), "run.started")) == 1

    asyncio.run(main())


# --- An agent or a process in the place of a skill -----------------------------------------------


def tool(steps: JsonObject) -> JsonObject:
    """Return the process ``inner``, with the description that a tool must have."""
    found = process(steps, name="inner")
    metadata = found["metadata"]
    assert isinstance(metadata, dict)
    metadata["description"] = "Weighs a vial."
    return found


def test_a_tool_may_be_an_agent_or_a_process(tmp_path: Path) -> None:
    """Each call is a run of its own, with the same identifier for the same call."""
    package = agent_package(skills=["inner", "adviser"])
    inner: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    adviser = agent_package().manifests[0]
    metadata = adviser["metadata"]
    assert isinstance(metadata, dict)
    package.manifests[4:6] = [
        tool(inner),
        {**adviser, "metadata": {**metadata, "name": "adviser"}},
        code_skill("weigh"),
    ]
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        vial: JsonObject = {"vial": "V-1"}
        models = Answers([asks(("inner", vial), ("adviser", vial)), "advice", "fine"])
        results = [RecordedSkillResult(skill="weigh", output="12 g")]
        store = Journal()
        bench = Bench(models=models, executors=[ScriptedSkills(results)], store=store)
        assert (await bench.final(await bench.start(deployment)))["output"] == "fine"
        assert [r.output for _, r in models.requests[-1].turns[0].calls] == ["12 g", "advice"]
        assert [request.caller for request in models.requests] == ["judge", "adviser", "judge"]
        nested = sorted({name for name, _ in store.appended} - {"r1"})
        assert len(nested) == 2
        assert all(name.startswith("call-") for name in nested)
        for name in nested:
            assert types(await bench.history(name))[-1] == "run.completed"

    asyncio.run(main())


def test_the_failure_and_the_cancellation_of_a_nested_run(tmp_path: Path) -> None:
    """The caller of a nested run gets its typed failure, and takes it along when it is given up."""
    package = agent_package(skills=["inner"])
    inner: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    package.manifests[4] = tool(inner)
    package.manifests.append(code_skill("weigh"))
    deployment = prepare(package, tmp_path)
    vial: JsonObject = {"vial": "V-1"}

    async def fails() -> None:
        error: JsonObject = {"type": "lab/broken", "message": "It broke.", "payload": 1}
        models = Answers([asks(("inner", vial)), "so be it"])
        skills = ScriptedSkills([RecordedSkillResult(skill="weigh", error=error)])
        bench = Bench(models=models, executors=[skills])
        await bench.final(await bench.start(deployment))
        ((_, result),) = models.requests[-1].turns[0].calls
        assert result.error == error

    async def is_given_up() -> None:
        works, models = Works(forever), Answers([asks(("inner", vial)), asks(("inner", vial)), ""])
        bench = Bench(models=models, executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        (nested,) = run.started
        await bench.executor.cancel(run, None, None)
        assert (await bench.final(run))["type"] == "run.cancelled"
        assert (await bench.final(nested))["type"] == "run.cancelled"

        run = await bench.start(deployment, run="r2")
        await until(lambda: len(works.requests) > 1)
        await bench.executor.cancel(run.started[0], None, None)
        await bench.final(run)
        ((_, result),) = models.requests[-1].turns[0].calls
        assert result.error == {
            "type": "cancelled",
            "message": "The run of 'inner' was cancelled.",
        }

    asyncio.run(fails())
    asyncio.run(is_given_up())


@pytest.mark.parametrize("cut", ["absent", "running", "complete"])
def test_a_detached_child_is_not_lost_with_the_end_of_its_parent(cut: str, tmp_path: Path) -> None:
    """C-APPLY-4 and C-APPLY-9: the engine stopped when the parent had ended."""
    deployment = prepare(parent(mode="detached"), tmp_path)

    async def main() -> None:
        before = Journal()
        first = Bench(store=before, executors=[Works(weighed)])
        await first.final(await first.start(deployment))
        await first.final(first.executor.run("r1~1"))
        await first.executor.close()
        left, child = MemoryStore(), before.grown("r1~1")
        await left.append("r1", before.grown("r1"))
        kept = {"absent": 0, "running": types(child).index("step.started"), "complete": len(child)}
        await left.append("r1~1", child[: kept[cut]])

        works = Works(weighed)
        second = Bench(store=left, executors=[works])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "left"
        await quiet()
        assert (await second.final(second.executor.run("r1~1")))["output"] == "weigh 1"
        assert len(works.requests) == (0 if cut == "complete" else 1)
        history = await second.history("r1~1")
        assert len(of(history, "run.started")) == 1
        assert history[0]["input"] == {"vial": "V-1"}

    asyncio.run(main())


def test_a_child_is_still_cancelled_when_its_parent_has_ended(tmp_path: Path) -> None:
    """C-APPLY-11: the engine stopped after the end of the parent and before it asked the child."""
    deployment = prepare(parent(), tmp_path)

    async def main() -> None:
        before, works = Journal(), Works(forever)
        first = Bench(store=before, executors=[works])
        run = await first.start(deployment)
        await until(lambda: bool(works.requests))
        await first.executor.cancel(run, None, None)
        assert (await first.final(run))["type"] == "run.cancelled"
        await first.executor.close()
        left, child = MemoryStore(), before.grown("r1~1")
        await left.append("r1", before.grown("r1"))
        await left.append("r1~1", child[: types(child).index("run.cancel-requested")])
        second = Bench(store=left, executors=[Works(forever)])
        await second.executor.resume(deployment, "r1")
        await quiet()
        assert (await second.final(second.executor.run("r1~1")))["type"] == "run.cancelled"

    asyncio.run(main())


def test_a_run_has_ended_when_its_detached_child_is_there(tmp_path: Path) -> None:
    """Whoever is told of the end finds the child, and no input of it is reduced before."""
    package = parent(mode="detached")
    capture: JsonObject = {"payloadCapture": {"inputs": "none", "outputs": "none"}}
    package.manifests.append(manifest("Environment", "bench", capture, None))
    deployment = prepare(package, tmp_path)
    go = asyncio.Event()

    class Slow(Journal):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if run != "r1":
                await go.wait()
            await super().append(run, events)

    async def main() -> None:
        store = Slow()
        bench = Bench(store=store, executors=[Works(weighed)])
        run = await bench.start(deployment)
        await until(lambda: "run.completed" in types(store.grown("r1")))
        await quiet()
        assert not run.done.is_set()
        assert store.reduced == []
        go.set()
        assert (await bench.final(run))["output"] == "left"
        assert types(await store.read("r1~1"))[0] == "run.started"
        await bench.final(bench.executor.run("r1~1"))
        assert sorted(store.reduced) == ["r1", "r1~1"]

    asyncio.run(main())


def test_closing_the_engine_leaves_a_child_that_is_not_there_for_the_next(tmp_path: Path) -> None:
    """The parent is not reduced: its child still needs the input that is in it."""
    package = parent(mode="detached")
    capture: JsonObject = {"payloadCapture": {"inputs": "none", "outputs": "none"}}
    package.manifests.append(manifest("Environment", "bench", capture, None))
    deployment = prepare(package, tmp_path)

    class Stuck(Journal):
        stuck = True

        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if run != "r1" and self.stuck:
                await asyncio.Event().wait()
            await super().append(run, events)

    async def main() -> None:
        store = Stuck()
        first = Bench(store=store, executors=[Works(weighed)])
        run = await first.start(deployment)
        await until(lambda: "run.completed" in types(store.grown("r1")))
        await first.executor.close()
        assert run.done.is_set()
        assert store.reduced == []
        store.stuck = False
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        await until(lambda: sorted(store.reduced) == ["r1", "r1~1"])
        # Taken up once more, with nothing left to do and no input left to start a child with.
        third = Bench(store=store)
        await third.executor.resume(deployment, "r1")
        await quiet()
        assert len(of(await third.history("r1~1"), "run.started")) == 1

    asyncio.run(main())


def test_a_child_is_not_started_with_an_input_that_was_reduced(tmp_path: Path) -> None:
    """Whoever reduced the history of its parent, its input is not there any more."""
    package = parent(mode="detached")
    capture: JsonObject = {"payloadCapture": {"inputs": "none"}}
    package.manifests.append(manifest("Environment", "bench", capture, None))
    deployment = prepare(package, tmp_path)

    class Full(Journal):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if run != "r1":
                raise OSError("no space is left")
            await super().append(run, events)

    async def main() -> None:
        before = Full()
        first = Bench(store=before)
        await first.final(await first.start(deployment))
        await first.executor.close()
        left = MemoryStore()
        capture = Capture(inputs="none")
        await left.append("r1", [reduce(each, capture) for each in await before.read("r1")])
        second = Bench(store=left, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        await quiet()
        assert await left.read("r1~1") == ()

    asyncio.run(main())
