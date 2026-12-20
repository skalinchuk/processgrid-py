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
    """Answers tasks and approvals from the recordings, each of these used once.

    One that is refused is not used: another instance of the same step may be what it is for.
    """

    def __init__(self, recordings: Recordings) -> None:
        self._tasks = list(recordings.tasks)
        self._approvals = list(recordings.approvals)
        self._refused: list[str] = []
        """Why answers were refused the last time that the run needed somebody."""

    async def act(self, engine: Engine, run: str) -> str | None:
        """Give one answer to ``run``; return why that cannot be done, if it cannot.

        Every open task and approval is tried: the file need not answer one that the run can do
        without.
        """
        self._refused = []
        tasks, approvals = await engine.tasks(run), await engine.approvals(run)
        for task in tasks:
            if await self._answer(engine, task):
                return None
        for approval in approvals:
            if await self._decide(engine, approval):
                return None
        missing = [f"No answer is given for the task of the step '{task.step}'." for task in tasks]
        missing += [f"No decision is given on the call of '{each.skill}'." for each in approvals]
        waits = "The run waits for a signal, and nobody sends one."
        return " ".join(dict.fromkeys(self._refused or missing or [waits]))

    async def _answer(self, engine: Engine, task: Task) -> bool:
        """Whether an answer of the file was taken for ``task``."""
        for found in [each for each in self._tasks if each.step == task.step]:
            try:
                await engine.answer_task(task, found.answer, by=found.by)
            except (TaskError, ValueError) as refusal:
                self._refused.append(
                    f"The answer for the step '{task.step}' is refused: {refusal}."
                )
            else:
                self._tasks.remove(found)
                return True
        return False

    async def _decide(self, engine: Engine, approval: Approval) -> bool:
        """Whether a decision of the file was taken for ``approval``."""
        for found in [each for each in self._approvals if each.skill == approval.skill]:
            try:
                await engine.decide_approval(
                    approval, granted=found.granted, by=found.by, reason=found.reason
                )
            except (TaskError, ValueError) as refusal:
                self._refused.append(
                    f"The decision on the call of '{approval.skill}' is refused: {refusal}."
                )
            else:
                self._approvals.remove(found)
                return True
        return False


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
