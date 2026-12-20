"""What becomes of runs when the engine stops at any moment, or when its store fails."""

import asyncio
from collections.abc import Callable, Coroutine, Sequence
from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Protocol

import pytest
from tests.unit.runtime.bench import (
    Bench,
    Journal,
    Package,
    call,
    code_skill,
    done,
    manifest,
    of,
    prepare,
    process,
    quiet,
    types,
    until,
    within,
)
from tests.unit.runtime.test_agents import Answers, agent_package
from tests.unit.runtime.test_called import CHILDREN, NESTED, calling, nesting, reducing
from tests.unit.runtime.test_child_runs import parent
from tests.unit.runtime.test_executor import Works, forever, weighed
from tests.unit.runtime.test_redaction import secretive

from processgrid.adapters.memory import MemorySecrets, MemoryStore
from processgrid.core._json import JsonObject, JsonValue
from processgrid.ports import SkillRequest
from processgrid.runtime.executor import EngineError, Run

ENDS = ("run.completed", "run.failed", "run.cancelled")


def runs(kind: str, name: str, **members: JsonValue) -> JsonObject:
    """Return a step that runs the process ``name``: as a child run, or called as a skill."""
    if kind == "call":
        return call(name, **members)
    step: JsonObject = {"kind": "subprocess", "uses": f"{name}@^1", "with": "${ input }"}
    return {**step, "next": "done", **members}


# --- A stop after every change of the store ------------------------------------------------------


@dataclass
class Moment:
    """What the store held after one change."""

    histories: dict[str, list[JsonObject]]
    results: dict[str, JsonObject]


class Recorder(MemoryStore):
    """A store that remembers what it held after each change."""

    def __init__(self, moment: Moment | None = None) -> None:
        super().__init__()
        self.moments: list[Moment] = []
        self.now = moment or Moment({}, {})
        self._histories = self.now.histories
        self._results = self.now.results

    async def append(self, run: str, events: Sequence[JsonObject]) -> None:
        await asyncio.sleep(0)
        await super().append(run, events)
        await self._remember()

    async def reduce(
        self, run: str, events: Sequence[JsonObject], result: JsonObject | None = None
    ) -> None:
        await asyncio.sleep(0)
        await super().reduce(run, events, result)
        await self._remember()

    async def forget(self, run: str) -> None:
        await asyncio.sleep(0)
        await super().forget(run)
        await self._remember()

    async def _remember(self) -> None:
        self.moments.append(deepcopy(self.now))
        await asyncio.sleep(0)


def two_levels(first: str, second: str) -> Package:
    """Return a process that runs ``inner``, which runs ``far``, which calls a skill."""
    return Package(
        [
            code_skill("weigh"),
            process({"one": runs(first, "inner"), "done": done("one")}),
            process({"two": runs(second, "far"), "done": done("two")}, name="inner"),
            process({"weigh": call("weigh"), "done": done("weigh")}, name="far"),
        ]
    )


def through_a_skill(**members: JsonValue) -> Package:
    """Return a process that calls a skill of steps, one of which calls the process ``inner``."""
    both = code_skill("both")
    assert isinstance(both["spec"], dict)
    both["spec"]["implementation"] = {
        "kind": "composite",
        "steps": [{"id": "one", "uses": "inner@^1", "with": "${ input }"}],
        "result": "${ steps.one.output }",
    }
    return Package(
        [
            code_skill("weigh"),
            both,
            process({"work": call("both", **members), "done": done("work")}),
            process({"weigh": call("weigh"), "done": done("weigh")}, name="inner"),
        ]
    )


async def nothing(bench: Bench, run: Run) -> None:
    """Let the run go on by itself."""


async def time_out(bench: Bench, run: Run) -> None:
    await quiet()
    await bench.advance(seconds=2)


async def cancel(bench: Bench, run: Run) -> None:
    await quiet()
    await bench.executor.cancel(run, None, None)


type Act = Callable[[Bench, Run], Coroutine[object, object, None]]


