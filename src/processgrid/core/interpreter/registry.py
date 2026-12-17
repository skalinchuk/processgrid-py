"""The interface of a step kind, and the registry that finds the kinds.

**A step kind** is a class derived from ``StepKind`` in a module of
``processgrid.core.interpreter.steps``, found because it is there (``discover``): no other file is
edited. Its methods are the rules of its chapter. Each is given the ``Reaction`` of the call, reads
``reaction.state`` and emits commands with ``reaction.emit``; it returns nothing, keeps nothing and
changes no object it is given. A kind has no state of its own: what it needs to remember is in the
history. The kind of a step that only waits for a length of time, for example::

    class Pause(StepKind):
        name = "wait"

        def enter(self, reaction: Reaction, entry: Entry) -> None:
            begin(reaction, entry)
            start_timeout(reaction, entry)
            reaction.emit(start_timer(wait_timer(entry.activation), duration=1000))

        def timer_fired(self, reaction: Reaction, activation: Activation, timer: TimerName) -> None:
            reaction.emit(complete_step(activation.id, output={}))

**What a method calls**, each documented where it is defined:

- ``entry.begin``, ``entry.prepare``, ``entry.start_timeout`` and ``entry.fail_at_entry`` for the
  entry of a step, and ``entry.enter`` for the first step of an item or a branch;
- ``values.evaluate`` for what the step writes, in the scope instance of its activation;
- ``errors.core_error``, ``errors.expression_error`` and ``errors.typed_failure`` for an error;
- ``commands`` for the command to emit, and ``identifiers`` for the names in it;
- ``program.callee`` and ``program.resolve`` for what a reference is pinned to, and
  ``program.admits_input``, ``admits_output``, ``admits_state`` and ``admits_at`` for a value
  against a type, where ``program`` is ``reaction.program``;
- ``suspension.cancel_within`` for the active activations in the scope instances it holds, and
  ``reaction.cancel_timers`` for its running timers;
- ``policy.admits_retry`` and ``retry.delay`` for the model calls of an agent.

**A step that holds scope instances** joins them from ``activation.scopes``. An item or a branch has
the status ``completed`` or ``failed`` from the reaction to the event that ends it, which is the
call of ``scope_completed`` or ``scope_failed``; one whose end is still in the queue is ``active``.
A join counts every one that neither completed nor failed as cancelled, also one that was never
entered. When the step ends, the state cancels those that still run, and none of them is heard of
again; their active activations are for the kind to cancel before that, with ``cancel_within``.

**An entry that completes or fails the step at once** starts no timer: after ``begin`` it emits
``complete_step``, or it is ``fail_at_entry``; ``start_timeout`` is for the other entries.

**What a method must not do**, because the shared rules do it for every kind, in reaction to the
commands the kind emits:

- route a completion, or cancel the timers of an activation that it completes or fails
  (``routing``);
- handle a failure: decide on a retry, schedule one or go to ``onError`` (``state``, ``routing``,
  ``retry``). A kind emits ``fail-step`` and is done;
- emit the ``schedule-step`` of a later attempt (``retry``), or the ``fail-step`` of a timeout
  (``timeouts``);
- cancel itself: cancelling is the same for every kind, its task, child run and scope instances
  included (``suspension``), and so has no method here;
- end a scope instance or the run (``final``), or ask whether the scope instance of its activation
  still runs (``routing``);
- check whether an external event is effective (``state``), or compare an identifier with its
  bound or an entry with the loop limit (``reaction``).

**A kind without a module** gives no decision: ``decide`` returns ``Unbuilt``, which names it, and
none of the commands of the call.
"""

import importlib
import pkgutil
from abc import ABC, abstractmethod
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from types import ModuleType
from typing import TYPE_CHECKING, ClassVar

from processgrid.core.validator.graphs import Step

if TYPE_CHECKING:
    from processgrid.core.interpreter.events import Event, EventSignalReceived, RunError
    from processgrid.core.interpreter.identifiers import TimerName
    from processgrid.core.interpreter.reaction import Reaction
    from processgrid.core.interpreter.state import Activation, Scope


@dataclass(frozen=True, slots=True)
class Entry:
    """A step that is being entered: its new activation, and the scope instance it is in.

    The activation is not in the state before the kind emits its ``schedule-step``.
    """

    activation: str
    step: Step
    scope: "Scope"


@dataclass(frozen=True, slots=True)
class Unbuilt:
    """The answer to a call that needs what this engine does not have yet, named by ``what``."""

    what: str

    def describe(self) -> str:
        """Return the reason, as one clause."""
        return f"{self.what} is not implemented yet"


class UnbuiltError(Exception):
    """Ends a call that needs a step kind without a module; ``decide`` returns its ``unbuilt``."""

    def __init__(self, what: str) -> None:
        """Name what is missing."""
        super().__init__(what)
        self.unbuilt = Unbuilt(what)


