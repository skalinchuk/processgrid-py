"""The ``skill`` step: it invokes a skill and completes with its output (``I-SKILL``).

Everything after the entry is shared with other kinds: the result of an attempt (``I-SKILL-3``) is
handled in ``processgrid.core.interpreter.routing``, a later attempt (``I-SKILL-5``), which its
``schedule-step`` delivers, in ``retry``, and the timeout (``I-SKILL-4``) in ``timeouts``.
"""

from processgrid.core.interpreter.entry import begin, fail_at_entry, prepare, start_timeout
from processgrid.core.interpreter.identifiers import step_key
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry, StepKind
from processgrid.core.interpreter.shadow import suppression


class Skill(StepKind):
    """The rules of ``skill``."""

    name = "skill"

    def enter(self, reaction: Reaction, entry: Entry) -> None:
        """Deliver the invocation with the input and the idempotency key (``I-SKILL-1``).

        In a shadow run, a skill that declares a suppressed effect is not invoked (``H-ROLL-12``).
        """
        prepared = prepare(reaction, entry)
        if prepared is None:
            return
        effects = reaction.program.effects(prepared.manifest)
        suppressed = suppression(reaction, effects)
        if suppressed is not None:
            # Nothing is delivered and no timer is started (H-ROLL-12).
            fail_at_entry(reaction, entry, suppressed, uses=prepared.uses, input=prepared.input)
            return
        key = step_key(reaction.state.run, entry.activation)
        begin(reaction, entry, uses=prepared.uses, input=prepared.input, key=key)
        start_timeout(reaction, entry)