@pytest.mark.parametrize(
    ("package", "act"),
    [
        pytest.param(parent(), nothing, id="child"),
        pytest.param(nesting(), nothing, id="call"),
        pytest.param(parent(mode="detached"), nothing, id="detached"),
        pytest.param(two_levels("child", "child"), nothing, id="child-child"),
        pytest.param(two_levels("child", "call"), nothing, id="child-call"),
        pytest.param(two_levels("call", "child"), nothing, id="call-child"),
        pytest.param(two_levels("call", "call"), nothing, id="call-call"),
        pytest.param(through_a_skill(), nothing, id="skill-call"),
        pytest.param(through_a_skill(timeout="1s"), time_out, id="skill-call-timeout"),
        pytest.param(through_a_skill(), cancel, id="skill-call-cancel"),
        pytest.param(parent(timeout="1s"), time_out, id="child-timeout"),
        pytest.param(nesting(timeout="1s"), time_out, id="call-timeout"),
        pytest.param(parent(), cancel, id="child-cancel"),
        pytest.param(nesting(), cancel, id="call-cancel"),
    ],
)
def test_a_stop_at_any_moment_loses_nothing(package: Package, act: Act, tmp_path: Path) -> None:
    """Each run ends, was started once, is reduced, and keeps no result that nobody needs."""
    package = deepcopy(package)
    deployment = prepare(reducing(package), tmp_path)

    async def whole() -> tuple[JsonObject, list[Moment]]:
        store = Recorder()
        bench = Bench(store=store, executors=[Works(weighed if act is nothing else forever)])
        run = await bench.start(deployment)
        await act(bench, run)
        final = await bench.final(run)
        await quiet()
        await bench.executor.close()
        return final, store.moments

    async def goes_on(moment: Moment) -> tuple[JsonObject, Moment]:
        store = Recorder(moment)
        bench = Bench(store=store, executors=[Works(weighed)])
        await bench.executor.resume(deployment, "r1")
        for _ in range(3):
            await bench.advance(hours=2)
        final = await bench.final(bench.executor.run("r1"))
        await bench.executor.close()
        return final, store.now

    final, moments = asyncio.run(whole())
    assert len(moments) > 5
    in_full = 0
    for moment in moments:
        before = [types(history)[-1] for history in moment.histories.values()]
        found, after = asyncio.run(goes_on(deepcopy(moment)))
        if act is nothing:
            assert found["type"] == final["type"], before
            # One that had ended and was reduced before the stop is read as it was kept.
            if "redacted" not in found:
                assert found["output"] == final["output"], before
                in_full += 1
        for history in after.histories.values():
            assert types(history).count("run.started") == 1, before
            assert types(history)[-1] in ENDS, before
            assert all("redacted" in each for each in of(history, "run.started")), before
        assert after.results == {}, before
    assert in_full > 3 or act is not nothing


# --- Runs below a run that has ended -------------------------------------------------------------


def with_far(kind: str, *, waits: bool) -> Package:
    """Return a process that runs ``inner``, which leaves the detached run ``far`` behind."""
    steps: JsonObject = {
        "one": {**runs(kind, "inner"), "next": "rest" if waits else "done"},
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
        "done": done("one"),
    }
    if not waits:
        del steps["rest"]
    left: JsonObject = {"kind": "end", "output": "left"}
    inner: JsonObject = {"go": runs("child", "far", mode="detached"), "done": left}
    return Package(
        [
            code_skill("weigh"),
            process(steps),
            process(inner, name="inner"),
            process({"weigh": call("weigh"), "done": done("weigh")}, name="far"),
        ]
    )


@pytest.mark.parametrize("waits", [True, False], ids=["waits", "ended"])
@pytest.mark.parametrize("kind", ["child", "call"])
def test_a_run_that_an_ended_one_left_behind_goes_on(
    kind: str, tmp_path: Path, *, waits: bool
) -> None:
    """C-APPLY-8 for a detached run two levels down, whatever its starter was started as."""
    deployment = prepare(with_far(kind, waits=waits), tmp_path)

    async def main() -> None:
        store, works = MemoryStore(), Works(forever)
        first = Bench(store=store, executors=[works])
        run = await first.start(deployment)
        await until(lambda: bool(works.requests))
        await quiet()
        assert run.done.is_set() is not waits
        far = next(each.id for each in run.tree if not each.started)
        await first.executor.close()
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        await quiet()
        assert (await second.final(second.executor.run(far)))["output"] == "weigh 1"

    asyncio.run(main())


def test_an_ended_child_is_not_done_before_its_own_child_is_there(tmp_path: Path) -> None:
    """Two stops in a row, each before the detached run is created: its input is still there."""
    deployment = prepare(reducing(with_far("child", waits=True)), tmp_path)

    class Stuck(Journal):
        stuck = True

        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if run == "r1~1~1" and self.stuck:
                await asyncio.Event().wait()
            await super().append(run, events)

    async def main() -> None:
        store = Stuck()
        first = Bench(store=store)
        await first.start(deployment)
        await until(lambda: "run.completed" in types(store.grown("r1~1")))
        await first.executor.close()
        second = Bench(store=store)
        await second.executor.resume(deployment, "r1")
        await quiet()
        assert store.reduced == []
        assert "subprocess.completed" not in types(store.grown("r1"))
        await second.executor.close()
        store.stuck = False
        third = Bench(store=store, executors=[Works(weighed)])
        await third.executor.resume(deployment, "r1")
        await third.advance(hours=2)
        assert (await third.final(third.executor.run("r1")))["output"] == "left"
        await third.final(third.executor.run("r1~1~1"))

    asyncio.run(main())


def test_the_run_of_a_called_agent_is_found_again_when_its_caller_has_ended(tmp_path: Path) -> None:
    """Its process is made anew, also from a history whose input was reduced."""
    deployment = prepare(reducing_agent(), tmp_path)

    async def main() -> None:
        before = Journal()
        first = Bench(store=before, models=Answers(["fine"]))
        await first.final(await first.start(deployment))
        await first.executor.close()
        left = Journal()
        for name in ("r1", NESTED):
            await left.append(name, before.grown(name))
        second = Bench(store=left)
        await second.executor.resume(deployment, "r1")
        await until(lambda: sorted(left.reduced) == sorted(["r1", NESTED]))
        third = Bench(store=left)
        await third.executor.resume(deployment, "r1")
        await quiet()
        assert third.executor.run(NESTED).done.is_set()

    asyncio.run(main())


