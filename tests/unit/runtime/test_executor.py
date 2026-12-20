"""How the executor applies commands and keeps a history (``C-APPLY``, ``E-HIST``)."""

import asyncio
import contextlib
from collections.abc import Awaitable, Callable, Sequence
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from tests.unit.runtime.bench import (
    TEXT,
    Bench,
    Journal,
    Package,
    call,
    code_skill,
    done,
    follows_the_interpreter,
    of,
    prepare,
    process,
    quiet,
    record,
    types,
    until,
    within,
)

from processgrid.adapters.memory import ManualClock, MemoryStore
from processgrid.core._json import JsonObject, JsonValue
from processgrid.ports import SkillRequest, TypedError
from processgrid.runtime.executor import EngineError, UnknownRunError
from processgrid.runtime.instants import read


class Works:
    """Executes every skill with one coroutine function, and keeps the requests."""

    def __init__(self, work: Callable[[SkillRequest], Awaitable[JsonValue]]) -> None:
        self._work = work
        self.requests: list[SkillRequest] = []

    def runs(self, package: str, name: str) -> bool:
        return bool(package and name)

    async def run(self, request: SkillRequest) -> JsonValue:
        self.requests.append(request)
        return await self._work(request)


async def weighed(request: SkillRequest) -> JsonValue:
    return f"{request.name} {request.call.attempt}"


def one_step(tmp_path: Path, code: str = "", **members: JsonValue) -> Package:
    del tmp_path
    steps: JsonObject = {"weigh": call("weigh", **members), "done": done("weigh")}
    return Package([code_skill("weigh"), process(steps)], code)


def test_commands_are_recorded_as_the_interpreter_gave_them(tmp_path: Path) -> None:
    """C-APPLY-1, C-APPLY-2, C-APPLY-3, E-HIST-5, E-HIST-6, E-ORD-1 and E-ORD-2.

    Several results arrive together, a step is retried and another is timed, so that commands of
    many kinds follow each other.
    """
    item: JsonObject = {"kind": "skill", "uses": "weigh@^1", "with": {"vial": "${ item }"}}
    body: JsonObject = {
        "start": "weigh",
        "steps": {
            "weigh": {
                **item,
                "next": "out",
                "timeout": "1h",
                "retry": {"maxAttempts": 2},
            },
            "out": {"kind": "end", "output": "${ steps.weigh.output }"},
        },
    }
    steps: JsonObject = {
        "all": {
            "kind": "map",
            "items": "${ input.vials }",
            "concurrency": 3,
            "body": body,
            "next": "done",
        },
        "done": done("all"),
    }
    vials: JsonObject = {"type": "array", "items": TEXT}
    package = Package(
        [
            code_skill("weigh"),
            process(steps, input_type=record(vials=vials), output_type=vials),
        ]
    )
    deployment = prepare(package, tmp_path)

    async def sometimes(request: SkillRequest) -> JsonValue:
        if request.call.attempt == 1 and request.input == {"vial": "b"}:
            raise TypedError("unavailable")
        return await weighed(request)

    async def main() -> None:
        store = Journal()
        bench = Bench(store=store, executors=[Works(sometimes)])
        run = await bench.start(deployment, {"vials": ["a", "b", "c", "d"]})
        final = await bench.final(run)
        assert final["output"] == ["weigh 1", "weigh 2", "weigh 1", "weigh 1"]
        history = await bench.history()
        assert len(of(history, "step.retry-scheduled")) == 1
        assert len(of(history, "timer.cancelled")) == 4
        follows_the_interpreter(deployment.manifests, history)
        # One change of the history for an event from outside, one for all that follows it.
        for _, events in store.appended:
            causes = {"cause" in event for event in events}
            assert len(causes) == 1
            assert causes == {True} or len(events) == 1

    asyncio.run(main())


def test_the_world_is_acted_on_only_after_the_event_is_stored(tmp_path: Path) -> None:
    """C-APPLY-4: when a skill runs, the history that the store has asks for it."""
    deployment = prepare(one_step(tmp_path), tmp_path)
    seen: list[list[str]] = []

    class Slow(Journal):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            await quiet()
            await super().append(run, events)

    store = Slow()

    async def look(request: SkillRequest) -> JsonValue:
        seen.append(types(await store.read("r1")))
        return await weighed(request)

    async def main() -> None:
        bench = Bench(store=store, executors=[Works(look)])
        await bench.final(await bench.start(deployment))

    asyncio.run(main())
    assert seen == [["run.started", "step.scheduled", "step.started"]]


