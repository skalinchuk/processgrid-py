"""The ``agent`` step: the turns of a model, its tools, and the policy around them (``I-AGENT``).

Every call is made in the reaction to the event that makes it due, and a result is effective once,
so a run that resumes makes no call again (``I-AGENT-12``).

**No call skips its approval.** ``call-tool`` is emitted in two places: ``_ask``, for a skill
without an effect that the policy wants approved, and ``_granted``, for what a person approved, with
the skill and the arguments that the approval showed. The same holds of ``call-guardrail`` with
``_check`` and ``_granted``.
"""

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.agents import Agent, turn_resolved
from processgrid.core.interpreter.commands import (
    call_guardrail,
    call_model,
    call_tool,
    complete_step,
    fail_step,
    reject_tool_call,
    request_guardrail_approval,
    request_tool_approval,
    schedule_retry,
)
from processgrid.core.interpreter.entry import begin, fail_at_entry, prepare, start_timeout
from processgrid.core.interpreter.errors import MESSAGE_BOUND, core_error
from processgrid.core.interpreter.events import (
    Event,
    EventAgentApprovalDenied,
    EventAgentApprovalGranted,
    EventAgentApprovalRequested,
    EventAgentGuardrailCompleted,
    EventAgentGuardrailFailed,
    EventAgentGuardrailRequested,
    EventAgentModelCallCompleted,
    EventAgentModelCallFailed,
    EventAgentToolCallCompleted,
    EventAgentToolCallFailed,
    RunError,
    RunGuardrail,
    RunPin,
    model_json,
)
from processgrid.core.interpreter.identifiers import (
    TimerName,
    call_key,
    guardrail_call,
    model_call,
    model_retry_timer,
    tool_call,
)
from processgrid.core.interpreter.policy import admits_retry
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.retry import delay
from processgrid.core.interpreter.shadow import suppression
from processgrid.core.interpreter.state import Activation, call_name
from processgrid.core.interpreter.values import fit


def _agent(reaction: Reaction, activation: Activation) -> Agent:
    return Agent(reaction.program, reaction.program.callee(activation.step).manifest)


def _fail(reaction: Reaction, activation: Activation, error: RunError) -> None:
    """Fail the step, which makes one attempt (``I-AGENT-11``)."""
    reaction.emit(fail_step(activation.id, error))


def _call_model(reaction: Reaction, activation: Activation, turn: int, attempt: int = 1) -> None:
    """Call the model, unless the policy does not allow it any more (``I-AGENT-13``)."""
    refusal = _agent(reaction, activation).refusal(turn, activation.calls)
    if refusal is not None:
        _fail(reaction, activation, refusal)
        return
    key = call_key(reaction.state.run, activation.id, model_call(turn))
    reaction.emit(call_model(activation.id, turn=turn, attempt=attempt, key=key))


def _go_on(reaction: Reaction, activation: Activation, turn: int) -> None:
    """Begin the turn after ``turn`` once every tool call of it is resolved (``I-AGENT-8``)."""
    if turn_resolved(activation.calls, turn):
        _call_model(reaction, activation, turn + 1)


def _model_failed(
    reaction: Reaction,
    activation: Activation,
    call: EventAgentModelCallCompleted | EventAgentModelCallFailed,
    error: RunError,
) -> None:
    """Try the model call again after a delay, or fail the step (``I-AGENT-5``)."""
    step, turn, following = activation.step, call.turn, call.attempt + 1
    if not admits_retry(step, call.attempt, error.type):
        _fail(reaction, activation, error)
        return
    reaction.emit(
        schedule_retry(
            activation.id,
            following,
            turn=turn,
            delay=delay(step, call.attempt),
            timer=model_retry_timer(activation.id, turn, following),
        )
    )


def _answered(
    reaction: Reaction, activation: Activation, response: EventAgentModelCallCompleted
) -> None:
    """Take the output of the model, or make the tool calls it asks for (``I-AGENT-3``)."""
    agent = _agent(reaction, activation)
    if response.tool_calls is None:
        # The response has an output, which can be null.
        if reaction.program.admits_output(agent.manifest, response.output):
            _check(reaction, activation, "output", 0, response.output)
        else:
            _model_failed(reaction, activation, response, core_error("output-invalid"))
        return
    if agent.is_last(response.turn):
        _fail(reaction, activation, core_error("max-turns-exceeded"))
        return
    for index, call in enumerate(response.tool_calls):
        _ask(reaction, activation, agent, (response.turn, index), call.name, call.arguments)
    _go_on(reaction, activation, response.turn)