def reducing_agent() -> Package:
    """Return a package whose process calls an agent as a skill, and keeps no payload."""
    package = calling()
    # They are shared with other tests.
    package.manifests = deepcopy(package.manifests)
    for each in package.manifests:
        if each["kind"] == "Environment":
            assert isinstance(each["spec"], dict)
            each["spec"]["payloadCapture"] = {"inputs": "none", "outputs": "none"}
    return package


class Builds(Protocol):
    """Makes a package whose step has further members."""

    def __call__(self, **members: JsonValue) -> Package: ...


def test_a_run_has_not_ended_before_what_it_left_is_taken_up(tmp_path: Path) -> None:
    """Also when it is cancelled while the engine still reads the runs that it started."""
    deployment = prepare(with_far("child", waits=True), tmp_path)

    class Gated(Journal):
        go: asyncio.Event | None = None

        async def read(self, run: str) -> tuple[JsonObject, ...]:
            if self.go is not None and run == "r1~1":
                await self.go.wait()
            return await super().read(run)

    async def main() -> None:
        store = Gated()
        first = Bench(store=store, executors=[Works(forever)])
        await first.start(deployment)
        await until(lambda: "timer.started" in types(store.grown("r1")))
        await quiet()
        await first.executor.close()
        store.go = asyncio.Event()
        second = Bench(store=store, executors=[Works(forever)])
        await second.executor.resume(deployment, "r1")
        run = second.executor.run("r1")
        await second.executor.cancel(run, None, None)
        await quiet()
        assert types(store.grown("r1"))[-1] == "run.cancelled"
        assert not run.done.is_set()
        store.go.set()
        await second.final(run)
        assert {each.id for each in run.tree} >= {"r1", "r1~1"}

    asyncio.run(main())


def test_a_called_run_may_be_taken_up_before_its_caller(tmp_path: Path) -> None:
    """The caller finds it, has its result, and then it is kept no longer."""
    steps: JsonObject = {
        "work": call("inner", "rest"),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
        "done": done("work"),
    }
    inner: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    package = Package([code_skill("weigh"), process(steps), process(inner, name="inner")])
    deployment = prepare(reducing(package), tmp_path)

    async def main() -> None:
        store = Fails("r1", "step.completed")
        first = Bench(store=store, executors=[Works(weighed)])
        with pytest.raises(EngineError, match="reset"):
            await first.final(await first.start(deployment))
        await first.executor.close()
        second = Bench(store=store, executors=[Works(forever)])
        for name in (NESTED, "r1"):
            await second.executor.resume(deployment, name)
            await quiet()
        run = second.executor.run("r1")
        assert types(store.grown("r1"))[-1] == "timer.started"
        assert [each.id for each in run.tree] == ["r1", NESTED]
        assert store.results == set()
        await second.advance(hours=2)
        assert (await second.final(run))["output"] == "weigh 1"

    asyncio.run(main())


# --- A store that fails --------------------------------------------------------------------------


class Fails(Journal):
    """A store whose first append to ``run`` of an event of the type ``kind`` fails."""

    def __init__(self, run: str, kind: str) -> None:
        super().__init__()
        self.at: tuple[str, str] | None = (run, kind)

    async def append(self, run: str, events: Sequence[JsonObject]) -> None:
        if (run, events[0]["type"]) == self.at:
            self.at = None
            raise OSError("reset")
        await super().append(run, events)


@CHILDREN
def test_a_result_that_could_not_be_recorded_is_still_there(
    package: Callable[[], Package], child: str, recorded: str, tmp_path: Path
) -> None:
    """The run stops; another engine delivers the result, once (``C-APPLY-10``)."""
    deployment = prepare(reducing(package()), tmp_path)

    async def main() -> None:
        store = Fails("r1", recorded)
        first = Bench(store=store, executors=[Works(weighed)])
        with pytest.raises(EngineError, match="reset"):
            await first.final(await first.start(deployment))
        await quiet()
        assert store.results == {child}
        await first.executor.close()
        second = Bench(store=store, executors=[Works(forever)])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"
        await until(lambda: store.results == set())
        results = [each for each in await store.read("r1") if each["type"] == recorded]
        assert len([each for each in results if "cause" not in each]) == 1

    asyncio.run(main())


@CHILDREN
def test_a_run_whose_child_cannot_go_on_stops_and_is_taken_up(
    package: Callable[[], Package], child: str, recorded: str, tmp_path: Path
) -> None:
    """A failure of the store is none of the step, which a retry or a handler would hide."""
    del recorded
    deployment = prepare(reducing(package()), tmp_path)

    async def main() -> None:
        store = Fails(child, "step.completed")
        first = Bench(store=store, executors=[Works(weighed)])
        with pytest.raises(EngineError, match="reset"):
            await first.final(await first.start(deployment))
        await first.executor.close()
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"
        assert types(await store.read(child))[-1] == "run.completed"

    asyncio.run(main())


