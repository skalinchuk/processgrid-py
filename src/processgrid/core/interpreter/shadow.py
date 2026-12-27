"""Shadow runs: which effects are kept and which suppressed, and the error of a suppressed call.

An effect is **kept** in a shadow run when its action, the part of its name after the last ``.``,
is ``read``, or when it is ``model.invoke``; every other effect is **suppressed**, and so is
everything that asks a person (``H-ROLL-12``). Where the rules of a live run would deliver an
invocation of a skill that declares a suppressed effect, create a task or request an approval, the
interpreter emits instead the error ``effect-suppressed`` with, in ``payload.effects``, the
suppressed effects the skill declares in code-point order, or the effects an approval would be
asked for; the error of a human step has no payload.
"""

from collections.abc import Iterable
from typing import TYPE_CHECKING

from processgrid.core.interpreter.events import RunError, shadow_of
from processgrid.core.interpreter.reaction import Reaction

if TYPE_CHECKING:
    from processgrid.core._json import JsonValue

EFFECT_SUPPRESSED = "effect-suppressed"
"""The type of the error of a call that a shadow run suppresses."""

KEPT = frozenset({"model.invoke"})
"""The effects kept in a shadow run besides those whose action is ``read``."""

READ = "read"
"""The action of an effect that only reads."""

ASKED_NO_ONE = RunError(type=EFFECT_SUPPRESSED)
"""The error of a human step in a shadow run, which asks no person."""


def is_kept(effect: str) -> bool:
    """Whether a shadow run keeps ``effect``: it reads, or it calls a model."""
    return effect in KEPT or effect.rpartition(".")[2] == READ


def in_shadow(reaction: Reaction) -> bool:
    """Whether the run of ``reaction`` is a shadow run: its ``run.started`` has ``shadow``."""
    return shadow_of(reaction.state.started) is not None


def suppression(
    reaction: Reaction, effects: Iterable[str], approvals: Iterable[str] = ()
) -> RunError | None:
    """Return the error of a call that the run suppresses, ``None`` when it may be made.

    ``effects`` are those the skill declares; ``approvals`` those the policy would ask a person to
    approve, for a call that would need an approval. A live run suppresses nothing.
    """
    if not in_shadow(reaction):
        return None
    suppressed = sorted(effect for effect in effects if not is_kept(effect))
    named = suppressed or sorted(approvals)
    if not named:
        return None
    listed: list[JsonValue] = list(named)
    return RunError(type=EFFECT_SUPPRESSED, payload={"effects": listed})