def test_nothing_is_done_when_the_events_cannot_be_stored(tmp_path: Path) -> None:
    """C-APPLY-4: an invocation whose event was not recorded is never delivered."""
    deployment = prepare(one_step(tmp_path), tmp_path)

    class Full(MemoryStore):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            if events[0]["type"] != "run.started":
                raise OSError("no space is left")
            await super().append(run, events)

    async def main() -> None:
        works = Works(weighed)
        bench = Bench(store=Full(), executors=[works])
        run = await bench.start(deployment)
        with pytest.raises(EngineError, match="no space is left"):
            await within(bench.executor.outcome(run))
        await quiet()
        assert works.requests == []

    asyncio.run(main())


def test_a_run_that_cannot_be_stored_is_not_created(tmp_path: Path) -> None:
    deployment = prepare(one_step(tmp_path), tmp_path)

    class Broken(MemoryStore):
        async def append(self, run: str, events: Sequence[JsonObject]) -> None:
            raise OSError("gone")

    async def main() -> None:
        bench = Bench(store=Broken())
        with pytest.raises(OSError, match="gone"):
            await bench.start(deployment)
        with pytest.raises(UnknownRunError):
            bench.executor.run("r1")

    asyncio.run(main())


def test_a_history_does_not_change_with_the_values_that_were_given_out(tmp_path: Path) -> None:
    """E-HIST-3: code that changes its input, or its output later, changes no history."""
    code = """
KEPT = []

def weigh(sample, call):
    found, sample["vial"] = sample["vial"], "changed"
    sample["more"] = [1]
    KEPT.append(sample)
    if call.attempt == 1:
        raise ValueError("once more")
    return found
"""
    package = one_step(tmp_path, code)
    steps: JsonObject = {
        "weigh": call("weigh", retry={"maxAttempts": 2}),
        "done": {"kind": "end", "output": "${ input.vial + ' ' + steps.weigh.output }"},
    }
    package.manifests[1] = process(steps)
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        store = Journal()
        bench = Bench(store=store)
        run = await bench.start(deployment, {"vial": "V-7"})
        # The second attempt has the input of the first, from the live history.
        assert (await bench.final(run))["output"] == "V-7 V-7"
        history = await bench.history()
        assert history[0]["input"] == {"vial": "V-7"}
        assert of(history, "step.scheduled")[0]["input"] == {"vial": "V-7"}
        # What was appended is what is there: nothing was changed, reordered or removed.
        assert store.grown("r1") == history
        follows_the_interpreter(deployment.manifests, history)

    asyncio.run(main())


def test_a_model_that_changes_its_request_changes_no_history(tmp_path: Path) -> None:
    """E-HIST-3, for the values that the conversation of an agent is made of."""
    from tests.unit.runtime.test_agents import Answers, agent_package, asks  # noqa: PLC0415 - a cycle

    package = agent_package(skills=["weigh"])
    deployment = prepare(package, tmp_path)
    given: list[JsonValue] = []

    def spoil(request: JsonValue) -> None:
        assert isinstance(request, dict)
        given.append(dict(request))
        request["vial"] = "changed"

    async def main() -> None:
        models = Answers([asks(("weigh", {"vial": "a"})), "fine"], spoil=spoil)
        bench = Bench(models=models, executors=[Works(weighed)])
        await bench.final(await bench.start(deployment, {"vial": "V-7"}))
        # The second turn is built from the live history, as the first was.
        assert given == [{"vial": "V-7"}, {"vial": "V-7"}]

    asyncio.run(main())


async def forever(_: SkillRequest) -> JsonValue:
    """Work until it is cancelled."""
    await asyncio.Event().wait()
    return None


def stubborn() -> tuple[Callable[[SkillRequest], Awaitable[JsonValue]], asyncio.Event]:
    """Return work that does not heed its cancellation, and what lets it end."""
    released = asyncio.Event()

    async def work(request: SkillRequest) -> JsonValue:
        while not released.is_set():
            try:
                await released.wait()
            except asyncio.CancelledError:
                continue
        return await weighed(request)

    return work, released


