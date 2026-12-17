"""Calling a Python function as the implementation of a skill.

A function takes the input of the skill and, when it has a second positional parameter, the
``Call`` with the idempotency key, the attempt and the connections; it returns the output. It may
be a coroutine function, which runs in the event loop of the engine, or a plain one, which runs in
a thread of its own, so that it never holds up another run.

A function that ``@skill`` decorated carries a ``Signature``, which reads its input into the types
of its parameters and writes what it returns. Any other function is given JSON data and returns it.
"""

import asyncio
import contextvars
import inspect
import threading
from collections.abc import Callable
from dataclasses import dataclass
from typing import cast

from processgrid.core._json import JsonValue
from processgrid.ports import Call
from processgrid.runtime.jsondata import json_data

type SkillCode = Callable[[object, Call], object]
"""The function of a skill. One with a single parameter is called with its input alone."""

SIGNATURE = "__processgrid_signature__"
"""The attribute of a decorated function that holds its ``Signature``."""


@dataclass(frozen=True, slots=True)
class Signature:
    """How the JSON data of a skill becomes the values of a function, and back."""

    read: Callable[[JsonValue], object]
    write: Callable[[object], object]


def _plain(value: JsonValue) -> object:
    # The function may change its input: the history it comes from must not change with it.
    return json_data(value)


_JSON = Signature(read=_plain, write=lambda value: value)


def _takes_call(function: SkillCode) -> bool:
    positional = (inspect.Parameter.POSITIONAL_ONLY, inspect.Parameter.POSITIONAL_OR_KEYWORD)
    parameters = inspect.signature(function).parameters.values()
    return sum(parameter.kind in positional for parameter in parameters) > 1


async def call_function(function: SkillCode, value: JsonValue, call: Call) -> object:
    """Call ``function`` with the input ``value`` and return what it returns, as it wrote it."""
    found: object = getattr(function, SIGNATURE, None)
    signature = found if isinstance(found, Signature) else _JSON
    given = signature.read(value)
    alone = cast("Callable[[object], object]", function)
    two = _takes_call(function)

    def work() -> object:
        return function(given, call) if two else alone(given)

    returned = work() if inspect.iscoroutinefunction(function) else await in_thread(work)
    if inspect.isawaitable(returned):
        waited: object = await returned
        returned = waited
    return signature.write(returned)


async def in_thread[T](work: Callable[[], T]) -> T:
    """Run ``work`` in a thread of its own and return its result.

    The thread is a daemon: one that never ends, after its step timed out, keeps neither the event
    loop nor the process from ending, as a thread of the default executor would.
    """
    loop = asyncio.get_running_loop()
    done: asyncio.Future[T] = loop.create_future()
    context = contextvars.copy_context()

    def settle(result: T | None, error: BaseException | None) -> None:
        if done.done():
            return
        if error is None:
            done.set_result(result)  # type: ignore[arg-type]  # the result, as there is no error
        elif isinstance(error, StopIteration):
            # A future refuses it.
            done.set_exception(RuntimeError("StopIteration"))
        else:
            done.set_exception(error)

    def run() -> None:
        result, error = None, None
        try:
            result = context.run(work)
        except BaseException as raised:
            error = raised
        try:
            loop.call_soon_threadsafe(settle, result, error)
        except RuntimeError:
            # The loop was closed while the work went on: nobody waits for the result.
            return

    threading.Thread(target=run, name="processgrid-skill", daemon=True).start()
    return await done
