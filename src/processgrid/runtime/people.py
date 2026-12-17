"""What people are asked for, and who may do what with it (``E-HIST-9``)."""

from collections.abc import Iterable, Mapping
from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.interpreter.events import EventAgentApprovalRequested
from processgrid.core.interpreter.identifiers import guardrail_call, tool_call
from processgrid.runtime.ledger import OpenTask


class TaskError(Exception):
    """What a person asked for is refused, and nothing was recorded; the message says why."""


@dataclass(frozen=True, slots=True)
class Task:
    """An open task of a human step."""

    run: str
    """The run that waits for it: the one that was started, or one that it started."""
    id: str
    """The identifier of the task in its run: the activation of the step."""
    step: str
    """The step that created it."""
    title: str
    instructions: str | None
    form: JsonValue
    """The type of the answer, a JSON Schema without references to files."""
    assignees: tuple[str, ...]
    claimant: str | None = None


@dataclass(frozen=True, slots=True)
class Approval:
    """A call of an agent that waits for a person to approve it."""

    run: str
    id: str
    """The identifier of the approval in its run: the activation of the step and the call."""
    skill: str
    effects: tuple[str, ...]
    arguments: JsonValue


def approval_id(event: EventAgentApprovalRequested) -> str:
    """Return the identifier of the approval that ``event`` asks for."""
    if event.guardrail is not None:
        call = guardrail_call(event.guardrail.check, event.guardrail.index)
    else:
        # An approval that is not about a guardrail has a turn and an index.
        assert event.turn is not None  # noqa: S101 - valid under the schema
        assert event.index is not None  # noqa: S101 - valid under the schema
        call = tool_call(event.turn, event.index)
    return f"{event.activation}/{call}"


@dataclass(frozen=True, slots=True)
class People:
    """The principals of an environment, and the groups that its host puts each user in."""

    existing: frozenset[str] | None
    """The principals that exist, ``None`` when the environment does not list them."""
    groups: Mapping[str, Iterable[str]]

    def check_exists(self, principal: str) -> None:
        """Refuse a ``principal`` that does not exist in the environment."""
        if self.existing is not None and principal not in self.existing:
            raise TaskError(f"'{principal}' does not exist in the environment")

    def _is_assignee(self, by: str, task: OpenTask) -> bool:
        own = {by, *self.groups.get(by, ())}
        return any(
            assignee in own and (self.existing is None or assignee in self.existing)
            for assignee in task.assignees
        )

    def check_claim(self, by: str, task: OpenTask) -> None:
        """Refuse a claim of a claimed task, and one by somebody who is not an assignee."""
        self.check_exists(by)
        if task.claimant is not None:
            raise TaskError(f"the task is claimed by '{task.claimant}'")
        if not self._is_assignee(by, task):
            raise TaskError(f"'{by}' is not an assignee of the task")

    def check_delegate(self, by: str, to: str, task: OpenTask) -> None:
        """Refuse a delegation by anybody but the claimant, and one that is not to a user."""
        self.check_exists(by)
        self.check_exists(to)
        if task.claimant != by:
            raise TaskError(f"the task is not claimed by '{by}'")
        if not to.startswith("user:"):
            raise TaskError(f"a task is delegated to a user, not to '{to}'")

    def check_answer(self, by: str, task: OpenTask) -> None:
        """Refuse an answer by anybody but the claimant, or an assignee when there is none."""
        self.check_exists(by)
        if task.claimant is None:
            if not self._is_assignee(by, task):
                raise TaskError(f"'{by}' is not an assignee of the task")
        elif task.claimant != by:
            raise TaskError(f"the task is claimed by '{task.claimant}'")