def _ask(  # noqa: PLR0913, PLR0917 - the parts of one tool call
    reaction: Reaction,
    activation: Activation,
    agent: Agent,
    place: tuple[int, int],
    name: str,
    arguments: JsonValue,
) -> None:
    """Answer the request of the model for a tool call: the one at ``place`` (``I-AGENT-4``)."""
    turn, index = place
    skill = agent.tool(name)
    if skill is None:
        error = core_error("tool-not-allowed")
        reaction.emit(reject_tool_call(activation.id, turn=turn, index=index, error=error))
        return
    if not reaction.program.admits_input(skill.manifest, arguments):
        error = core_error("input-invalid")
        reaction.emit(reject_tool_call(activation.id, turn=turn, index=index, error=error))
        return
    effects = agent.approvals(skill)
    suppressed = suppression(reaction, reaction.program.effects(skill.manifest), effects)
    if suppressed is not None:
        # The model receives the error as the result of the call (H-ROLL-12).
        reaction.emit(reject_tool_call(activation.id, turn=turn, index=index, error=suppressed))
        return
    if effects:
        reaction.emit(
            request_tool_approval(
                activation.id,
                turn=turn,
                index=index,
                skill=skill.pin,
                effects=effects,
                arguments=arguments,
            )
        )
        return
    _call_tool(reaction, activation, place, skill.pin, arguments)


def _call_tool(
    reaction: Reaction,
    activation: Activation,
    place: tuple[int, int],
    skill: RunPin,
    arguments: JsonValue,
) -> None:
    turn, index = place
    key = call_key(reaction.state.run, activation.id, tool_call(turn, index))
    reaction.emit(
        call_tool(activation.id, turn=turn, index=index, skill=skill, arguments=arguments, key=key)
    )


def _check(
    reaction: Reaction, activation: Activation, check: str, index: int, value: JsonValue
) -> None:
    """Call the guardrail (``check``, ``index``) with ``value`` (``I-AGENT-14``).

    Where the policy has no such guardrail, ``value`` has passed every one of ``check``: an input
    begins the first turn, and an output completes the step (``I-AGENT-15``).
    """
    agent = _agent(reaction, activation)
    skill = agent.guardrail(check, index)
    if skill is None:
        if check == "input":
            _call_model(reaction, activation, 1)
        else:
            reaction.emit(complete_step(activation.id, output=value))
        return
    guardrail = RunGuardrail.model_validate({"check": check, "index": index})
    effects = agent.approvals(skill)
    suppressed = suppression(reaction, reaction.program.effects(skill.manifest), effects)
    if suppressed is not None:
        # A guardrail that cannot run is never skipped (H-ROLL-12).
        _fail(reaction, activation, suppressed)
        return
    if effects:
        reaction.emit(
            request_guardrail_approval(
                activation.id,
                guardrail=guardrail,
                skill=skill.pin,
                effects=effects,
                arguments=value,
            )
        )
        return
    _call_guardrail(reaction, activation, guardrail, skill.pin, value)


def _call_guardrail(
    reaction: Reaction,
    activation: Activation,
    guardrail: RunGuardrail,
    skill: RunPin,
    value: JsonValue,
) -> None:
    name = guardrail_call(guardrail.check, guardrail.index)
    key = call_key(reaction.state.run, activation.id, name)
    reaction.emit(
        call_guardrail(activation.id, guardrail=guardrail, skill=skill, value=value, key=key)
    )


def _judged(
    reaction: Reaction, activation: Activation, event: EventAgentGuardrailCompleted
) -> None:
    """Go on after a verdict that passes, or fail the step (``I-AGENT-15``)."""
    guardrail, verdict = event.guardrail, event.verdict
    # The engine records only a verdict of the verdict type (E-HIST-8).
    assert isinstance(verdict, dict)  # noqa: S101 - see above
    if verdict["pass"] is True:
        request = activation.calls[call_name(event)].request
        # A verdict is effective only for a guardrail that was requested.
        assert isinstance(request, EventAgentGuardrailRequested)  # noqa: S101 - see above
        _check(reaction, activation, guardrail.check, guardrail.index + 1, request.value)
        return
    payload: JsonObject = {"guardrail": model_json(guardrail)}
    error: JsonObject = {"type": "guardrail-failed", "payload": payload}
    if "reason" in verdict:
        payload["reason"] = verdict["reason"]
        message = fit(str(verdict["reason"]), MESSAGE_BOUND)
        if isinstance(message, str):
            error["message"] = message
    _fail(reaction, activation, RunError.model_validate(error))


