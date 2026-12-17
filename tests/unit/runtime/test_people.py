"""Tasks for people, and who may do what with them (``E-HIST-8``, ``E-HIST-9``)."""

import asyncio
from collections.abc import Mapping
from pathlib import Path

import pytest
from tests.unit.runtime.bench import (
    Bench,
    Package,
    follows_the_interpreter,
    manifest,
    of,
    prepare,
    process,
    record,
    types,
)

from processgrid.core._json import JsonObject, JsonValue
from processgrid.runtime.deployment import Deployment
from processgrid.runtime.executor import Run
from processgrid.runtime.people import TaskError

FORM = record(approved={"type": "boolean"})
GROUPS = {"user:ada": ["group:managers"], "user:bob": ["group:technicians"]}
YES: JsonObject = {"approved": True}


def asking(principals: list[JsonValue] | None = None, **members: JsonValue) -> Package:
    """Return a package whose process asks a manager, or Cleo."""
    step: JsonObject = {
        "kind": "human",
        "title": "Approve ${ input.vial }",
        "instructions": "Look at it.",
        "form": FORM,
        "assignees": ["group:managers", "user:cleo"],
        "next": "done",
        **members,
    }
    steps: JsonObject = {
        "approve": step,
        "done": {"kind": "end", "output": "${ string(steps.approve.output.approved) }"},
    }
    manifests = [process(steps)]
    if principals is not None:
        manifests.append(manifest("Environment", "bench", {"principals": principals}, None))
    return Package(manifests)


async def open_task(
    deployment: Deployment, groups: Mapping[str, list[str]] = GROUPS
) -> tuple[Bench, Run, str]:
    bench = Bench(groups=groups)
    run = await bench.start(deployment)
    (task,) = bench.executor.tasks(run)
    return bench, run, task.id


def test_a_task_is_offered_and_answered(tmp_path: Path) -> None:
    deployment = prepare(asking(), tmp_path)

    async def main() -> None:
        bench, run, _ = await open_task(deployment)
        (task,) = bench.executor.tasks(run)
        assert (task.run, task.id, task.title) == ("r1", "approve#1", "Approve V-1")
        assert (task.instructions, task.form) == ("Look at it.", FORM)
        assert task.assignees == ("group:managers", "user:cleo")
        assert task.claimant is None
        await bench.executor.answer(run, task.id, YES, "user:ada")
        assert (await bench.final(run))["output"] == "true"
        assert bench.executor.tasks(run) == []
        history = await bench.history()
        assert of(history, "human-task.answered")[0]["by"] == "user:ada"
        follows_the_interpreter(deployment.manifests, history)
        with pytest.raises(TaskError, match="the run r1 has no open task 'approve#1'"):
            await bench.executor.answer(run, task.id, YES, "user:ada")

    asyncio.run(main())


def test_an_answer_that_is_not_of_the_form_is_refused_and_not_recorded(tmp_path: Path) -> None:
    """E-HIST-8: the task stays open."""
    deployment = prepare(asking(), tmp_path)

    async def main() -> None:
        bench, run, task = await open_task(deployment)
        before = await bench.history()
        answers: list[JsonValue] = [{"approved": "yes"}, {}, None, {**YES, "more": 1}]
        for answer in answers:
            with pytest.raises(TaskError, match="not valid against the form"):
                await bench.executor.answer(run, task, answer, "user:ada")
        assert await bench.history() == before
        await bench.executor.answer(run, task, YES, "user:ada")

    asyncio.run(main())