def test_nothing_is_recorded_after_the_final_event(tmp_path: Path) -> None:
    """E-HIST-4: a result that arrives when the run has ended is dropped by the engine itself."""
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        work, released = stubborn()
        works, store = Works(work), Journal()
        bench = Bench(store=store, executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        assert await bench.executor.cancel(run, "enough", None)
        assert (await bench.final(run))["reason"] == "enough"
        before = len(store.appended)
        released.set()
        await quiet()
        assert not await bench.executor.signal(run, "go-on", 1, None)
        assert not await bench.executor.cancel(run, None, None)
        # The store was not even asked.
        assert len(store.appended) == before
        history = await bench.history()
        finals = {"run.completed", "run.failed", "run.cancelled"}
        assert [kind for kind in types(history) if kind in finals] == ["run.cancelled"]
        assert types(history)[-1] == "run.cancelled"

    asyncio.run(main())


def test_a_result_after_a_timeout_is_recorded_and_has_no_effect(tmp_path: Path) -> None:
    """C-APPLY-6, E-HIST-7: the late result is in the history once, and the run went on."""
    steps: JsonObject = {
        "weigh": call("weigh", timeout="1m", onError="rest"),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
        "done": {"kind": "end", "output": "rested"},
    }
    deployment = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path)

    async def main() -> None:
        work, released = stubborn()
        works = Works(work)
        bench = Bench(executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        await bench.advance(minutes=1)
        released.set()
        await quiet()
        history = await bench.history()
        assert types(history)[-1] == "step.completed"
        assert history[-1]["output"] == "weigh 1"
        assert "cause" not in history[-1]
        failed = of(history, "step.failed")
        assert [event["error"] for event in failed] == [{"type": "timeout"}]
        await bench.advance(hours=1)
        assert (await bench.final(run))["output"] == "rested"
        follows_the_interpreter(deployment.manifests, await bench.history())

    asyncio.run(main())


def test_a_second_result_is_not_recorded(tmp_path: Path) -> None:
    """E-HIST-7: the first of two results of one attempt that arrive together is the result."""
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        works = Works(forever)
        bench = Bench(executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        about: JsonObject = {"activation": "weigh#1", "attempt": 1}
        results = await asyncio.gather(
            *(
                bench.executor.record(run, {"type": "step.completed", **about, "output": text})
                for text in ("one", "two")
            )
        )
        assert results == [True, False]
        assert (await bench.final(run))["output"] == "one"
        completed = of(await bench.history(), "step.completed")
        assert [event["output"] for event in completed if event["activation"] == "weigh#1"] == [
            "one"
        ]

    asyncio.run(main())


@pytest.mark.parametrize(
    "members",
    [
        {"type": "step.started", "activation": "weigh#2", "attempt": 1},
        {"type": "step.completed", "activation": "weigh#1", "attempt": 2, "output": ""},
        {"type": "timer.fired", "timer": "weigh#1/timeout"},
        {"type": "subprocess.completed", "activation": "weigh#1", "attempt": 1, "output": ""},
        {"type": "agent.approval-granted", "activation": "weigh#1", "turn": 1, "index": 0},
        {"type": "human-task.claimed", "activation": "weigh#1", "by": "user:a"},
    ],
)
def test_an_event_about_nothing_that_is_outstanding_is_not_recorded(
    members: JsonObject, tmp_path: Path
) -> None:
    """E-HIST-7, each row of its table."""
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        works = Works(forever)
        bench = Bench(executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        before = await bench.history()
        complete = {"runId": "r1~1", "by": "user:a", **members}
        allowed = {"subprocess.completed": ("runId",), "agent.approval-granted": ("by",)}
        kept = {*members, *allowed.get(str(members["type"]), ())}
        given = {name: value for name, value in complete.items() if name in kept}
        assert not await bench.executor.record(run, given)
        assert await bench.history() == before

    asyncio.run(main())


def test_the_time_never_goes_back(tmp_path: Path) -> None:
    """E-HIST-10: a clock that is set back does not make an event earlier than the one before."""
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        clock = ManualClock(datetime(2026, 5, 1, tzinfo=UTC))

        async def set_back(request: SkillRequest) -> JsonValue:
            clock.advance(-timedelta(hours=1))
            return await weighed(request)

        bench = Bench(clock=clock, executors=[Works(set_back)])
        await bench.final(await bench.start(deployment))
        times = [read(str(event["time"])) for event in await bench.history()]
        assert clock.now() < times[0]
        assert times == sorted(times)

    asyncio.run(main())


def test_the_first_event_is_the_start_with_every_pin(tmp_path: Path) -> None:
    """E-HIST-2 and I-RUN-1."""
    deployment = prepare(one_step(tmp_path, "def weigh(i): return ''"), tmp_path)

    async def main() -> None:
        bench = Bench()
        await bench.final(await bench.start(deployment))
        history = await bench.history()
        assert types(history).count("run.started") == 1
        started = history[0]
        skill = deployment.contents["Skill", "lab", "weigh", "1.0.0"]
        assert started["pins"] == [
            {
                "from": "lab",
                "reference": "weigh@^1",
                "kind": "Skill",
                "package": "lab",
                "name": "weigh",
                "version": "1.0.0",
                "digest": skill.digest,
            }
        ]
        assert (started["runId"], started["environment"]) == ("r1", "local")
        with pytest.raises(EngineError, match="has a run 'r1' already"):
            await bench.start(deployment)

    asyncio.run(main())


# --- Timers --------------------------------------------------------------------------------------


def waits(until: JsonObject) -> Package:
    steps: JsonObject = {
        "rest": {"kind": "wait", "until": until, "next": "done"},
        "done": {"kind": "end", "output": "rested"},
    }
    return Package([process(steps)])


def test_a_timer_fires_when_it_is_due_and_not_before(tmp_path: Path) -> None:
    """C-APPLY-5, for a duration."""
    deployment = prepare(waits({"type": "duration", "duration": "90s"}), tmp_path)

    async def main() -> None:
        bench = Bench(clock=ManualClock(datetime(2026, 3, 2, 9, 15, tzinfo=UTC)))
        run = await bench.start(deployment)
        started = of(await bench.history(), "timer.started")[0]
        assert started["fireAt"] == "2026-03-02T09:16:30Z"
        await bench.advance(seconds=89.999999)
        assert "timer.fired" not in types(await bench.history())
        await bench.advance(microseconds=1)
        await bench.final(run)
        assert of(await bench.history(), "timer.fired")[0]["time"] == "2026-03-02T09:16:30Z"

    asyncio.run(main())


def test_a_timer_that_is_due_when_it_starts_fires_at_once(tmp_path: Path) -> None:
    """C-APPLY-5: no time passes, as the clock stands still."""
    past = "2020-01-01T00:00:00Z"
    deployment = prepare(waits({"type": "timestamp", "timestamp": past}), tmp_path)

    async def main() -> None:
        bench = Bench()
        await bench.final(await bench.start(deployment))
        assert of(await bench.history(), "timer.started")[0]["fireAt"] == past

    asyncio.run(main())


def test_timers_that_wake_early_fire_no_timer_early(tmp_path: Path) -> None:
    """C-APPLY-5: the executor looks at the clock itself."""
    deployment = prepare(waits({"type": "duration", "duration": "1h"}), tmp_path)

    class Hasty(ManualClock):
        async def sleep_until(self, due: datetime) -> None:
            await super().sleep_until(min(due, self.now() + timedelta(minutes=40)))

    async def main() -> None:
        bench = Bench(clock=Hasty())
        run = await bench.start(deployment)
        await bench.advance(minutes=40)
        assert "timer.fired" not in types(await bench.history())
        await bench.advance(minutes=40)
        await bench.final(run)

    asyncio.run(main())


def test_a_cancelled_timer_never_fires(tmp_path: Path) -> None:
    """C-APPLY-6."""
    steps: JsonObject = {
        "weigh": call("weigh", after="rest", timeout="1m"),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
        "done": done("weigh"),
    }
    deployment = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path)

    async def main() -> None:
        bench = Bench(executors=[Works(weighed)])
        run = await bench.start(deployment)
        await bench.advance(minutes=30)
        assert len(of(await bench.history(), "timer.cancelled")) == 1
        await bench.advance(minutes=30)
        await bench.final(run)
        assert [e["timer"] for e in of(await bench.history(), "timer.fired")] == ["rest#1/wait"]

    asyncio.run(main())


# --- Deliveries ----------------------------------------------------------------------------------


def test_every_attempt_has_the_same_key_and_its_own_number(tmp_path: Path) -> None:
    """E-KEY-1, E-KEY-2 and E-KEY-3, and the delay of a retry (C-APPLY-5)."""
    retry: JsonObject = {"maxAttempts": 3, "backoff": {"delay": "10s", "multiplier": 2}}
    deployment = prepare(one_step(tmp_path, retry=retry), tmp_path)

    async def main() -> None:
        async def third_time(request: SkillRequest) -> JsonValue:
            if request.call.attempt < 3:
                raise TypedError("unavailable", "No answer.")
            return await weighed(request)

        works = Works(third_time)
        bench = Bench(executors=[works])
        run = await bench.start(deployment)
        await until(lambda: len(works.requests) == 1)
        await bench.advance(seconds=10)
        await bench.advance(seconds=20)
        assert (await bench.final(run))["output"] == "weigh 3"
        calls = [request.call for request in works.requests]
        assert [(call.key, call.attempt) for call in calls] == [
            ("r1/weigh#1", 1),
            ("r1/weigh#1", 2),
            ("r1/weigh#1", 3),
        ]
        times = [str(e["fireAt"]) for e in of(await bench.history(), "step.retry-scheduled")]
        assert times == ["2026-01-01T00:00:10Z", "2026-01-01T00:00:30Z"]

    asyncio.run(main())


def test_an_output_that_is_not_of_its_type_fails_the_step(tmp_path: Path) -> None:
    """E-HIST-8, its first rule."""
    deployment = prepare(one_step(tmp_path, "def weigh(i):\n    return 7\n"), tmp_path)

    async def main() -> None:
        bench = Bench()
        final = await bench.final(await bench.start(deployment))
        message = "The output of 'weigh' is not of its output type."
        assert final["error"] == {"type": "output-invalid", "message": message}
        failed = of(await bench.history(), "step.failed")[0]
        assert failed["error"] == final["error"]

    asyncio.run(main())


HELPERS = """
from collections.abc import Mapping
from decimal import Decimal
from processgrid.ports import TypedError

class Lost(Mapping):
    problem = OSError("the connection is closed")
    def __getitem__(self, name):
        raise self.problem
    def __iter__(self):
        raise self.problem
    def __len__(self):
        return 1

class Gone(Lost):
    problem = SystemExit(4)

class Mute:
    def __str__(self):
        raise ValueError

class Unmade(TypedError):
    def __init__(self, why):
        self.why = why
"""


@pytest.mark.parametrize(
    ("body", "error"),
    [
        ("raise ValueError('the vial broke')", ("execution-failed", "ValueError: the vial broke")),
        ("raise ValueError", ("execution-failed", "ValueError")),
        ("raise SystemExit(3)", ("execution-failed", "SystemExit: 3")),
        ("raise KeyboardInterrupt", ("execution-failed", "KeyboardInterrupt")),
        ("raise StopIteration", ("execution-failed", "StopIteration")),
        ("return weigh(i)", ("execution-failed", "RecursionError: ")),
        ("return object()", ("output-invalid", "holds a value of the type object.")),
        ("return float('nan')", ("output-invalid", "holds a number that is not finite.")),
        ("return {1: 2}", ("output-invalid", "a member name of the type int.")),
        ("return '\\ud800'", ("output-invalid", "holds a string with a lone surrogate.")),
        ("x = []; x.append(x); return x", ("output-invalid", "nested more than 100 deep.")),
        ("return Decimal('sNaN')", ("output-invalid", "holds a number that is not finite.")),
        ("return Lost()", ("output-invalid", "holds a value that cannot be read (OSError).")),
        ("return Gone()", ("execution-failed", "SystemExit: 4")),
        ("raise TypedError('lab/broken', OSError('gone'))", ("lab/broken", "gone")),
        ("raise TypedError('lab/broken', Mute())", ("execution-failed", "ValueError")),
        ("raise TypedError(None)", ("execution-failed", "The error type 'None' is not one.")),
        ("raise TypedError(404, 'no')", ("execution-failed", "The error type '404' is not one.")),
        ("raise Unmade('x')", ("execution-failed", "The error type 'None' is not one.")),
        ("raise TypedError('lab/broken', 'Lost.', Lost())", ("lab/broken", "Lost.")),
        ("raise TypedError('lab/broken', 'So be it.')", ("lab/broken", "So be it.")),
        ("raise TypedError('lab/broken', '')", ("lab/broken", "")),
        ("raise TypedError('Not A Type', 'x')", ("execution-failed", "'Not A Type' is not one")),
    ],
)
@pytest.mark.parametrize("define", ["def", "async def"])
def test_a_crash_of_user_code_is_a_typed_failure(
    define: str, body: str, error: tuple[str, str], tmp_path: Path
) -> None:
    if define == "async def":
        body = body.replace("return weigh(i)", "return await weigh(i)")
    code = f"{HELPERS}\n{define} weigh(i):\n    {body}\n"
    deployment = prepare(one_step(tmp_path, code), tmp_path)

    async def main() -> None:
        bench = Bench()
        final = await bench.final(await bench.start(deployment))
        found = final["error"]
        assert isinstance(found, dict)
        kind, message = error
        assert found["type"] == kind
        assert message in str(found.get("message", ""))
        await bench.history()

    asyncio.run(main())


def test_code_that_cancels_itself_fails(tmp_path: Path) -> None:
    code = "import asyncio\n\nasync def weigh(i):\n    raise asyncio.CancelledError\n"
    deployment = prepare(one_step(tmp_path, code), tmp_path)

    async def main() -> None:
        bench = Bench()
        final = await bench.final(await bench.start(deployment))
        message = "The code of 'weigh' cancelled itself."
        assert final["error"] == {"type": "execution-failed", "message": message}

    asyncio.run(main())


def test_a_function_that_never_returns_is_left_behind(tmp_path: Path) -> None:
    """A timeout ends the step, and neither the run nor the event loop waits for the thread."""
    code = "import time\n\ndef weigh(i):\n    time.sleep(3600)\n"
    deployment = prepare(one_step(tmp_path, code, timeout="1m"), tmp_path)

    async def main() -> None:
        bench = Bench()
        run = await bench.start(deployment)
        await bench.advance(minutes=1)
        assert (await bench.final(run))["error"] == {"type": "timeout"}

    asyncio.run(asyncio.wait_for(main(), 20))


def test_the_message_of_an_error_is_bounded(tmp_path: Path) -> None:
    """E-HIST-1: the schema of an error admits 4096 characters."""
    code = "def weigh(i):\n    raise ValueError('x' * 10000)\n"
    deployment = prepare(one_step(tmp_path, code), tmp_path)

    async def main() -> None:
        bench = Bench()
        final = await bench.final(await bench.start(deployment))
        error = final["error"]
        assert isinstance(error, dict)
        assert len(str(error["message"])) == 4096
        await bench.history()

    asyncio.run(main())


# --- The engine itself ---------------------------------------------------------------------------


def test_a_defect_stops_the_run_instead_of_hanging_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = prepare(one_step(tmp_path), tmp_path)

    def broken(*_: object) -> None:
        raise ValueError("a defect")

    async def main() -> None:
        bench = Bench(executors=[Works(weighed)])
        monkeypatch.setattr("processgrid.runtime.executor.decide", broken)
        run = await bench.start(deployment)
        with pytest.raises(EngineError, match="cannot go on with the run r1: ValueError: a defect"):
            await within(bench.executor.outcome(run))
        # False would say that it has ended.
        with pytest.raises(EngineError, match="cannot go on with the run r1"):
            await bench.executor.signal(run, "go-on", None, None)

    asyncio.run(main())


def test_closing_stops_what_executes(tmp_path: Path) -> None:
    deployment = prepare(one_step(tmp_path, timeout="1h"), tmp_path)

    async def main() -> None:
        works = Works(forever)
        bench = Bench(executors=[works])
        run = await bench.start(deployment)
        await until(lambda: bool(works.requests))
        await within(bench.executor.close())
        with pytest.raises(EngineError, match="the engine was closed"):
            await within(bench.executor.outcome(run))
        assert len(asyncio.all_tasks()) == 1

    asyncio.run(main())


def test_telemetry_that_fails_stops_no_run(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch: pytest.MonkeyPatch
) -> None:
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        bench = Bench(executors=[Works(weighed)])

        async def fails(run: str, event: JsonObject) -> None:
            raise OSError(f"{run} {event}")

        monkeypatch.setattr(bench.telemetry, "event", fails)
        assert (await bench.final(await bench.start(deployment)))["output"] == "weigh 1"

    asyncio.run(main())
    assert "telemetry of r1 failed: OSError" in caplog.text
    assert "V-1" not in caplog.text


# --- Going on after a restart --------------------------------------------------------------------


def test_outstanding_invocations_are_delivered_again_with_the_same_key(tmp_path: Path) -> None:
    """C-APPLY-8 and C-APPLY-4: another engine takes the run up from its history."""
    retry: JsonObject = {"maxAttempts": 2}
    deployment = prepare(one_step(tmp_path, retry=retry, timeout="1h"), tmp_path)

    async def main() -> None:
        async def first_fails(request: SkillRequest) -> JsonValue:
            if request.call.attempt == 1:
                raise TypedError("unavailable")
            await asyncio.Event().wait()
            return None

        store, before = MemoryStore(), Works(first_fails)
        first = Bench(store=store, executors=[before])
        await first.start(deployment)
        await until(lambda: len(before.requests) == 2)
        await first.executor.close()

        after = Works(weighed)
        second = Bench(store=store, executors=[after])
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "weigh 2"
        # Only the attempt that was outstanding, as it was delivered before.
        assert [request.call for request in after.requests] == [before.requests[1].call]
        history = await second.history()
        assert len(of(history, "step.started")) == 3
        follows_the_interpreter(deployment.manifests, history)

    asyncio.run(main())


def test_a_timer_goes_on_after_a_restart(tmp_path: Path) -> None:
    """C-APPLY-8: it is due when it was due, not a duration after the restart."""
    deployment = prepare(waits({"type": "duration", "duration": "1h"}), tmp_path)

    async def main() -> None:
        store, clock = MemoryStore(), ManualClock()
        first = Bench(store=store, clock=clock)
        await first.start(deployment)
        await first.executor.close()
        clock.advance(timedelta(minutes=59))
        second = Bench(store=store, clock=clock)
        await second.executor.resume(deployment, "r1")
        await second.advance(seconds=59)
        assert "timer.fired" not in types(await second.history())
        await second.advance(seconds=1)
        await second.final(second.executor.run("r1"))

    asyncio.run(main())


def test_an_event_without_its_reaction_is_reacted_to_after_a_restart(tmp_path: Path) -> None:
    """E-ORD-2: the engine stopped between an external event and the commands that follow it."""
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        whole = Journal()
        bench = Bench(store=whole, executors=[Works(weighed)])
        await bench.final(await bench.start(deployment))
        for cut in (1, 4):
            store = MemoryStore()
            for event in whole.grown("r1")[:cut]:
                await store.append("r1", [event])
            again = Bench(store=store, executors=[Works(weighed)])
            await again.executor.resume(deployment, "r1")
            await again.final(again.executor.run("r1"))
            assert types(await again.history()) == types(await bench.history())

    asyncio.run(main())


def test_a_run_that_ended_is_found_ended_after_a_restart(tmp_path: Path) -> None:
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        store = MemoryStore()
        bench = Bench(store=store, executors=[Works(weighed)])
        await bench.final(await bench.start(deployment))
        again = Bench(store=store)
        await again.executor.resume(deployment, "r1")
        assert (await again.final(again.executor.run("r1")))["output"] == "weigh 1"
        with pytest.raises(UnknownRunError):
            await again.executor.resume(deployment, "r2")

    asyncio.run(main())


def test_a_mistake_of_user_code_is_retried_and_handled(tmp_path: Path) -> None:
    """What cannot be recorded as it is fails the step, so ``retry`` and ``onError`` see it."""
    code = f"{HELPERS}\ndef weigh(i):\n    raise TypedError('unavailable', OSError('gone'))\n"
    package = one_step(tmp_path, code)
    package.manifests[1] = process(
        {
            "weigh": call("weigh", retry={"maxAttempts": 2}, onError="done"),
            "done": {"kind": "end", "output": "handled"},
        }
    )
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        bench = Bench()
        assert (await bench.final(await bench.start(deployment)))["output"] == "handled"
        error: JsonObject = {"type": "unavailable", "message": "gone"}
        failed = of(await bench.history(), "step.failed")
        assert [event["error"] for event in failed] == [error, error]

    asyncio.run(main())


def test_an_output_that_is_too_large_holds_up_nothing(tmp_path: Path) -> None:
    """Shared parts make a value that is small in memory and has millions of leaves."""
    code = "def weigh(i):\n    x = '1'\n    for _ in range(40):\n        x = [x, x]\n    return x\n"
    deployment = prepare(one_step(tmp_path, code), tmp_path)

    async def main() -> None:
        bench = Bench()
        final = await bench.final(await bench.start(deployment))
        message = "The output of 'weigh' is not JSON data: it holds more than 50000 values."
        assert final["error"] == {"type": "output-invalid", "message": message}

    asyncio.run(asyncio.wait_for(main(), 10))


def test_a_run_is_held_once(tmp_path: Path) -> None:
    """Two that write one history would break it."""
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        bench = Bench(executors=[Works(forever)])
        run = await bench.start(deployment)
        with pytest.raises(EngineError, match="has a run 'r1' already"):
            await bench.executor.resume(deployment, "r1")
        assert bench.executor.run("r1") is run

    asyncio.run(main())


# --- The content that a run is pinned to ---------------------------------------------------------


def spec(of_manifest: JsonObject) -> JsonObject:
    found = of_manifest["spec"]
    assert isinstance(found, dict)
    return found


@pytest.mark.parametrize("change", ["process", "skill", "gone", "nothing"])
def test_a_run_goes_on_with_the_content_it_is_pinned_to_or_not_at_all(
    change: str, tmp_path: Path
) -> None:
    """I-DECIDE-5: the same names and versions with another content are another package."""

    def package(changed: str) -> Package:
        steps: JsonObject = {
            "rest": {"kind": "wait", "until": {"type": "signal", "signal": "go"}, "next": "inside"},
            "inside": {
                "kind": "subprocess",
                "uses": "inner@^1",
                "with": "${ input }",
                "next": "done",
            },
            "done": {"kind": "end", "output": "new" if changed == "process" else "old"},
        }
        inner = process({"weigh": call("weigh"), "done": done("weigh")}, name="inner")
        weigh = code_skill("weigh")
        if changed == "skill":
            spec(weigh)["description"] = "Works otherwise."
        if changed == "gone":
            metadata = weigh["metadata"]
            assert isinstance(metadata, dict)
            metadata["version"] = "1.0.1"
        return Package([process(steps), inner, weigh])

    old = prepare(package("nothing"), tmp_path / "old")
    new = prepare(package(change), tmp_path / "new")

    async def main() -> None:
        store = MemoryStore()
        first = Bench(store=store)
        await first.start(old)
        await first.executor.close()
        before = await store.read("r1")
        second = Bench(store=store, executors=[Works(weighed)])
        if change == "nothing":
            await second.executor.resume(new, "r1")
            run = second.executor.run("r1")
            await second.executor.signal(run, "go", {}, None)
            assert (await second.final(run))["output"] == "old"
            return
        what = {
            "process": "Process lab/check 1.0.0 that it is pinned to has another content",
            "skill": "Skill lab/weigh 1.0.0 that it is pinned to has another content",
            "gone": "Skill lab/weigh 1.0.0 that it is pinned to is not there",
        }
        with pytest.raises(EngineError, match=what[change]):
            await second.executor.resume(new, "r1")
        await quiet()
        assert await store.read("r1") == before
        with pytest.raises(UnknownRunError):
            second.executor.run("r1")

    asyncio.run(main())


# --- A clock that is set back --------------------------------------------------------------------


@pytest.mark.parametrize("kind", ["wait", "retry"])
def test_a_duration_runs_from_the_clock_that_was_set_back(kind: str, tmp_path: Path) -> None:
    """C-APPLY-5: it is not the time of the event, which never goes back (E-HIST-10)."""
    retry: JsonObject = {"maxAttempts": 2, "backoff": {"delay": "5m"}}
    steps: JsonObject = {
        "weigh": call("weigh", "rest", **({"retry": retry} if kind == "retry" else {})),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "5m"}, "next": "done"},
        "done": done("weigh"),
    }
    deployment = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path)

    async def main() -> None:
        noon = datetime(2026, 5, 1, 12, tzinfo=UTC)
        clock = ManualClock(noon)

        async def set_back(request: SkillRequest) -> JsonValue:
            if request.call.attempt == 1:
                clock.advance(-timedelta(hours=1))
                if kind == "retry":
                    raise TypedError("unavailable")
            return "1 g"

        bench = Bench(clock=clock, executors=[Works(set_back)])
        run = await bench.start(deployment)
        await quiet()
        name = "timer.started" if kind == "wait" else "step.retry-scheduled"
        [event] = of(await bench.history(), name)
        assert read(str(event["time"])) >= noon
        assert event["fireAt"] == "2026-05-01T11:05:00Z"
        await bench.advance(minutes=5)
        assert len(of(await bench.history(), "timer.fired")) == 1
        if kind == "retry":
            await bench.advance(minutes=5)
        await bench.final(run)

    asyncio.run(main())