def _granted(reaction: Reaction, activation: Activation, event: EventAgentApprovalGranted) -> None:
    """Make the call that was approved, as the approval showed it (``I-AGENT-7``)."""
    request = activation.calls[call_name(event)].request
    # A decision is effective only for an approval that was requested.
    assert isinstance(request, EventAgentApprovalRequested)  # noqa: S101 - see above
    if request.guardrail is not None:
        _call_guardrail(reaction, activation, request.guardrail, request.skill, request.arguments)
        return
    # An approval that is not about a guardrail has a turn and an index.
    assert request.turn is not None  # noqa: S101 - see above
    assert request.index is not None  # noqa: S101 - see above
    place = (request.turn, request.index)
    _call_tool(reaction, activation, place, request.skill, request.arguments)


def _denied(reaction: Reaction, activation: Activation, event: EventAgentApprovalDenied) -> None:
    """Fail the step for a guardrail that may not run; a tool call is resolved (``I-AGENT-8``)."""
    if event.turn is not None:
        _go_on(reaction, activation, event.turn)
        return
    error = core_error("approval-denied")
    if event.reason is not None:
        # The reason of the event is within the bounds of a message.
        error = RunError(type="approval-denied", message=event.reason)
    _fail(reaction, activation, error)


class AgentStep(StepKind):
    """The rules of ``agent``.

    A timeout cancels the timer of a retry (``I-AGENT-10``), as the default of ``timed_out`` does.
    """

    name = "agent"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Call the first input guardrail, or begin the first turn (``I-AGENT-1``)."""
        prepared = prepare(reaction, entry)
        if prepared is None:
            return
        agent = Agent(reaction.program, prepared.manifest)
        first = agent.guardrail("input", 0)
        if first is not None:
            effects = reaction.program.effects(first.manifest)
            suppressed = suppression(reaction, effects, agent.approvals(first))
            if suppressed is not None:
                # The entry fails the step, and starts no timer (H-ROLL-12, I-ENTER-3).
                fail_at_entry(reaction, entry, suppressed, uses=prepared.uses, input=prepared.input)
                return
        else:
            refusal = agent.refusal(1, {})
            if refusal is not None:
                # An entry that fails the step starts no timer (I-ENTER-3).
                fail_at_entry(reaction, entry, refusal, uses=prepared.uses, input=prepared.input)
                return
        begin(reaction, entry, uses=prepared.uses, input=prepared.input)
        start_timeout(reaction, entry)
        activation = reaction.state.activations[entry.activation]
        _check(reaction, activation, "input", 0, prepared.input)

    def timer_fired(self, reaction: Reaction, activation: Activation, timer: TimerName) -> None:
        """Make the attempt of a model call whose delay has passed (``I-AGENT-6``)."""
        # The only timers of its own are those of model calls, with the turn and the attempt.
        assert timer.turn is not None  # noqa: S101 - see above
        assert timer.number is not None  # noqa: S101 - see above
        _call_model(reaction, activation, timer.turn, timer.number)

    def received(self, reaction: Reaction, activation: Activation, event: Event) -> None:
        """Go on with the result of a call, or with the decision on an approval."""
        match event:
            case EventAgentModelCallCompleted():
                _answered(reaction, activation, event)
            case EventAgentModelCallFailed():
                _model_failed(reaction, activation, event, event.error)
            case EventAgentToolCallCompleted() | EventAgentToolCallFailed():
                _go_on(reaction, activation, event.turn)
            case EventAgentApprovalGranted():
                _granted(reaction, activation, event)
            case EventAgentApprovalDenied():
                _denied(reaction, activation, event)
            case EventAgentGuardrailCompleted():
                _judged(reaction, activation, event)
            case _:
                # No other external event about an agent step triggers a rule. A guardrail is not
                # retried (I-AGENT-16).
                assert isinstance(event, EventAgentGuardrailFailed)  # noqa: S101 - see above
                _fail(reaction, activation, event.error)
