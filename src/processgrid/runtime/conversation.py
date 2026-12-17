"""What a model is given: the conversation of an agent step, and the prompt of a prompt skill.

The conversation of turn *t* (``I-AGENT-2``) is read from the history of the run alone, so a call
that is delivered again, also after a restart, is given the same.
"""

from collections.abc import Awaitable, Callable, Iterable

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.events import (
    Event,
    EventAgentApprovalDenied,
    EventAgentModelCallCompleted,
    EventAgentModelCallRequested,
    EventAgentToolCallCompleted,
    EventAgentToolCallFailed,
    EventStepScheduled,
    model_json,
)
from processgrid.core.interpreter.manifests import Program
from processgrid.core.schema.types import Type
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.scope import signature
from processgrid.core.validator.values import items, member, spec_of, text
from processgrid.ports import (
    ModelConnection,
    ModelRequest,
    Tool,
    ToolCall,
    ToolResult,
    Turn,
)


def type_of(program: Program, manifest: Manifest, name: str) -> JsonValue:
    """Return the ``input`` or ``output`` type of ``manifest`` as one schema."""
    found = signature(program.context, manifest, name)
    # The manifests of a run passed static validation.
    assert isinstance(found, Type)  # noqa: S101 - see above
    return found.schema


def connection_to(
    connection: Manifest, secret: Callable[[str], Awaitable[str | None]]
) -> ModelConnection:
    """Return the model that ``connection`` names; ``secret`` resolves a secret by its name."""
    spec = spec_of(connection)
    configuration = member(spec, "configuration")
    credentials = text(member(member(spec, "secrets"), "credentials"), "secret")

    async def resolve() -> str | None:
        return None if credentials is None else await secret(credentials)

    return ModelConnection(
        connection.name,
        str(configuration["provider"]),
        str(configuration["model"]),
        text(configuration, "endpoint"),
        resolve,
    )


def _tools(program: Program, agent: Manifest) -> tuple[Tool, ...]:
    found: list[Tool] = []
    for index in range(len(items(spec_of(agent), "skills"))):
        skill = program.resolve(agent, f"/spec/skills/{index}").manifest
        spec = spec_of(skill)
        # Every skill and agent has a description; that of a process is in its metadata.
        described = text(spec, "description") or text(
            member(skill.value, "metadata"), "description"
        )
        found.append(Tool(skill.name, described or "", type_of(program, skill, "input")))
    return tuple(found)


def _results(events: Iterable[Event], activation: str, turn: int) -> dict[int, ToolResult]:
    """Return the result of each tool call of ``turn`` by its index."""
    found: dict[int, ToolResult] = {}
    for event in events:
        match event:
            case EventAgentToolCallCompleted(activation=at, turn=of, index=index):
                result = ToolResult(output=event.output)
            case EventAgentToolCallFailed(activation=at, turn=of, index=index):
                result = ToolResult(error=model_json(event.error))
            case EventAgentApprovalDenied(activation=at, turn=int() as of, index=int() as index):
                refusal: dict[str, JsonValue] = {"type": "approval-denied"}
                if event.reason is not None:
                    refusal["message"] = event.reason
                result = ToolResult(error=refusal)
            case _:
                continue
        if (at, of) == (activation, turn):
            found[index] = result
    return found


def _turns(events: list[Event], activation: str, before: int) -> tuple[Turn, ...]:
    """Return the turns of the agent step before the turn ``before``, in order."""
    found: list[Turn] = []
    for event in events:
        if (
            isinstance(event, EventAgentModelCallCompleted)
            and event.activation == activation
            and event.turn < before
            # An earlier attempt of the turn may have given an output that was not valid.
            and event.tool_calls is not None
        ):
            results = _results(events, activation, event.turn)
            calls = [ToolCall(call.name, call.arguments) for call in event.tool_calls]
            found.append(Turn(tuple((call, results[at]) for at, call in enumerate(calls))))
    return tuple(found)


def agent_request(  # noqa: PLR0913, PLR0917 - what the request is made of
    program: Program,
    events: list[Event],
    event: EventAgentModelCallRequested,
    agent: Manifest,
    instructions: str,
    connection: ModelConnection,
) -> ModelRequest:
    """Return the model call that ``event`` asks for, with the conversation up to its turn."""
    scheduled = next(
        each
        for each in events
        if isinstance(each, EventStepScheduled) and each.activation == event.activation
    )
    return ModelRequest(
        caller=agent.name,
        turn=event.turn,
        connection=connection,
        parameters=member(member(spec_of(agent), "model"), "parameters"),
        instructions=instructions,
        input=scheduled.input,
        output=type_of(program, agent, "output"),
        tools=_tools(program, agent),
        turns=_turns(events, event.activation, event.turn),
        key=event.idempotency_key,
        attempt=event.attempt,
    )


def prompt_request(  # noqa: PLR0913 - what the request is made of
    program: Program,
    skill: Manifest,
    prompt: str,
    connection: ModelConnection,
    *,
    key: str,
    attempt: int,
) -> ModelRequest:
    """Return the one model call of a prompt skill."""
    implementation = member(spec_of(skill), "implementation")
    return ModelRequest(
        caller=skill.name,
        turn=1,
        connection=connection,
        parameters=member(member(implementation, "model"), "parameters"),
        instructions=prompt,
        input=ABSENT,
        output=type_of(program, skill, "output"),
        key=key,
        attempt=attempt,
    )