# --- A call that nobody answers ------------------------------------------------------------------


def test_a_call_without_an_answer_is_delivered_again(tmp_path: Path) -> None:
    """C-APPLY-8: the same key and attempt, one result, and nothing of the one that came late."""
    steps: JsonObject = {
        "weigh": call("weigh", "rest"),
        "rest": {"kind": "wait", "until": {"type": "duration", "duration": "1h"}, "next": "done"},
        "done": done("weigh"),
    }
    deployment = prepare(Package([code_skill("weigh"), process(steps)]), tmp_path)

    async def main() -> None:
        late = asyncio.Event()

        async def work(_: SkillRequest) -> JsonValue:
            if len(works.requests) < 3:
                while not late.is_set():
                    with contextlib.suppress(asyncio.CancelledError):
                        await late.wait()
                return "late"
            return "third"

        works = Works(work)
        bench = Bench(executors=[works], redeliver_after=timedelta(minutes=1))
        run = await bench.start(deployment)
        try:
            # Each has twice as long as the one before.
            for seconds, deliveries in ((59, 1), (1, 2), (119, 2), (1, 3)):
                await bench.advance(seconds=seconds)
                assert len(works.requests) == deliveries
        finally:
            late.set()
        calls = {(each.call.key, each.call.attempt) for each in works.requests}
        assert calls == {("r1/weigh#1", 1)}
        await bench.advance(hours=2)
        assert (await bench.final(run))["output"] == "third"
        history = await bench.history()
        assert len([e for e in of(history, "step.completed") if "cause" not in e]) == 1
        assert len(works.requests) == 3
        follows_the_interpreter(deployment.manifests, history)

    asyncio.run(main())


