"""The port of models: one call of a model, for a prompt skill or a turn of an agent."""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Protocol

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Absent


@dataclass(frozen=True, slots=True)
class ModelConnection:
    """The model that is called: the configuration of a ``model-provider`` connection."""

    name: str
    provider: str
    model: str
    endpoint: str | None
    credentials: Callable[[], Awaitable[str | None]] = field(repr=False)
    """Resolves the secret ``credentials`` of the connection; ``None`` when it has none."""


@dataclass(frozen=True, slots=True)
class Tool:
    """A skill that the model may ask for."""

    name: str
    description: str
    input: JsonValue
    """The input type, a JSON Schema without references to files."""


@dataclass(frozen=True, slots=True)
class ToolCall:
    """A tool the model asked for, and the arguments it gave."""

    name: str
    arguments: JsonValue


@dataclass(frozen=True, slots=True)
class ToolResult:
    """What came of a tool call: its output, or the error that the model is told."""

    output: JsonValue | Absent = ABSENT
    error: JsonObject | None = None


@dataclass(frozen=True, slots=True)
class Turn:
    """An earlier turn of an agent: the calls the model asked for, each with its result."""

    calls: tuple[tuple[ToolCall, ToolResult], ...]


@dataclass(frozen=True, slots=True)
class ModelRequest:
    """One call of a model: the whole conversation, and the type the answer must have."""

    caller: str
    """The name of the prompt skill or of the agent."""
    turn: int
    """The turn of an agent, from 1; 1 for a prompt skill."""
    connection: ModelConnection
    parameters: JsonObject
    """The parameters as the manifest writes them. One that the provider does not support fails
    the call: it is never dropped silently."""
    instructions: str
    """The instructions of an agent, or the prompt of a prompt skill."""
    input: JsonValue | Absent
    """The input of an agent; ``ABSENT`` for a prompt skill, whose prompt holds it."""
    output: JsonValue
    """The type of the answer, a JSON Schema without references to files."""
    tools: tuple[Tool, ...] = ()
    turns: tuple[Turn, ...] = ()
    key: str = ""
    """The idempotency key of the call."""
    attempt: int = 1


@dataclass(frozen=True, slots=True)
class Usage:
    """What a call consumed. ``cost`` is ``{"amount": <minor units>, "currency": <ISO 4217>}``."""

    input_tokens: int = 0
    output_tokens: int = 0
    cost: JsonObject | None = None


@dataclass(frozen=True, slots=True)
class ModelResponse:
    """The answer of a model: its output, or the tools it asks for, and never both."""

    output: JsonValue | Absent = ABSENT
    tool_calls: tuple[ToolCall, ...] = ()
    usage: Usage = field(default_factory=Usage)


class ModelProvider(Protocol):
    """Calls the models of one or more providers."""

    def serves(self, provider: str) -> bool:
        """Whether it reaches the models of ``provider``, as a connection names it."""
        ...

    async def complete(self, request: ModelRequest) -> ModelResponse:
        """Call the model once and return its answer; ``TypedError`` for a typed failure."""
        ...
