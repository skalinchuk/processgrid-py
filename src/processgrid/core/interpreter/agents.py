"""What an agent step reads of its agent: its tools, its policy and what they allow (``I-AGENT``).

The step itself is in ``processgrid.core.interpreter.steps.agent``. Nothing here emits a command.

**Approvals.** Whether a call needs one is ``Agent.approvals``, which names the effects that the
policy wants approved. They are the effects of the pinned skill alone: nothing that the model, the
input or the step gives has a part in it.
"""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter.errors import core_error
from processgrid.core.interpreter.events import (
    EventAgentApprovalDenied,
    EventAgentModelCallCompleted,
    RunError,
)
from processgrid.core.interpreter.identifiers import tool_call
from processgrid.core.interpreter.manifests import Callee, Program
from processgrid.core.interpreter.state import Call, approval_name
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.values import items, member, spec_of, text

type Calls = Mapping[str, Call]
"""The calls of an activation by name, as ``Activation.calls`` has them."""


def _number(value: JsonValue) -> int | Decimal:
    # A whole number in a manifest valid under its schema, also when it is written as 3.0.
    assert isinstance(value, int | Decimal)  # noqa: S101 - see above
    return value


def responses(calls: Calls) -> Iterable[EventAgentModelCallCompleted]:
    """Yield every effective response of the model, oldest first."""
    for call in calls.values():
        if isinstance(call.result, EventAgentModelCallCompleted):
            yield call.result


def _resolved(calls: Calls, name: str) -> bool:
    """Whether the tool call ``name`` is resolved (``I-AGENT-9``)."""
    made, approval = calls.get(name), calls.get(approval_name(name))
    if made is not None and made.result is not None:
        return True
    return approval is not None and isinstance(approval.result, EventAgentApprovalDenied)


def turn_resolved(calls: Calls, turn: int) -> bool:
    """Whether every tool call that the model asked for in ``turn`` is resolved."""
    asked = [
        len(response.tool_calls)
        for response in responses(calls)
        # An earlier attempt of the turn may have given an output that was not valid.
        if response.turn == turn and response.tool_calls is not None
    ]
    return all(_resolved(calls, tool_call(turn, index)) for index in range(sum(asked)))


@dataclass(frozen=True, slots=True)
class Agent:
    """A pinned agent, in the program of the run."""

    program: Program
    manifest: Manifest

    @property
    def policy(self) -> JsonObject:
        """The policy of the agent."""
        return member(spec_of(self.manifest), "policy")

    def tool(self, name: str) -> Callee | None:
        """Return the skill that the model calls ``name``, ``None`` when it may call none such."""
        for index in range(len(items(spec_of(self.manifest), "skills"))):
            found = self.program.resolve(self.manifest, f"/spec/skills/{index}")
            if found.pin.name == name:
                return found
        return None

    def guardrail(self, check: str, index: int) -> Callee | None:
        """Return the skill of the guardrail (``check``, ``index``), ``None`` when there is none."""
        guardrails = items(self.policy, "guardrails")
        places = [at for at, each in enumerate(guardrails) if text(each, "check") == check]
        if index >= len(places):
            return None
        pointer = f"/spec/policy/guardrails/{places[index]}/uses"
        return self.program.resolve(self.manifest, pointer)

    def approvals(self, skill: Callee) -> list[str]:
        """Return the effects of ``skill`` that need an approval, in code-point order."""
        named = {text(each, "effect") for each in items(self.policy, "approvals")}
        return sorted(self.program.effects(skill.manifest) & named)

    def is_last(self, turn: int) -> bool:
        """Whether the policy allows no turn after ``turn``."""
        return turn >= _number(self.policy["maxTurns"])

    def refusal(self, turn: int, calls: Calls) -> RunError | None:
        """Return why the policy does not allow a model call of ``turn`` now (``I-AGENT-13``)."""
        if turn > _number(self.policy["maxTurns"]):
            return core_error("max-turns-exceeded")
        budget, usage = member(self.policy, "budget"), [each.usage for each in responses(calls)]
        if "tokens" in budget:
            tokens = sum(each.input_tokens + each.output_tokens for each in usage)
            if tokens >= _number(budget["tokens"]):
                return core_error("budget-exceeded")
        if "cost" in budget:
            # The engine accounts every cost in the currency of the budget.
            cost = sum(each.cost.amount for each in usage if each.cost is not None)
            if cost >= _number(member(budget, "cost")["amount"]):
                return core_error("budget-exceeded")
        return None
