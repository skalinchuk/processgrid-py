"""``Engine``: processes run inside a Python program.

The engine keeps its runs in the memory of the process and its timers in the event loop: when the
program ends, so do they. It starts no process by itself - it has no triggers - and reaches no
model unless it is given a ``ModelProvider``.
"""

import asyncio
import uuid
from collections.abc import Iterable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Self

from processgrid.adapters.memory import EnvironmentSecrets, MemoryStore, MemoryTimers
from processgrid.authoring import addition_of
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.interpreter.events import EventRunCompleted, EventRunFailed, given
from processgrid.core.validator.resolve import Manifest
from processgrid.ports import (
    ModelProvider,
    SecretStore,
    SkillExecutor,
    StateStore,
    Telemetry,
    Timers,
    TypedError,
)
from processgrid.runtime import redelivery
from processgrid.runtime.deployment import Deployment, InvalidPackageError, Support, load
from processgrid.runtime.executor import EngineError, Executor
from processgrid.runtime.jsondata import NotJsonError, copied, json_data
from processgrid.runtime.people import Approval, Task
from processgrid.runtime.redaction import Redactor
from processgrid.runtime.skills import Skills


class RunFailedError(Exception):
    """A run ended with ``run.failed``; ``error`` has the type, the message and the payload."""

    def __init__(self, run: str, error: TypedError) -> None:
        """Describe the failure of ``run``."""
        super().__init__(f"the run {run} failed: {error}")
        self.run: str = run
        self.error: TypedError = error


class RunCancelledError(Exception):
    """A run ended with ``run.cancelled``."""

    def __init__(self, run: str, reason: str | None) -> None:
        """Say why ``run`` was cancelled, if somebody said so."""
        super().__init__(f"the run {run} was cancelled" + (f": {reason}" if reason else ""))
        self.run: str = run
        self.reason: str | None = reason


class InvalidInputError(ValueError):
    """The input of a process is not JSON data of its input type; no run was started."""


