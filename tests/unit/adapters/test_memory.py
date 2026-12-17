"""The memory adapters: what each promises its port."""

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from processgrid.adapters.memory import (
    EnvironmentSecrets,
    ManualClock,
    MemorySecrets,
    MemoryStore,
    MemoryTimers,
    RecordedModelResponse,
    RecordedSkillResult,
    ScriptedModels,
    ScriptedSkills,
    SystemClock,
)
from processgrid.core._json import JsonObject, JsonValue
from processgrid.ports import (
    Call,
    ModelConnection,
    ModelRequest,
    SkillRequest,
    StoreConflictError,
    ToolCall,
    TypedError,
)


def test_the_store_takes_events_in_order_and_gives_copies() -> None:
    async def main() -> None:
        store = MemoryStore()
        assert await store.read("r1") == ()
        first: JsonObject = {"sequence": 1, "input": [1]}
        await store.append("r1", [first, {"sequence": 2}])
        first["input"] = None
        read = await store.read("r1")
        assert list(read) == [{"sequence": 1, "input": [1]}, {"sequence": 2}]
        read[0]["input"] = None
        assert (await store.read("r1"))[0]["input"] == [1]
        for wrong in ([2], [4], [3, 5]):
            with pytest.raises(StoreConflictError, match="the run r1 has 2 events"):
                await store.append("r1", [{"sequence": number} for number in wrong])
        with pytest.raises(StoreConflictError):
            await store.append("r2", [{"sequence": 2}])
        assert len(await store.read("r1")) == 2
        with pytest.raises(StoreConflictError, match="another number of events"):
            await store.reduce("r1", [{"sequence": 1}])
        await store.reduce("r1", [{"sequence": 1}, {"sequence": 2}])
        assert await store.read("r1") == ({"sequence": 1}, {"sequence": 2})

    asyncio.run(main())


def test_timers_follow_their_clock() -> None:
    async def main() -> None:
        clock, fired = ManualClock(), list[str]()
        timers = MemoryTimers(clock)
        start = timers.now()

        async def start_timer(name: str, hours: int) -> None:
            async def fire() -> None:
                fired.append(name)
                # A timer that stops itself while it fires goes on firing.
                await timers.cancel("r1", name)
                await asyncio.sleep(0)
                fired.append(f"{name} done")

            await timers.start("r1", name, start + timedelta(hours=hours), fire)

        for name, hours in (("late", 3), ("cancelled", 1), ("early", 1), ("past", -1)):
            await start_timer(name, hours)
        await asyncio.sleep(0)
        await timers.cancel("r1", "cancelled")
        await timers.cancel("r1", "unknown")
        # One that is started again is one timer.
        await start_timer("late", 2)
        for _ in range(5):
            await asyncio.sleep(0)
        assert fired == ["past", "past done"]
        clock.advance(timedelta(hours=5))
        for _ in range(5):
            await asyncio.sleep(0)
        assert fired == ["past", "past done", "early", "late", "early done", "late done"]

    asyncio.run(main())


def test_the_system_clock_waits() -> None:
    async def main() -> None:
        clock = SystemClock()
        assert clock.now().tzinfo is UTC
        due = clock.now() + timedelta(milliseconds=20)
        await clock.sleep_until(due)
        assert clock.now() >= due
        await clock.sleep_until(datetime(2000, 1, 1, tzinfo=UTC))
        timers, fired = MemoryTimers(), asyncio.Event()

        async def fire() -> None:
            fired.set()

        await timers.start("r1", "t", timers.now(), fire)
        await asyncio.wait_for(fired.wait(), 5)

    asyncio.run(main())


def test_secrets(monkeypatch: pytest.MonkeyPatch) -> None:
    async def main() -> None:
        assert await MemorySecrets({"a": "1"}).get("a") == "1"
        assert await MemorySecrets({}).get("a") is None
        store = EnvironmentSecrets({"LAB_PROD_API_KEY": "1"})
        assert await store.get("lab/prod/api-key") == "1"
        assert await store.get("other") is None
        monkeypatch.setenv("LAB_TEST_KEY", "2")
        assert await EnvironmentSecrets().get("lab.test/key") == "2"

    asyncio.run(main())


async def _no_key() -> None:
    return None


def asked(caller: str, value: JsonValue = None, turn: int = 1) -> ModelRequest:
    return ModelRequest(
        caller=caller,
        turn=turn,
        connection=ModelConnection("model", "example", "example-1", None, _no_key),
        parameters={},
        instructions="Judge.",
        input=value,
        output={},
        tools=(),
        turns=(),
        key="r1/a#1/model-1",
        attempt=1,
    )


def test_a_model_replays_what_was_recorded_and_refuses_the_rest() -> None:
    async def main() -> None:
        error: JsonObject = {"type": "unavailable", "message": "Busy.", "payload": 1}
        models = ScriptedModels(
            [
                RecordedModelResponse(caller="judge", input={"a": 1}, output="one"),
                RecordedModelResponse(caller="judge", turn=2, tool_calls=(ToolCall("t", {}),)),
                RecordedModelResponse(caller="judge", instructions="Other.", output="never"),
                RecordedModelResponse(caller="judge", error=error),
                RecordedModelResponse(caller="judge", error={"type": "unavailable"}),
            ]
        )
        assert models.serves("anything")
        assert (await models.complete(asked("judge", turn=2))).tool_calls[0].name == "t"
        assert (await models.complete(asked("judge", {"a": 1}))).output == "one"
        with pytest.raises(TypedError) as failed:
            await models.complete(asked("judge", {"a": 1}))
        assert (failed.value.type, failed.value.payload) == ("unavailable", 1)
        with pytest.raises(TypedError) as failed:
            await models.complete(asked("judge"))
        assert failed.value.message is None
        assert [left.output for left in models.left] == ["never"]
        for caller in ("judge", "other"):
            with pytest.raises(TypedError, match=f"fits the model call of '{caller}', turn 1"):
                await models.complete(asked(caller))

    asyncio.run(main())


def test_skills_replay_what_was_recorded_and_refuse_the_rest() -> None:
    async def main() -> None:
        skills = ScriptedSkills(
            [
                RecordedSkillResult(skill="lab/weigh", input=1, output="one"),
                RecordedSkillResult(skill="shake", error={"type": "lab/stuck"}),
                RecordedSkillResult(skill="shake"),
            ]
        )
        assert skills.runs("lab", "weigh")
        assert not skills.runs("other", "weigh")
        assert skills.runs("any", "shake")

        def request(name: str, value: JsonValue) -> SkillRequest:
            return SkillRequest("lab", name, "1.0.0", {}, value, Call("k", 1))

        with pytest.raises(TypedError, match="fits the call of the skill 'weigh'"):
            await skills.run(request("weigh", 2))
        assert await skills.run(request("weigh", 1)) == "one"
        with pytest.raises(TypedError) as failed:
            await skills.run(request("shake", 1))
        assert failed.value.type == "lab/stuck"
        assert len(skills.left) == 1
        assert await skills.run(request("shake", 1)) is None
        # It is still the one that has the recordings of the skill.
        assert skills.runs("lab", "weigh")
        assert skills.left == ()

    asyncio.run(main())