def test_a_run_that_ended_has_ended_whatever_becomes_of_its_child(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """The child that could not be asked is cancelled when the run is taken up again."""
    deployment = prepare(parent(), tmp_path)

    async def main() -> None:
        store, works = Fails("r1~1", "run.cancel-requested"), Works(forever)
        first = Bench(store=store, executors=[works])
        run = await first.start(deployment)
        await until(lambda: bool(works.requests))
        assert await first.executor.cancel(run, None, None)
        assert (await first.final(run))["type"] == "run.cancelled"
        assert "something is left undone for r1: OSError" in caplog.text
        await first.executor.close()
        second = Bench(store=store, executors=[Works(forever)])
        await second.executor.resume(deployment, "r1")
        await quiet()
        assert (await second.final(second.executor.run("r1~1")))["type"] == "run.cancelled"

    asyncio.run(main())


def test_a_timer_that_cannot_be_cancelled_keeps_no_run_from_its_end(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    steps: JsonObject = {"weigh": call("weigh", timeout="1h"), "done": done("weigh")}
    deployment = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path)

    async def main() -> None:
        bench = Bench(executors=[Works(forever)])
        run = await bench.start(deployment)
        await quiet()

        async def broken(run: str, timer: str) -> None:
            raise OSError(f"{run} {timer}")

        monkeypatch.setattr(bench.executor, "_timers", _Timers(bench, broken))
        assert await bench.executor.cancel(run, None, None)
        assert (await bench.final(run))["type"] == "run.cancelled"
        assert "timer.cancelled is not done for r1: OSError" in caplog.text
        monkeypatch.undo()

    asyncio.run(main())


class _Timers:
    """The timers of ``bench`` with another ``cancel``."""

    def __init__(
        self, bench: Bench, cancel: Callable[[str, str], Coroutine[object, object, None]]
    ) -> None:
        self.now = bench.clock.now
        self.cancel = cancel


def test_a_reduction_that_was_done_and_reported_as_failed_is_not_done_twice(tmp_path: Path) -> None:
    """E-RED-3: the digest is that of the value, and never that of the ``null`` in its place."""
    deployment = prepare(reducing(parent()), tmp_path)

    class Unsure(Journal):
        failed = False

        async def reduce(
            self, run: str, events: Sequence[JsonObject], result: JsonObject | None = None
        ) -> None:
            await super().reduce(run, events, result)
            if run == "r1~1" and not self.failed:
                self.failed = True
                raise OSError("reset")

    async def main() -> None:
        store = Unsure()
        bench = Bench(store=store, executors=[Works(weighed)])
        await bench.final(await bench.start(deployment))
        await quiet()
        assert store.reduced.count("r1~1") == 2
        redacted = [(await store.read(name))[0]["redacted"] for name in ("r1", "r1~1")]
        assert redacted[0] == redacted[1]
        assert store.results == set()

    asyncio.run(main())


@pytest.mark.parametrize("act", [time_out, cancel], ids=["timeout", "cancel"])
@CHILDREN
def test_a_result_is_not_kept_when_it_was_given_up_during_the_reduction(
    package: Builds, child: str, recorded: str, act: Act, tmp_path: Path
) -> None:
    del recorded
    deployment = prepare(reducing(package(timeout="1s")), tmp_path)

    class Slow(Journal):
        def __init__(self) -> None:
            super().__init__()
            self.begun, self.go = asyncio.Event(), asyncio.Event()

        async def reduce(
            self, run: str, events: Sequence[JsonObject], result: JsonObject | None = None
        ) -> None:
            if run == child:
                self.begun.set()
                await self.go.wait()
            await super().reduce(run, events, result)

    async def main() -> None:
        store = Slow()
        bench = Bench(store=store, executors=[Works(weighed)])
        run = await bench.start(deployment)
        await within(store.begun.wait())
        await act(bench, run)
        store.go.set()
        assert (await bench.final(run))["type"] in ("run.failed", "run.cancelled")
        await quiet()
        assert sorted(store.reduced) == sorted(["r1", child])
        assert store.results == set()

    asyncio.run(main())


def test_the_input_of_a_detached_run_is_kept_until_it_is_created(tmp_path: Path) -> None:
    """The run has ended, and is reduced when another engine has created what it started."""
    deployment = prepare(reducing(parent(mode="detached")), tmp_path)

    async def main() -> None:
        store = Fails("r1~1", "run.started")
        first = Bench(store=store, executors=[Works(weighed)])
        final = await first.final(await first.start(deployment))
        assert final["type"] == "run.completed"
        await first.executor.close()
        assert store.reduced == []
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        await until(lambda: sorted(store.reduced) == ["r1", "r1~1"])
        assert (await second.final(second.executor.run("r1~1")))["output"] == "weigh 1"

    asyncio.run(main())


def test_a_run_goes_on_when_one_it_called_cannot_be_read(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """What it called has ended and is of no use to it; the next engine tries again."""
    steps: JsonObject = {
        "work": call("inner", "rest"),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
        "done": done("work"),
    }
    inner: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    package = Package([code_skill("weigh"), process(steps), process(inner, name="inner")])
    deployment = prepare(package, tmp_path)

    class Unread(Journal):
        async def read(self, run: str) -> tuple[JsonObject, ...]:
            if run != "r1" and not self.readable:
                raise OSError("reset")
            return await super().read(run)

        readable = True

    async def main() -> None:
        store = Unread()
        first = Bench(store=store, executors=[Works(weighed)])
        await first.start(deployment)
        await until(lambda: "timer.started" in types(store.grown("r1")))
        await first.executor.close()
        store.readable = False
        second = Bench(store=store)
        await second.executor.resume(deployment, "r1")
        await quiet()
        assert f"the run {NESTED} cannot be read: OSError" in caplog.text
        await second.advance(hours=2)
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"

    asyncio.run(main())


class Unread(Journal):
    """A store that cannot read ``lost``, once, as soon as that is set."""

    lost: str | None = None

    async def read(self, run: str) -> tuple[JsonObject, ...]:
        if run == self.lost:
            self.lost = None
            raise OSError("reset")
        return await super().read(run)


@pytest.mark.parametrize("ended", [True, False], ids=["ended", "executes"])
@CHILDREN
def test_a_child_that_cannot_be_read_is_no_failure_of_the_step(
    package: Callable[[], Package], child: str, recorded: str, tmp_path: Path, *, ended: bool
) -> None:
    """The run stops where it is; the next engine reads the child and has its result."""
    deployment = prepare(reducing(package()), tmp_path)

    class Stuck(Unread):
        stuck = True

        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if run == "r1" and events[0]["type"] == recorded and self.stuck:
                await asyncio.Event().wait()
            await super().append(run, events)

    async def main() -> None:
        store = Stuck()
        first = Bench(store=store, executors=[Works(weighed if ended else forever)])
        await first.start(deployment)
        await quiet()
        assert (types(await store.read(child))[-1] == "run.completed") is ended
        await first.executor.close()
        store.stuck, store.lost = False, child
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        with pytest.raises(EngineError, match=f"the run {child} cannot be read"):
            await second.final(second.executor.run("r1"))
        await second.executor.close()
        third = Bench(store=store, executors=[Works(weighed)])
        await third.executor.resume(deployment, "r1")
        assert (await third.final(third.executor.run("r1")))["output"] == "weigh 1"
        await quiet()
        assert store.results == set()

    asyncio.run(main())


def test_a_detached_run_that_cannot_be_read_stops_nothing(tmp_path: Path) -> None:
    """Its input stays where it is until an engine knows that it was created."""
    deployment = prepare(reducing(parent(mode="detached")), tmp_path)

    async def main() -> None:
        store = Unread()
        store.lost = "r1~1"
        first = Bench(store=store, executors=[Works(weighed)])
        assert (await first.final(await first.start(deployment)))["type"] == "run.completed"
        await first.executor.close()
        assert store.reduced == []
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        await until(lambda: sorted(store.reduced) == ["r1", "r1~1"])

    asyncio.run(main())


@pytest.mark.parametrize("written", [False, True], ids=["refused", "unsure"])
def test_an_attempt_whose_run_was_not_created_is_over(tmp_path: Path, *, written: bool) -> None:
    """C-APPLY-8: it is given up, so no later engine creates its run, or lets that go on."""
    deployment = prepare(parent(retry={"maxAttempts": 2}), tmp_path)

    class Refuses(Journal):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            refused = run == "r1~1" and events[0]["type"] == "run.started"
            if not refused or written:
                await super().append(run, events)
            if refused:
                raise OSError("reset")

    async def main() -> None:
        store, works = Refuses(), Works(forever)
        first = Bench(store=store, executors=[works])
        await first.start(deployment)
        await first.advance(seconds=5)
        assert [each.call.key for each in works.requests] == ["r1~2/weigh#1"]
        await first.executor.close()
        again = Works(weighed)
        second = Bench(store=store, executors=[again])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"
        await quiet()
        assert "r1~2/weigh#1" in [each.call.key for each in again.requests]
        left = types(await store.read("r1~1"))
        assert left[-1:] == (["run.cancelled"] if written else [])

    asyncio.run(main())


def test_a_call_that_was_given_up_is_cancelled_by_the_next_engine(tmp_path: Path) -> None:
    """The first one stopped before it could ask for that; its skill would never answer."""
    deployment = prepare(nesting(timeout="1s"), tmp_path)

    class Stuck(Journal):
        stuck = True

        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if events[0]["type"] == "run.cancel-requested" and self.stuck:
                await asyncio.Event().wait()
            await super().append(run, events)

    async def main() -> None:
        store = Stuck()
        first = Bench(store=store, executors=[Works(forever)])
        await first.start(deployment)
        await first.advance(seconds=2)
        await first.executor.close()
        store.stuck = False
        second = Bench(store=store, executors=[Works(forever)])
        await second.executor.resume(deployment, "r1")
        await quiet()
        assert types(await store.read(NESTED))[-1] == "run.cancelled"

    asyncio.run(main())


def test_a_run_that_is_about_to_end_has_no_open_tasks(tmp_path: Path) -> None:
    """Its end is recorded, and only its child is still to be asked to end."""
    human: JsonObject = {
        "kind": "human",
        "title": "Approve",
        "form": {"type": "object", "properties": {}, "additionalProperties": False},
        "assignees": ["user:cleo"],
        "next": "askEnd",
    }
    ended: JsonObject = {"kind": "end", "output": "asked"}
    ask: JsonObject = {"start": "ask", "steps": {"ask": human, "askEnd": ended}}
    steps: JsonObject = {
        "both": {
            "kind": "parallel",
            "branches": {"one": _branch("one"), "two": ask},
            "next": "done",
        },
        "done": {"kind": "end", "output": "ok"},
    }
    inner: JsonObject = {"x": call("weigh"), "done": done("x")}
    package = Package([code_skill("weigh"), process(steps), process(inner, name="one")])
    deployment = prepare(package, tmp_path)

    class Slow(Journal):
        go = asyncio.Event()

        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if events[0]["type"] == "run.cancel-requested" and run != "r1":
                await self.go.wait()
            await super().append(run, events)

    async def main() -> None:
        store = Slow()
        bench = Bench(store=store, executors=[Works(forever)])
        run = await bench.start(deployment)
        await quiet()
        assert [each.step for each in bench.executor.tasks(run)] == ["ask"]
        await bench.executor.cancel(run, None, None)
        assert not run.done.is_set()
        assert bench.executor.tasks(run) == []
        store.go.set()
        await bench.final(run)

    asyncio.run(main())


# --- Closing -------------------------------------------------------------------------------------


def test_nothing_is_recorded_or_begun_once_the_engine_closes(tmp_path: Path) -> None:
    """Also while it waits for code that does not heed its cancellation."""
    steps: JsonObject = {
        "both": {
            "kind": "parallel",
            "branches": {name: _branch(name) for name in ("one", "two")},
            "next": "done",
        },
        "done": {"kind": "end", "output": "ok"},
    }
    inner: JsonObject = {"x": call("weigh", "y"), "y": call("weigh"), "done": done("x")}
    package = Package(
        [
            code_skill("weigh"),
            code_skill("shake"),
            process(steps),
            process({"x": call("shake"), "done": done("x")}, name="one"),
            process(inner, name="two"),
        ]
    )
    deployment = prepare(reducing(package), tmp_path)

    async def main() -> None:
        closing = asyncio.Event()

        async def work(request: SkillRequest) -> JsonValue:
            if request.name == "weigh":
                await closing.wait()
                return "weighed"
            try:
                return await forever(request)
            except asyncio.CancelledError:
                closing.set()
                await asyncio.sleep(0.1)
                return "late"

        store, works = Journal(), Works(work)
        first = Bench(store=store, executors=[works])
        run = await first.start(deployment)
        await until(lambda: len(works.requests) > 1)
        written = len(store.appended)
        await first.executor.close()
        await asyncio.sleep(0.2)
        assert len(store.appended) == written
        assert store.reduced == []
        assert len(works.requests) == 2
        with pytest.raises(EngineError, match="the engine was closed"):
            await first.executor.outcome(run)
        with pytest.raises(EngineError, match="the engine was closed"):
            await first.start(deployment, run="r2")
        second = Bench(store=store, executors=[Works(weighed)])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "ok"
        assert types(await store.read("r1"))[-1] == "run.completed"

    asyncio.run(main())


class Slow(Journal):
    """A store that takes a moment to add an event of the type ``slow`` to ``at``."""

    def __init__(self, slow: str, at: str = "r1") -> None:
        super().__init__()
        self.slow, self.at, self.begun = slow, at, asyncio.Event()

    async def append(self, run: str, events: Sequence[JsonObject]) -> None:
        if run == self.at and self.slow in types(events):
            self.begun.set()
            await asyncio.sleep(0.05)
        await super().append(run, events)


def slow_timers(bench: Bench) -> None:
    """Make cancelling a timer take longer than a change of the store."""

    async def cancel(run: str, timer: str) -> None:
        del run, timer
        await asyncio.sleep(0.15)

    bench.executor._timers = _Timers(bench, cancel)  # type: ignore[assignment]


@pytest.mark.parametrize("last", ["step.completed", "step.scheduled"])
@pytest.mark.parametrize("fails", [False, True], ids=["slow", "fails"])
def test_a_change_that_was_under_way_is_the_last_one(
    last: str, tmp_path: Path, caplog: pytest.LogCaptureFixture, *, fails: bool
) -> None:
    """Nothing follows it, however long the timers take, or if they fail."""
    steps: JsonObject = {
        "one": call("weigh", "two", timeout="1h"),
        "two": call("weigh"),
        "done": done("two"),
    }
    deployment = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path)

    async def main() -> None:
        answer = asyncio.Event()

        async def work(request: SkillRequest) -> JsonValue:
            await answer.wait()
            return "weighed"

        async def cancel(run: str, timer: str) -> None:
            raise OSError("reset")

        store, works = Slow("never"), Works(work)
        bench = Bench(store=store, executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        store.slow = last
        answer.set()
        await within(store.begun.wait())
        slow_timers(bench)
        if fails:
            bench.executor._timers.cancel = cancel  # type: ignore[method-assign]
        await within(bench.executor.close())
        await asyncio.sleep(0.2)
        seen = types(store.grown("r1"))
        assert seen.count("step.scheduled") == (2 if last == "step.scheduled" and not fails else 1)
        assert len(works.requests) == 1
        with pytest.raises(EngineError, match="the engine was closed"):
            await within(bench.executor.outcome(run))
        assert ("a timer of r1 is not cancelled: OSError" in caplog.text) is fails

    asyncio.run(main())


@pytest.mark.parametrize("timers", [False, True], ids=["quick", "slow"])
@pytest.mark.parametrize("what", ["start", "cancel"])
def test_a_caller_is_told_that_the_engine_was_closed(
    what: str, tmp_path: Path, *, timers: bool
) -> None:
    """It was not cancelled itself, and is not told so, whether its change was made or not."""
    deployment = prepare(parent(timeout="1h"), tmp_path)

    async def main() -> None:
        store = Slow("run.started" if what == "start" else "run.cancel-requested")
        bench = Bench(store=store, executors=[Works(forever)])
        await bench.start(deployment, run="r0")
        if what == "cancel":
            await bench.start(deployment)
        await quiet()

        async def act() -> None:
            if what == "start":
                await bench.start(deployment)
            else:
                await bench.executor.cancel(bench.executor.run("r1"), None, None)

        acting = asyncio.create_task(act())
        await within(store.begun.wait())
        if timers:
            slow_timers(bench)
        await within(bench.executor.close())
        with pytest.raises(EngineError, match="the engine was closed"):
            await within(acting)

    asyncio.run(main())


def test_no_history_is_reduced_once_the_engine_closes(tmp_path: Path) -> None:
    """The run had ended, and its child was about to be asked to end."""
    deployment = prepare(reducing(parent()), tmp_path)
    steps: JsonObject = {"weigh": call("weigh", timeout="1h"), "done": done("weigh")}
    other = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path / "other")

    async def main() -> None:
        store = Slow("run.cancel-requested", "r1~1")
        bench = Bench(store=store, executors=[Works(forever)])
        await bench.start(other, run="r0")
        run = await bench.start(deployment)
        await quiet()
        await bench.executor.cancel(run, None, None)
        await within(store.begun.wait())
        slow_timers(bench)
        await within(bench.executor.close())
        assert types(store.grown("r1"))[-1] == "run.cancelled"
        assert types(store.grown("r1~1"))[-1] == "run.cancel-requested"
        assert store.reduced == []

    asyncio.run(main())


def test_no_model_is_called_once_the_engine_closes(tmp_path: Path) -> None:
    """The request was being recorded; the next engine makes the call."""
    deployment = prepare(agent_package(), tmp_path)
    steps: JsonObject = {"weigh": call("weigh", timeout="1h"), "done": done("weigh")}
    other = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path / "other")

    async def main() -> None:
        store, models = Slow("agent.model-call-requested"), Answers(["fine"])
        bench = Bench(store=store, models=models, executors=[Works(forever)])
        await bench.start(other, run="r0")
        await quiet()
        starting = asyncio.create_task(bench.start(deployment))
        await within(store.begun.wait())
        slow_timers(bench)
        await within(bench.executor.close())
        with pytest.raises(EngineError, match="the engine was closed"):
            await within(starting)
        assert "agent.model-call-requested" in types(store.grown("r1"))
        assert models.requests == []

    asyncio.run(main())