class Engine:
    """Loads packages, runs their processes and takes what people and other programs tell them.

    Every method is to be awaited in one event loop, the first that the engine is used in.
    ``processgrid.sync.Engine`` has the same methods for a program without one.

    JSON data goes in and comes out: ``None``, ``bool``, ``int``, ``str``, lists and dictionaries.
    A number with a fraction may be given as a ``float`` and is always returned as a ``Decimal``.
    """

    def __init__(  # noqa: PLR0913 - one parameter for each adapter
        self,
        *,
        models: ModelProvider | None = None,
        secrets: SecretStore | None = None,
        executors: Iterable[SkillExecutor] = (),
        groups: Mapping[str, Iterable[str]] | None = None,
        store: StateStore | None = None,
        timers: Timers | None = None,
        telemetry: Telemetry | None = None,
        redeliver_after: timedelta = redelivery.DEFAULT,
    ) -> None:
        """Make an engine that has loaded nothing.

        Args:
            models: what calls the models of agents and prompt skills; without it they fail.
            secrets: where the values of secrets are, by default the environment variables.
            executors: what runs skills that the engine itself does not, such as those in another
                language; the first that runs a skill is asked.
            groups: the groups that each user is in, ``{"user:ada": ["group:managers"]}``.
            store: what keeps the histories, by default the memory of the process.
            timers: what wakes the runs that wait, by default the clock of the system.
            telemetry: what is told every event, with its payloads reduced.
            redeliver_after: how long a skill or a model has to answer before the same call is made
                again, with the same idempotency key, beside the first; the time doubles with each.
                The first answer counts. Make it longer than the slowest of them takes.

        """
        redactor = self._redactor = Redactor()
        self._models = models
        timers = timers or MemoryTimers()
        self._skills = Skills(
            models,
            secrets or EnvironmentSecrets(),
            tuple(executors),
            redactor,
            redelivery.Redelivery(timers, redeliver_after),
        )
        self._executor = Executor(
            store=store or MemoryStore(),
            timers=timers,
            skills=self._skills,
            redactor=redactor,
            telemetry=telemetry,
            groups=groups,
        )
        self._packages: dict[str, Deployment] = {}
        self._loop: asyncio.AbstractEventLoop | None = None

    def _enter(self) -> None:
        loop = asyncio.get_running_loop()
        if self._loop is None:
            self._loop = loop
        if self._loop is not loop:
            raise EngineError("the engine is used in another event loop than before")

    async def __aenter__(self) -> Self:
        """Return the engine, which is closed at the end of the block."""
        self._enter()
        return self

    async def __aexit__(self, *_: object) -> None:
        """Close the engine."""
        await self.close()

    async def close(self) -> None:
        """Stop everything that still executes. A run that has not ended never will."""
        self._enter()
        await self._executor.close()

    async def load(
        self,
        package: str | Path,
        *,
        environment: str | None = None,
        skills: Iterable[object] = (),
    ) -> None:
        """Read and validate the package in the directory ``package``, and make it ready to run.

        The packages it depends on are read from the directories of their names beside it.

        Args:
            package: the directory that holds ``processgrid.yaml``.
            environment: the name of the ``Environment`` of the package that the runs have; it may
                be left out when the package has one, or none.
            skills: functions decorated with ``@skill``, which become skills of the package.

        Raises:
            InvalidPackageError: when the package is not valid, with the diagnostics.
            PathError: when there is no package to read.

        """
        self._enter()
        additions = [addition_of(each) for each in skills]
        found = await load(Path(package), environment=environment, additions=additions)
        self._packages[found.name] = found

    def _process(self, name: str) -> tuple[Deployment, Manifest]:
        """Return the process ``name``, with ``<package>/`` before it or ``@<version>`` after."""
        package, slash, rest = name.rpartition("/")
        own, _, version = rest.partition("@")
        found = [
            (deployment, process)
            for deployment in self._packages.values()
            if not slash or deployment.name == package
            for process in deployment.processes(own)
            if not version or str(process.version) == version
        ]
        if not found:
            raise LookupError(f"no package that was loaded has the process '{name}'")
        if len({deployment.name for deployment, _ in found}) > 1:
            raise LookupError(f"several packages have the process '{name}': name the package too")
        return found[-1]

    async def start(self, process: str, input: object = None) -> str:  # noqa: A002 - its name in a process
        """Start a run of ``process`` and return its identifier.

        Args:
            process: the name of a process, as ``name``, ``package/name`` or ``name@version``. Of
                several versions the highest is taken.
            input: the input, JSON data of the input type of the process. ``None`` is the empty
                object for a process that does not take ``null``.

        Raises:
            InvalidPackageError: when this engine cannot run the process, with diagnostics that
                say what is missing: a secret, a model, the runtime of a skill.
            InvalidInputError: when the input is not of the input type.
            LookupError: when there is no such process.

        """
        self._enter()
        deployment, manifest = self._process(process)
        support = Support(
            runs=lambda package, name: self._skills.executor(package, name) is not None,
            serves=lambda provider: self._models is not None and self._models.serves(provider),
            secret=self._skills.find,
            replays=self._skills.replays,
        )
        obstacles = await deployment.obstacles(manifest, support)
        if obstacles:
            raise InvalidPackageError(f"the process '{process}' cannot be run here", obstacles)
        try:
            value = self._redactor.value(json_data(input))
        except NotJsonError as problem:
            raise InvalidInputError(f"the input of '{process}' holds {problem}") from None
        run = f"run-{uuid.uuid4().hex}"
        if value is None and not deployment.admits_input(manifest, value):
            value = {}
        if not deployment.admits_input(manifest, value):
            raise InvalidInputError(f"the input is not of the input type of '{process}'")
        await self._executor.start(deployment, manifest, run, value)
        return run

    async def result(self, run: str) -> JsonValue:
        """Wait for the end of ``run`` and return its output, a copy that is the caller's.

        Raises:
            RunFailedError: when the run failed.
            RunCancelledError: when the run was cancelled.
            EngineError: when the engine cannot go on with the run.

        """
        self._enter()
        final = await self._executor.outcome(self._executor.run(run))
        match final:
            case EventRunCompleted():
                return copied(final.output)
            case EventRunFailed():
                error = final.error
                payload = given(error, "payload")
                if payload is not ABSENT:
                    payload = copied(payload)
                failure = TypedError(error.type, error.message, payload)
                raise RunFailedError(run, failure)
            case _:
                reason: object = getattr(final, "reason", None)
                raise RunCancelledError(run, None if reason is None else str(reason))

    async def signal(
        self, run: str, name: str, payload: JsonValue | Absent = ABSENT, *, by: str | None = None
    ) -> bool:
        """Send the signal ``name`` to ``run``; ``False`` when the run has ended.

        Args:
            run: the identifier of the run.
            name: the name of the signal.
            payload: its data, JSON data as for ``start``.
            by: the principal that sends it, such as ``user:ada``.

        Raises:
            ValueError: when one of them is not what a signal may have; the run goes on.
            EngineError: when the engine cannot go on with the run.

        """
        self._enter()
        return await self._executor.signal(self._executor.run(run), name, payload, by)

    async def cancel(self, run: str, *, reason: str | None = None, by: str | None = None) -> bool:
        """Ask ``run`` to be cancelled; ``False`` when it has ended.

        ``ValueError`` when the reason or the principal cannot be recorded; the run goes on.
        """
        self._enter()
        return await self._executor.cancel(self._executor.run(run), reason, by)

    async def tasks(self, run: str) -> list[Task]:
        """Return the open tasks for people of ``run`` and of the runs it started."""
        self._enter()
        return self._executor.tasks(self._executor.run(run))

    async def answer_task(self, task: Task, answer: object, *, by: str) -> None:
        """Answer ``task`` for the principal ``by``; ``TaskError`` when that is refused.

        ``ValueError`` when the answer is not JSON data, or ``by`` is no principal.
        """
        self._enter()
        run = self._executor.run(task.run)
        await self._executor.answer(run, task.id, answer, by)

    async def claim_task(self, task: Task, *, by: str) -> None:
        """Claim ``task`` for the user ``by``: nobody else can answer it then."""
        self._enter()
        await self._executor.claim(self._executor.run(task.run), task.id, by)

    async def delegate_task(self, task: Task, *, by: str, to: str) -> None:
        """Hand ``task``, which ``by`` has claimed, to the user ``to``."""
        self._enter()
        await self._executor.delegate(self._executor.run(task.run), task.id, by, to)

    async def approvals(self, run: str) -> list[Approval]:
        """Return the calls of agents that wait for an approval, in ``run`` and those it started."""
        self._enter()
        return self._executor.approvals(self._executor.run(run))

    async def decide_approval(
        self, approval: Approval, *, granted: bool, by: str, reason: str | None = None
    ) -> None:
        """Approve or refuse a call for ``by``; the model is told the ``reason`` of a refusal."""
        self._enter()
        run = self._executor.run(approval.run)
        await self._executor.decide_approval(
            run, approval.id, granted=granted, by=by, reason=reason
        )

    async def settled(self, run: str) -> None:
        """Wait until ``run`` has ended or goes no further unless somebody acts on it.

        After that ``tasks`` and ``approvals`` say what it waits for; with neither it waits for a
        signal, or has ended.
        """
        self._enter()
        await self._executor.settled(self._executor.run(run))

    async def history(self, run: str) -> list[JsonObject]:
        """Return the events of ``run``, with the payloads reduced as its environment says."""
        self._enter()
        return await self._executor.history(self._executor.run(run))
