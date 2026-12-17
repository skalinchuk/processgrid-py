"""``pg run``: one run of a process, with its answers read from files.

The run ends by itself or not at all for want of somebody: whenever it goes no further, the next
answer of the file is given, and when the file has none that fits, the run is cancelled, so that
the command ends with a typed failure and never waits for a person who is not there. A run that
waits for a time waits for it.
"""

import asyncio
import contextlib
import sys

from processgrid.adapters.memory import ScriptedModels, ScriptedSkills
from processgrid.cli.recordings import Recordings
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.engine import Engine, RunCancelledError, RunFailedError
from processgrid.runtime.people import Approval, Task, TaskError


class _People:
    """Answers tasks and approvals from the recordings, each of these used once."""

    def __init__(self, recordings: Recordings) -> None:
        self._tasks = list(recordings.tasks)
        self._approvals = list(recordings.approvals)

    async def act(self, engine: Engine, run: str) -> str | None:
        """Give one answer to ``run``; return why that cannot be done, if it cannot."""
        for task in await engine.tasks(run):
            return await self._answer(engine, task)
        for approval in await engine.approvals(run):
            return await self._decide(engine, approval)
        return "The run waits for a signal, and nobody sends one."

    async def _answer(self, engine: Engine, task: Task) -> str | None:
        found = next((each for each in self._tasks if each.step == task.step), None)
        if found is None:
            return f"No answer is given for the task of the step '{task.step}'."
        self._tasks.remove(found)
        try:
            await engine.answer_task(task, found.answer, by=found.by)
        except (TaskError, ValueError) as refusal:
            return f"The answer for the step '{task.step}' is refused: {refusal}."
        return None

    async def _decide(self, engine: Engine, approval: Approval) -> str | None:
        found = next((each for each in self._approvals if each.skill == approval.skill), None)
        if found is None:
            return f"No decision is given on the call of '{approval.skill}'."
        self._approvals.remove(found)
        try:
            await engine.decide_approval(
                approval, granted=found.granted, by=found.by, reason=found.reason
            )
        except (TaskError, ValueError) as refusal:
            return f"The decision on the call of '{approval.skill}' is refused: {refusal}."
        return None


async def _run(
    package: str, process: str, given: JsonValue, environment: str | None, recordings: Recordings
) -> tuple[bool, JsonValue]:
    executors = [ScriptedSkills(recordings.skills)] if recordings.skills else []
    people = _People(recordings)
    async with Engine(models=ScriptedModels(recordings.models), executors=executors) as engine:
        await engine.load(package, environment=environment)
        run = await engine.start(process, given)
        result = asyncio.create_task(engine.result(run))
        while not result.done():
            settled = asyncio.create_task(engine.settled(run))
            await asyncio.wait({result, settled}, return_when=asyncio.FIRST_COMPLETED)
            settled.cancel()
            if not result.done():
                # Until a moment ago it needed somebody; it may have ended since.
                missing = await people.act(engine, run)
                if missing is not None:
                    await engine.cancel(run, reason=missing[:4096])
        try:
            return True, await result
        except RunFailedError as failed:
            error: JsonObject = {"type": failed.error.type}
            if failed.error.message is not None:
                error["message"] = failed.error.message
            if failed.error.payload is not ABSENT:
                error["payload"] = failed.error.payload
        except RunCancelledError as cancelled:
            error = {"type": "cancelled"}
            if cancelled.reason is not None:
                error["message"] = cancelled.reason
        return False, {"error": error}


def run_process(
    package: str, process: str, given: JsonValue, environment: str | None, recordings: Recordings
) -> tuple[bool, JsonValue]:
    """Run ``process`` of the package at ``package`` to its end.

    Return whether it completed, and its output or ``{"error": <typed failure>}``. What the code
    of a skill prints goes to standard error: standard output is for the result.
    """
    with contextlib.redirect_stdout(sys.stderr):
        return asyncio.run(_run(package, process, given, environment, recordings))