def test_closing_does_not_wait_for_code_that_never_heeds_it(tmp_path: Path) -> None:
    steps: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    deployment = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path)

    async def main() -> None:
        release = asyncio.Event()

        async def work(request: SkillRequest) -> JsonValue:
            while not release.is_set():
                try:
                    await release.wait()
                except asyncio.CancelledError:
                    continue
            return "late"

        works = Works(work)
        bench = Bench(executors=[works])
        await bench.start(deployment)
        await until(lambda: bool(works.requests))
        closing = asyncio.create_task(bench.executor.close())
        done, _ = await asyncio.wait({closing}, timeout=4)
        release.set()
        assert done

    asyncio.run(main())


def _branch(name: str) -> JsonObject:
    ended: JsonObject = {"kind": "end", "output": f"${{ steps.{name}Run.output }}"}
    step = runs("child", name, next=f"{name}End")
    return {"start": f"{name}Run", "steps": {f"{name}Run": step, f"{name}End": ended}}


# --- What a run is taken up with -----------------------------------------------------------------


def test_a_run_is_not_taken_up_in_another_environment(tmp_path: Path) -> None:
    """Its connections, its secrets and what is kept of its payloads are those of its own."""
    package = Package(
        [code_skill("weigh"), process({"weigh": call("weigh"), "done": done("weigh")})]
    )
    for name in ("dev", "prod"):
        package.manifests.append(manifest("Environment", name, {}, None))
    of_name = {name: prepare(deepcopy(package), tmp_path / name, name) for name in ("dev", "prod")}

    async def main() -> None:
        store, works = MemoryStore(), Works(forever)
        first = Bench(store=store, executors=[works])
        await first.start(of_name["prod"])
        await first.executor.close()
        second = Bench(store=store, executors=[Works(weighed)])
        with pytest.raises(EngineError, match="its environment is 'prod' and not 'dev'"):
            await second.executor.resume(of_name["dev"], "r1")
        await second.executor.resume(of_name["prod"], "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 1"

    asyncio.run(main())


# --- Deliveries ----------------------------------------------------------------------------------


@pytest.mark.parametrize("code", [True, False], ids=["code", "executor"])
def test_a_store_of_secrets_that_fails_later_fails_no_delivery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, code: bool
) -> None:
    """C-APPLY-8: the first execution that reports counts, and not a mishap of the engine."""
    source = "import asyncio\n\n\nasync def weigh(sample, call):\n"
    source += "    call.connections['lims'].configuration['host'] += '!'\n"
    source += "    await asyncio.sleep(0.2)\n"
    source += "    return {'host': call.connections['lims'].configuration['host']}\n"
    deployment = prepare(secretive(source), tmp_path)

    async def main() -> None:
        async def work(request: SkillRequest) -> JsonValue:
            connection = request.call.connections["lims"]
            connection.configuration["host"] = f"{connection.configuration['host']}!"
            await asyncio.sleep(0.2)
            return {"host": connection.configuration["host"]}

        bench = Bench(
            executors=[] if code else [Works(work)],
            secrets={"lab/lims/password": "s3cret-value"},
            redeliver_after=timedelta(seconds=10),
        )
        run = await bench.start(deployment)
        await asyncio.sleep(0.05)
        monkeypatch.setattr(bench.skills, "_secrets", MemorySecrets({}))
        await bench.advance(seconds=11)
        assert (await bench.final(run))["output"] == {"host": "lims.example!"}

    asyncio.run(main())


