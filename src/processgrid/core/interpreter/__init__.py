"""The interpreter: the pure function ``decide(manifests, history) -> commands``.

``decide`` reads the manifests pinned for a run and the run's history, and returns the commands the
specification's ``semantics/interpreter.md`` says the interpreter emits, or ``Unbuilt`` when the
answer needs a step kind that has no module. Nothing else takes part: no clock, no randomness, no
I/O, and the ``time`` of no event.

How the package is laid out, from the data up:

- ``identifiers``: the identifiers of activations, scope instances, timers, keys and child runs.
- ``events`` and ``commands``: the typed values of the history and of the decisions, and the event
  that each command records.
- ``manifests``: the pinned manifests, and every reference of them resolved through the pins.
- ``policy``: what the retry and ``onError`` of a step say of a failure.
- ``state``: the state of a run as a fold over its events.
- ``errors``: the errors the interpreter creates, and typed failures.
- ``values``: the values of the scopes, and the evaluation of what a step writes.
- ``reaction``: the queue of one call, and how a command is emitted.
- ``suspension``: cancellation.
- ``entry`` and ``start``: entering a step, and the start of a run.
- ``routing``, ``retry``, ``timeouts`` and ``final``: what follows the end of a step, a failed
  attempt, a timer, and the end of a scope instance and of the run.
- ``registry``: the interface of a step kind (``StepKind``) and how the kinds are found.
- ``steps``: one module for each step kind.
- ``decide``: the function itself, and which rules an event triggers.

A step kind is written against ``registry.StepKind``; its documentation says what a kind does
itself and which rules are applied for it.
"""

from processgrid.core.interpreter.commands import Command, command_json
from processgrid.core.interpreter.decide import decide
from processgrid.core.interpreter.events import Event, read_history
from processgrid.core.interpreter.manifests import (
    Manifests,
    PinnedManifest,
    UnusableManifestError,
)
from processgrid.core.interpreter.registry import Kinds, StepKind, Unbuilt, discover

__all__ = [
    "Command",
    "Event",
    "Kinds",
    "Manifests",
    "PinnedManifest",
    "StepKind",
    "Unbuilt",
    "UnusableManifestError",
    "command_json",
    "decide",
    "discover",
    "read_history",
]