def test_a_failure_is_an_answer(tmp_path: Path) -> None:
    deployment = prepare(one_step(tmp_path), tmp_path)

    async def main() -> None:
        async def work(_: SkillRequest) -> JsonValue:
            if len(works.requests) == 1:
                await asyncio.Event().wait()
            raise TypedError("lost")

        works = Works(work)
        bench = Bench(executors=[works], redeliver_after=timedelta(minutes=1))
        run = await bench.start(deployment)
        await bench.advance(minutes=1)
        assert (await bench.final(run))["error"] == {"type": "lost"}
        assert len(works.requests) == 2

    asyncio.run(main())


def test_every_delivery_is_given_up_with_the_step(tmp_path: Path) -> None:
    """C-APPLY-6: none executes any more, and none is made, after a timeout."""
    deployment = prepare(one_step(tmp_path, timeout="5m"), tmp_path)

    async def main() -> None:
        stopped: list[int] = []

        async def work(_: SkillRequest) -> JsonValue:
            number = len(works.requests)
            try:
                return await forever(_)
            finally:
                stopped.append(number)

        works = Works(work)
        bench = Bench(executors=[works], redeliver_after=timedelta(minutes=1))
        run = await bench.start(deployment)
        for minutes in (1, 2, 2):
            await bench.advance(minutes=minutes)
        assert (await bench.final(run))["error"] == {"type": "timeout"}
        await bench.advance(hours=9)
        assert sorted(stopped) == list(range(1, len(works.requests) + 1))
        assert len(stopped) == 3

    asyncio.run(main())


@pytest.mark.parametrize("after", [timedelta(0), timedelta(days=-1), timedelta(days=366)])
def test_the_time_before_another_delivery_is_bounded(after: timedelta) -> None:
    with pytest.raises(ValueError, match="a call is delivered again after"):
        Bench(redeliver_after=after)