def test_a_store_of_secrets_that_hangs_is_asked_again(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """By the next delivery of the call, which the executor never saw."""
    deployment = prepare(secretive("def weigh(*_): ..."), tmp_path)

    class Hangs(MemorySecrets):
        asked = 0

        async def get(self, name: str) -> str | None:
            self.asked += 1
            if self.asked == 1:
                await asyncio.Event().wait()
            return await super().get(name)

    async def main() -> None:
        async def work(request: SkillRequest) -> JsonValue:
            return {"with": ",".join(request.call.connections)}

        bench = Bench(executors=[Works(work)], redeliver_after=timedelta(seconds=10))
        store = Hangs({"lab/lims/password": "s3cret-value"})
        monkeypatch.setattr(bench.skills, "_secrets", store)
        run = await bench.start(deployment)
        await bench.advance(seconds=11)
        assert (await bench.final(run))["output"] == {"with": "lims"}
        assert store.asked == 2

    asyncio.run(main())


def test_a_delivery_that_lost_stops(tmp_path: Path) -> None:
    """Once there is an answer, nothing goes on working for the same call."""
    steps: JsonObject = {
        "weigh": call("weigh", "rest"),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "9h"}, "next": "done"},
        "done": done("weigh"),
    }
    deployment = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path)

    async def main() -> None:
        stopped: list[int] = []

        async def work(request: SkillRequest) -> JsonValue:
            number = len(works.requests)
            if number == 2:
                return "second"
            try:
                return await forever(request)
            except asyncio.CancelledError:
                stopped.append(number)
                raise

        works = Works(work)
        bench = Bench(executors=[works], redeliver_after=timedelta(minutes=1))
        run = await bench.start(deployment)
        await bench.advance(minutes=1)
        assert stopped == [1]
        assert not run.done.is_set()
        await bench.executor.close()

    asyncio.run(main())


