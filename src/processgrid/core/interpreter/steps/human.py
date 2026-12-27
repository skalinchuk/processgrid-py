"""The ``human`` step: a task for people, and what happens when no answer comes (``I-HUMAN``).

Who may claim, delegate and answer the task is for the engine to check. The timeout of the step is
that of its task, whose timers are ``deadline-0`` and, once it was escalated, ``deadline-1``.
"""

import re

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.commands import (
    complete_step,
    create_human_task,
    escalate_human_task,
    fail_step,
    mark_human_task_overdue,
    start_timer,
    time_out_human_task,
)
from processgrid.core.interpreter.entry import begin, fail_at_entry
from processgrid.core.interpreter.errors import core_error, expression_error
from processgrid.core.interpreter.events import Event, EventHumanTaskAnswered, RunError
from processgrid.core.interpreter.identifiers import DUE, TimerName, deadline_timer, due_timer
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.shadow import ASKED_NO_ONE, in_shadow
from processgrid.core.interpreter.state import Activation, Scope
from processgrid.core.interpreter.values import EvaluationError, evaluate, evaluate_text
from processgrid.core.validator.graphs import Step
from processgrid.core.validator.rules.processes import milliseconds
from processgrid.core.validator.values import member

TITLE_BOUND = 4096
"""The longest title of a task, in code points (``I-DECIDE-8``)."""

INSTRUCTIONS_BOUND = 16384
"""The longest instructions of a task, in code points."""

PRINCIPAL_BOUND = 255
"""The most characters of a principal, its prefix included (``E-ID-9``)."""

_PRINCIPAL = re.compile(r"(?:user|group):[A-Za-z0-9][A-Za-z0-9._@+-]*")


def is_principal(value: str) -> bool:
    """Whether ``value`` names a user or a group (``E-ID-9``)."""
    return len(value) <= PRINCIPAL_BOUND and _PRINCIPAL.fullmatch(value) is not None


def _assignees(
    reaction: Reaction, step: Step, scope: Scope, *path: str
) -> tuple[str, ...] | RunError:
    """Return the assignees at ``path``, each once where it is first, or why there are none."""
    found = evaluate(reaction.program, reaction.state, step, scope, *path)
    if isinstance(found, EvaluationError):
        return expression_error(found)
    # The schema of the step requires a list.
    assert isinstance(found, list)  # noqa: S101 - see above
    names = tuple(dict.fromkeys(map(str, found)))
    return names if all(map(is_principal, names)) else core_error("input-invalid")


class Human(StepKind):
    """The rules of ``human``."""

    name = "human"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Create the task and start its timers, or fail the step (``I-HUMAN-1``).

        A shadow run creates no task: the step fails with ``effect-suppressed`` (``H-ROLL-12``).
        """
        program, state, step, scope = reaction.program, reaction.state, entry.step, entry.scope
        title = evaluate_text(program, state, step, scope, "title", bound=TITLE_BOUND)
        if isinstance(title, EvaluationError):
            fail_at_entry(reaction, entry, expression_error(title))
            return
        instructions = evaluate_text(
            program, state, step, scope, "instructions", bound=INSTRUCTIONS_BOUND
        )
        if isinstance(instructions, EvaluationError):
            fail_at_entry(reaction, entry, expression_error(instructions))
            return
        # An assignee that cannot be evaluated gives its error also when the title is empty.
        assignees = _assignees(reaction, step, scope, "assignees")
        if isinstance(assignees, RunError):
            fail_at_entry(reaction, entry, assignees)
            return
        if title is ABSENT:
            fail_at_entry(reaction, entry, core_error("input-invalid"))
            return
        if in_shadow(reaction):
            # A shadow run asks no person: no task, and no timer (H-ROLL-12).
            fail_at_entry(reaction, entry, ASKED_NO_ONE)
            return
        begin(reaction, entry)
        activation = entry.activation
        reaction.emit(
            create_human_task(
                activation, title=title, instructions=instructions, assignees=assignees
            )
        )
        timers = (("dueIn", due_timer(activation)), ("timeout", deadline_timer(activation, 0)))
        for name, timer in timers:
            if name in step.value:
                reaction.emit(start_timer(timer, duration=milliseconds(str(step.value[name]))))

    def received(self, reaction: Reaction, activation: Activation, event: Event) -> None:
        """Complete with the answer of the task (``I-HUMAN-2``)."""
        # No other external event about a human step triggers a rule (I-HUMAN-4).
        assert isinstance(event, EventHumanTaskAnswered)  # noqa: S101 - see above
        reaction.emit(complete_step(activation.id, output=event.answer))

    def timer_fired(self, reaction: Reaction, activation: Activation, timer: TimerName) -> None:
        """Mark the task overdue (``I-HUMAN-7``), or apply ``onTimeout`` (``I-HUMAN-3``).

        The task is open: an activation whose task was closed has ended, and its timers with it.
        """
        if timer.purpose == DUE:
            reaction.emit(mark_human_task_overdue(activation.id))
            return
        level = timer.number
        # The timer of a deadline has its level.
        assert level is not None  # noqa: S101 - see above
        step, scope = activation.step, activation.scope
        policy = member(step.value, "onTimeout")
        # After its escalation a task is not escalated again.
        action = policy.get("action") if level == 0 else None
        end = fail_step(activation.id, core_error("timeout"))
        if action == "escalate":
            assignees = _assignees(reaction, step, scope, "onTimeout", "assignees")
            if not isinstance(assignees, RunError):
                self._escalate(reaction, activation, assignees, str(policy["timeout"]))
                return
            end = fail_step(activation.id, assignees)
        elif action == "complete":
            answer = evaluate(reaction.program, reaction.state, step, scope, "onTimeout", "answer")
            end = (
                fail_step(activation.id, expression_error(answer))
                if isinstance(answer, EvaluationError)
                else complete_step(activation.id, output=answer)
            )
        reaction.emit(time_out_human_task(activation.id, level=level))
        reaction.emit(end)

    @staticmethod
    def _escalate(
        reaction: Reaction, activation: Activation, assignees: tuple[str, ...], timeout: str
    ) -> None:
        reaction.emit(escalate_human_task(activation.id, level=1, assignees=assignees))
        timer = deadline_timer(activation.id, 1)
        reaction.emit(start_timer(timer, duration=milliseconds(timeout)))
