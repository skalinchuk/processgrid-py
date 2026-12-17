"""The ``skill`` step: it invokes a skill and completes with its output (``I-SKILL``).

Everything after the entry is shared with other kinds: the result of an attempt (``I-SKILL-3``) is
handled in ``processgrid.core.interpreter.routing``, a later attempt (``I-SKILL-5``), which its
``schedule-step`` delivers, in ``retry``, and the timeout (``I-SKILL-4``) in ``timeouts``.
"""

from processgrid.core.interpreter.entry import begin, prepare, start_timeout
from processgrid.core.interpreter.identifiers import step_key
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind


class Skill(StepKind):
    """The rules of ``skill``."""

    name = "skill"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Deliver the invocation with the input and the idempotency key (``I-SKILL-1``)."""
        prepared = prepare(reaction, entry)
        if prepared is None:
            return
        key = step_key(reaction.state.run, entry.activation)
        begin(reaction, entry, uses=prepared.uses, input=prepared.input, key=key)
        start_timeout(reaction, entry)