def test_an_executor_that_says_it_replays_nothing_is_given_the_connections(tmp_path: Path) -> None:
    deployment = prepare(secretive("def weigh(*_): ..."), tmp_path)

    class Real(Works):
        replays = False

    async def main() -> None:
        async def work(request: SkillRequest) -> JsonValue:
            return {"with": ",".join(request.call.connections)}

        bench = Bench(executors=[Real(work)], secrets={"lab/lims/password": "s3cret-value"})
        assert (await bench.final(await bench.start(deployment)))["output"] == {"with": "lims"}

    asyncio.run(main())


def test_a_run_has_ended_when_its_child_was_asked_to_be_cancelled(tmp_path: Path) -> None:
    """Whoever is told of the end finds that in the history of the child."""
    deployment = prepare(parent(), tmp_path)

    class Slow(Journal):
        go = asyncio.Event()

        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if events[0]["type"] == "run.cancel-requested" and run != "r1":
                await self.go.wait()
            await super().append(run, events)

    async def main() -> None:
        store, works = Slow(), Works(forever)
        bench = Bench(store=store, executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        await bench.executor.cancel(run, None, None)
        await quiet()
        assert types(store.grown("r1"))[-1] == "run.cancelled"
        assert not run.done.is_set()
        store.go.set()
        await bench.final(run)
        assert "run.cancel-requested" in types(await store.read("r1~1"))

    asyncio.run(main())
