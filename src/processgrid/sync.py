"""``processgrid.sync.Engine``: the embedded engine for a program without an event loop.

Every method is that of ``processgrid.Engine``, and returns when its work is done. The engine has
an event loop of its own in a thread of its own, so it can be used from any thread, also from one
in which an event loop runs already, such as a notebook: the call then holds up that loop until it
returns. Only a skill that runs in the loop of the engine itself cannot use it, and is told so.
"""

import asyncio
import threading
from collections.abc import Coroutine, Iterable, Mapping
from datetime import timedelta
from pathlib import Path
from typing import Self

from processgrid import engine
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.ports import (
    ModelProvider,
    SecretStore,
    SkillExecutor,
    StateStore,
    Telemetry,
    Timers,
)
from processgrid.runtime import redelivery
from processgrid.runtime.executor import EngineError
from processgrid.runtime.people import Approval, Task

__all__ = ["Engine"]


class Engine:
    """``processgrid.Engine`` with methods that block (see the module)."""

    def __init__(  # noqa: PLR0913 - those of processgrid.Engine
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
        """Start the event loop of the engine; ``processgrid.Engine`` explains the parameters."""
        self._engine = engine.Engine(
            models=models,
            secrets=secrets,
            executors=executors,
            groups=groups,
            store=store,
            timers=timers,
            telemetry=telemetry,
            redeliver_after=redeliver_after,
        )
        self._loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self._serve, name="processgrid", daemon=True)
        self._thread.start()

    def _serve(self) -> None:
        self._loop.run_forever()
        self._loop.close()

    def _call[T](self, work: Coroutine[object, object, T]) -> T:
        problem = None
        if threading.current_thread() is self._thread:
            problem = "a skill cannot wait for the engine whose event loop it runs in"
        elif not self._thread.is_alive():
            problem = "the engine was closed"
        if problem is not None:
            work.close()
            raise EngineError(problem)
        future = asyncio.run_coroutine_threadsafe(work, self._loop)
        try:
            return future.result()
        except BaseException:
            # An interrupted program waits no longer, and neither does the engine.
            future.cancel()
            raise

    def __enter__(self) -> Self:
        """Return the engine, which is closed at the end of the block."""
        return self

    def __exit__(self, *_: object) -> None:
        """Close the engine."""
        self.close()

    def close(self) -> None:
        """Stop everything that still executes, and the event loop. It may be called again."""
        if self._thread.is_alive():
            self._call(self._engine.close())
            self._loop.call_soon_threadsafe(self._loop.stop)
            self._thread.join()

    def load(
        self,
        package: str | Path,
        *,
        environment: str | None = None,
        skills: Iterable[object] = (),
    ) -> None:
        """Load a package: ``processgrid.Engine.load``."""
        self._call(self._engine.load(package, environment=environment, skills=skills))

    def start(self, process: str, input: object = None) -> str:  # noqa: A002 - its name in a process
        """Start a run and return its identifier: ``processgrid.Engine.start``."""
        return self._call(self._engine.start(process, input))

    def result(self, run: str) -> JsonValue:
        """Wait for the output of a run: ``processgrid.Engine.result``."""
        return self._call(self._engine.result(run))

    def signal(
        self, run: str, name: str, payload: JsonValue | Absent = ABSENT, *, by: str | None = None
    ) -> bool:
        """Send a signal: ``processgrid.Engine.signal``."""
        return self._call(self._engine.signal(run, name, payload, by=by))

    def cancel(self, run: str, *, reason: str | None = None, by: str | None = None) -> bool:
        """Ask a run to be cancelled: ``processgrid.Engine.cancel``."""
        return self._call(self._engine.cancel(run, reason=reason, by=by))

    def tasks(self, run: str) -> list[Task]:
        """Return the open tasks: ``processgrid.Engine.tasks``."""
        return self._call(self._engine.tasks(run))

    def answer_task(self, task: Task, answer: object, *, by: str) -> None:
        """Answer a task: ``processgrid.Engine.answer_task``."""
        self._call(self._engine.answer_task(task, answer, by=by))

    def claim_task(self, task: Task, *, by: str) -> None:
        """Claim a task: ``processgrid.Engine.claim_task``."""
        self._call(self._engine.claim_task(task, by=by))

    def delegate_task(self, task: Task, *, by: str, to: str) -> None:
        """Hand a task to somebody else: ``processgrid.Engine.delegate_task``."""
        self._call(self._engine.delegate_task(task, by=by, to=to))

    def approvals(self, run: str) -> list[Approval]:
        """Return the open approvals: ``processgrid.Engine.approvals``."""
        return self._call(self._engine.approvals(run))

    def decide_approval(
        self, approval: Approval, *, granted: bool, by: str, reason: str | None = None
    ) -> None:
        """Approve or refuse a call: ``processgrid.Engine.decide_approval``."""
        self._call(self._engine.decide_approval(approval, granted=granted, by=by, reason=reason))

    def settled(self, run: str) -> None:
        """Wait until a run needs somebody or has ended: ``processgrid.Engine.settled``."""
        self._call(self._engine.settled(run))

    def history(self, run: str) -> list[JsonObject]:
        """Return the events of a run: ``processgrid.Engine.history``."""
        return self._call(self._engine.history(run))