def test_who_may_act_on_a_task(tmp_path: Path) -> None:
    """E-HIST-9: assignees claim, the claimant delegates to a user, and only it answers then."""
    deployment = prepare(asking(), tmp_path)

    async def main() -> None:
        bench, run, task = await open_task(deployment)
        engine = bench.executor
        with pytest.raises(TaskError, match="'user:bob' is not an assignee"):
            await engine.answer(run, task, YES, "user:bob")
        with pytest.raises(TaskError, match="'user:bob' is not an assignee"):
            await engine.claim(run, task, "user:bob")
        with pytest.raises(TaskError, match="not claimed by 'user:ada'"):
            await engine.delegate(run, task, "user:ada", "user:bob")
        await engine.claim(run, task, "user:ada")
        assert engine.tasks(run)[0].claimant == "user:ada"
        with pytest.raises(TaskError, match="is claimed by 'user:ada'"):
            await engine.claim(run, task, "user:cleo")
        with pytest.raises(TaskError, match="is claimed by 'user:ada'"):
            await engine.answer(run, task, YES, "user:cleo")
        with pytest.raises(TaskError, match="not claimed by 'user:cleo'"):
            await engine.delegate(run, task, "user:cleo", "user:bob")
        with pytest.raises(TaskError, match="delegated to a user, not to 'group:managers'"):
            await engine.delegate(run, task, "user:ada", "group:managers")
        await engine.delegate(run, task, "user:ada", "user:bob")
        with pytest.raises(TaskError, match="is claimed by 'user:bob'"):
            await engine.answer(run, task, YES, "user:ada")
        await engine.answer(run, task, {"approved": False}, "user:bob")
        assert (await bench.final(run))["output"] == "false"
        recorded = [kind for kind in types(await bench.history()) if kind.startswith("human")]
        assert recorded == [
            "human-task.created",
            "human-task.claimed",
            "human-task.delegated",
            "human-task.answered",
        ]
        follows_the_interpreter(deployment.manifests, await bench.history())

    asyncio.run(main())


def test_an_escalation_has_new_assignees_and_no_claimant(tmp_path: Path) -> None:
    """E-HIST-9, after ``human-task.escalated``."""
    escalation: JsonObject = {"action": "escalate", "assignees": ["user:dan"], "timeout": "1h"}
    deployment = prepare(asking(timeout="1h", onTimeout=escalation), tmp_path)

    async def main() -> None:
        bench, run, task = await open_task(deployment)
        await bench.executor.claim(run, task, "user:ada")
        await bench.advance(hours=1)
        (found,) = bench.executor.tasks(run)
        assert (found.assignees, found.claimant) == (("user:dan",), None)
        with pytest.raises(TaskError, match="'user:ada' is not an assignee"):
            await bench.executor.answer(run, task, YES, "user:ada")
        await bench.executor.answer(run, task, YES, "user:dan")
        await bench.final(run)

    asyncio.run(main())


def test_a_task_that_timed_out_is_closed(tmp_path: Path) -> None:
    deployment = prepare(asking(timeout="1h"), tmp_path)

    async def main() -> None:
        bench, run, task = await open_task(deployment)
        await bench.advance(hours=1)
        assert (await bench.final(run))["error"] == {"type": "timeout"}
        with pytest.raises(TaskError, match="no open task"):
            await bench.executor.claim(run, task, "user:ada")

    asyncio.run(main())


def test_a_principal_that_the_environment_does_not_list_does_not_exist(tmp_path: Path) -> None:
    """E-HIST-9: nobody acts under a name that the environment does not know."""
    deployment = prepare(asking(["group:managers", "user:ada", "user:cleo"]), tmp_path)

    async def main() -> None:
        bench, run, task = await open_task(deployment)
        with pytest.raises(TaskError, match="'user:bob' does not exist in the environment"):
            await bench.executor.answer(run, task, YES, "user:bob")
        await bench.executor.claim(run, task, "user:ada")
        with pytest.raises(TaskError, match="'user:bob' does not exist in the environment"):
            await bench.executor.delegate(run, task, "user:ada", "user:bob")
        await bench.executor.answer(run, task, YES, "user:ada")

    asyncio.run(main())


def test_what_has_no_proper_form_is_refused_before_it_is_recorded(tmp_path: Path) -> None:
    """E-HIST-1: what a caller gives is checked against the schema of its event."""
    deployment = prepare(asking(), tmp_path)

    async def main() -> None:
        bench, run, task = await open_task(deployment)
        engine = bench.executor
        with pytest.raises(ValueError, match="/by"):
            await engine.claim(run, task, "ada")
        with pytest.raises(ValueError, match="/activation"):
            await engine.claim(run, "no task", "user:ada")
        with pytest.raises(ValueError, match="/name"):
            await engine.signal(run, "Not a name", None, None)
        with pytest.raises(ValueError, match="/reason"):
            await engine.cancel(run, "", None)
        assert types(await bench.history())[-1] == "human-task.created"
        assert await engine.signal(run, "go-on", None, "user:ada")
        assert (await bench.history())[-1]["payload"] is None

    asyncio.run(main())