class StepKind(ABC):
    """The rules of one kind of step (see the module).

    Only ``enter`` is required. The default of a method that reacts to something the kind never
    asked for is an error of the engine, ``NotImplementedError``, so that a rule a kind lacks is
    noticed and never taken for "emit nothing".
    """

    name: ClassVar[str]
    """The kind, as a step writes it."""

    @abstractmethod
    def enter(self, reaction: "Reaction", entry: Entry) -> None:
        """Emit the entry of the step; it begins with ``schedule-step`` (``I-ENTER-1``)."""

    def timed_out(self, reaction: "Reaction", activation: "Activation") -> None:
        """Emit what the kind does when the timeout of the step passes (``I-TIMEOUT-2``).

        The shared rule emits ``fail-step`` afterwards. By default the timers of the activation
        that still run are cancelled: the retry timer of an activation that waits for an attempt,
        the timer of a wait.
        """
        reaction.cancel_timers(activation)

    def retried(self, reaction: "Reaction", activation: "Activation") -> None:
        """Deliver a later attempt, after its ``schedule-step`` (``I-RETRY-4``).

        Called only when the ``schedule-step`` has no invocation, which delivers an attempt by
        itself. The attempt is ``activation.attempt``, its input ``activation.scheduled.input``.
        """
        raise self._lacks("a rule for a later attempt")

    def timer_fired(
        self, reaction: "Reaction", activation: "Activation", timer: "TimerName"
    ) -> None:
        """React to a timer of the kind's own: any but the step's timeout and its retries."""
        raise self._lacks(f"a rule for the timer {timer.purpose}")

    def received(self, reaction: "Reaction", activation: "Activation", event: "Event") -> None:
        """React to an effective external event about the activation.

        That is an answer of a task, a result of a call of an agent step or a decision on its
        approval, or the end of a child run; the state already holds it.
        """
        raise self._lacks(f"a rule for {event.type}")

    def signal_received(self, reaction: "Reaction", event: "EventSignalReceived") -> None:
        """React to a signal; called of ``wait``, while a wait step is active (``I-WAIT-6``)."""
        raise self._lacks(f"a rule for {event.type}")

    def state_changed(self, reaction: "Reaction") -> None:
        """React to a new state of the run; called of ``wait``, as above (``I-WAIT-8``)."""
        raise self._lacks("a rule for a change of the state")

    def scope_completed(
        self, reaction: "Reaction", activation: "Activation", scope: "Scope"
    ) -> None:
        """React to ``scope``, an item or a branch, that completed with ``scope.output``.

        Called only while the activation is active, as is ``scope_failed``.
        """
        raise self._lacks(f"a rule for the completion of {scope.id}")

    def scope_failed(
        self, reaction: "Reaction", activation: "Activation", scope: "Scope", error: "RunError"
    ) -> None:
        """React to ``scope``, an item or a branch, that failed with ``error``."""
        raise self._lacks(f"a rule for the failure of {scope.id}")

    def _lacks(self, what: str) -> NotImplementedError:
        return NotImplementedError(f"the step kind '{self.name}' has no {what}")


class Kinds:
    """The step kinds by name."""

    def __init__(self, kinds: Iterable[StepKind]) -> None:
        """Register ``kinds``; two of one name are refused with ``ValueError``."""
        self._kinds: dict[str, StepKind] = {}
        for kind in kinds:
            if kind.name in self._kinds:
                raise ValueError(f"two modules define the step kind '{kind.name}'")
            self._kinds[kind.name] = kind

    @property
    def names(self) -> tuple[str, ...]:
        """The names of the kinds, in order."""
        return tuple(sorted(self._kinds))

    def of(self, name: str) -> StepKind:
        """Return the kind ``name``; ``UnbuiltError`` when no module defines it."""
        found = self._kinds.get(name)
        if found is None:
            raise UnbuiltError(f"the step kind '{name}'")
        return found

    def replacing(self, *kinds: StepKind) -> "Kinds":
        """Return the registry with ``kinds`` added, each in place of the one of its name."""
        merged: Mapping[str, StepKind] = {**self._kinds, **{kind.name: kind for kind in kinds}}
        return Kinds(merged.values())


def kinds_of(module: ModuleType) -> list[StepKind]:
    """Return the step kinds that ``module`` itself defines."""
    return [
        value()
        for value in vars(module).values()
        if isinstance(value, type)
        and issubclass(value, StepKind)
        and value.__module__ == module.__name__
    ]


def discover(package: str = "processgrid.core.interpreter.steps") -> Kinds:
    """Import every module of ``package`` and return the step kinds they define."""
    imported = importlib.import_module(package)
    found: list[StepKind] = []
    for module in pkgutil.iter_modules(imported.__path__, package + "."):
        found += kinds_of(importlib.import_module(module.name))
    return Kinds(found)
