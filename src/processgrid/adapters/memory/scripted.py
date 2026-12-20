"""Recorded answers, replayed in place of a model or of a skill that the engine cannot run.

A recording is used for the first request it fits, and once. A request that fits no recording left
is not expected: it fails with ``execution-failed``, so a run that goes another way than the one
that was recorded ends with a failure that says so, and never reaches a model.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from typing import Literal

from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.ports import (
    ModelRequest,
    ModelResponse,
    SkillRequest,
    ToolCall,
    TypedError,
    Usage,
)


def _fits(recorded: JsonValue | Absent, asked: JsonValue | Absent) -> bool:
    """Whether a recording that names ``recorded`` is for ``asked``; one that names none is."""
    if recorded is ABSENT:
        return True
    return asked is not ABSENT and json_equal(recorded, asked)


def _failure(error: JsonObject) -> TypedError:
    message = error.get("message")
    return TypedError(
        str(error.get("type")),
        None if message is None else str(message),
        error.get("payload", ABSENT),
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedModelResponse:
    """What a model answered: ``output``, ``tool_calls`` or ``error``, and what it was asked.

    ``caller`` is the prompt skill or the agent that calls; ``turn``, ``input`` and
    ``instructions``, when given, must be those of the request too.
    """

    caller: str
    turn: int | None = None
    input: JsonValue | Absent = ABSENT
    instructions: str | None = None
    output: JsonValue | Absent = ABSENT
    tool_calls: tuple[ToolCall, ...] = ()
    error: JsonObject | None = None
    usage: Usage = field(default_factory=Usage)

    def fits(self, request: ModelRequest) -> bool:
        """Whether this is the answer to ``request``."""
        return (
            self.caller == request.caller
            and self.turn in (None, request.turn)
            and self.instructions in (None, request.instructions)
            and _fits(self.input, request.input)
        )


class ScriptedModels:
    """A ``ModelProvider`` that replays recorded responses and serves every provider by name."""

    def __init__(self, responses: Iterable[RecordedModelResponse] = ()) -> None:
        """Replay ``responses``, each once."""
        self._left = list(responses)

    @property
    def left(self) -> Sequence[RecordedModelResponse]:
        """The responses that no request has used."""
        return tuple(self._left)

    def serves(self, provider: str) -> bool:
        """Serve every provider: no provider is reached."""
        del provider
        return True

    async def complete(self, request: ModelRequest) -> ModelResponse:
        """Return the first response that fits ``request``, and use it up."""
        for index, recorded in enumerate(self._left):
            if recorded.fits(request):
                del self._left[index]
                if recorded.error is not None:
                    raise _failure(recorded.error)
                return ModelResponse(recorded.output, recorded.tool_calls, recorded.usage)
        raise TypedError(
            "execution-failed",
            f"No recorded response fits the model call of '{request.caller}', turn {request.turn}.",
        )


@dataclass(frozen=True, slots=True, kw_only=True)
class RecordedSkillResult:
    """What a skill returned, ``output`` or ``error``, for any input or for ``input`` alone."""

    skill: str
    """The name of the skill, or ``<package>/<name>``."""
    input: JsonValue | Absent = ABSENT
    output: JsonValue | Absent = ABSENT
    error: JsonObject | None = None


class ScriptedSkills:
    """A ``SkillReplay`` of recorded results, for the skills it has recordings of."""

    replays: Literal[True] = True

    def __init__(self, results: Iterable[RecordedSkillResult] = ()) -> None:
        """Replay ``results``, each once."""
        self._left = list(results)
        self._names = frozenset(result.skill for result in self._left)

    @property
    def left(self) -> Sequence[RecordedSkillResult]:
        """The results that no request has used."""
        return tuple(self._left)

    def runs(self, package: str, name: str) -> bool:
        """Whether a result of the skill was recorded, used or not."""
        return name in self._names or f"{package}/{name}" in self._names

    async def run(self, request: SkillRequest) -> JsonValue:
        """Return the first result that fits ``request``, and use it up."""
        names = (request.name, f"{request.package}/{request.name}")
        for index, recorded in enumerate(self._left):
            if recorded.skill in names and _fits(recorded.input, request.input):
                del self._left[index]
                if recorded.error is not None:
                    raise _failure(recorded.error)
                return None if recorded.output is ABSENT else recorded.output
        raise TypedError(
            "execution-failed", f"No recorded result fits the call of the skill '{request.name}'."
        )
