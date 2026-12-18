"""Laws of the interpreter on generated runs (``interpreter.md``, ``events.md``).

Each example is a run of a drawn process of every kind of step, nested, that a random engine plays
to its end (``interpreter_runs``): with failures, timeouts, cancellations, and answers that come
late or twice. While it is played, every event and every command is checked against its schema,
and the history against the ``Ledger`` (``interpreter_ledger``), which knows the order rules and
nothing of the interpreter. So a run that was played at all

- has a history that breaks no order rule, with events and commands that are valid;
- ended, once everything that it asked for was answered, with nothing after its final event;
- left no timer running for an activation that ended;
- counted every branch and every item once at its join, as it had ended when the join was decided;
- made no call of a tool or a guardrail whose skill has an effect that the policy wants approved
  without an approval that was granted for exactly that skill and those arguments.

The other laws are about the same runs: deciding is deterministic, also in a process that orders
sets differently, and the state of a run is the fold of its history.
"""

import json
import os
import random
import subprocess
import sys
from collections import Counter
from collections.abc import Iterator
from pathlib import Path
from unittest.mock import patch

import pytest
from hypothesis import given
from hypothesis import strategies as st
from tests.property.interpreter_ledger import FINAL, text
from tests.property.interpreter_runs import (
    Engine,
    Played,
    decided,
    play,
    recorded_json,
)
from tests.property.interpreter_worlds import draw_world
from tests.unit.interpreter.runs import SCHEMAS

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter import command_json, read_history
from processgrid.core.interpreter.commands import EVENT_OF
from processgrid.core.interpreter.events import (
    Event,
    EventRunStarted,
    RunError,
    event_json,
    is_external,
)
from processgrid.core.interpreter.manifests import Program
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Kinds
from processgrid.core.interpreter.start import initial_state
from processgrid.core.interpreter.state import Activation, Call, Scope, State
from processgrid.core.validator import World, validate

ROOT = Path(__file__).resolve().parents[2]
DECIDE = sys.modules["processgrid.core.interpreter.decide"]
"""The module, whose name the function ``decide`` takes in the package."""

choices = st.randoms(use_true_random=False)
"""What makes every choice of a process and of its run, drawn and shrunk by Hypothesis."""


# --- The runs ------------------------------------------------------------------------------------


@given(choices)
def test_a_drawn_process_passes_static_validation(choose: random.Random) -> None:
    """The laws hold for valid manifests alone (``I-DECIDE-6``); this is a law of the drawing."""
    manifests = draw_world(choose).manifests
    given: JsonObject = {
        "manifests": {f"lab/m{index}.yaml": each for index, each in enumerate(manifests)}
    }
    found = validate(World.from_case(given), SCHEMAS)
    assert [each for each in found if each.severity == "error"] == []


def _late(run: Played) -> Iterator[str]:
    """Yield the type of every event from outside that came after what it is about had ended."""
    ended: set[str] = set()
    for event in run.history:
        kind, about = text(event, "type"), str(event.get("activation"))
        if "cause" not in event and about in ended:
            yield kind
        if kind in {"step.completed", "step.cancelled"}:
            ended.add(about)


def test_the_runs_reach_every_event_and_every_situation() -> None:
    """The same runs each time, so that a law is never kept because nothing happens in a run."""
    recorded: Counter[str] = Counter()
    late: Counter[str] = Counter()
    deepest = again = waiting = 0
    for seed in range(150):
        run = play(random.Random(seed))  # noqa: S311 - the same runs each time
        recorded.update(text(event, "type") for event in run.history)
        late.update(_late(run))
        for event in run.history:
            activation = str(event.get("activation", ""))
            deepest = max(deepest, activation.count("/"))
            again += event["type"] == "step.scheduled" and not activation.endswith("#1")
            waiting += event["type"] == "step.scheduled" and event["attempt"] != 1
    types = {name.removeprefix("schemas/") for name in EVENT_OF.values()}
    assert types - recorded.keys() == set()
    assert len(late) >= 3
    assert (deepest, again > 0, waiting > 0) == (3, True, True)


# --- Deciding is a function ----------------------------------------------------------------------


class Other:
    """Another process that decides on the same runs, with another order of its sets."""

    def __init__(self) -> None:
        seed = "2" if os.environ.get("PYTHONHASHSEED") == "1" else "1"
        path = os.pathsep.join([str(ROOT), *sys.path])
        self._process = subprocess.Popen(
            [sys.executable, "-m", "tests.property.interpreter_runs"],
            cwd=ROOT,
            env={**os.environ, "PYTHONHASHSEED": seed, "PYTHONPATH": path},
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
        )

    def reactions(self, run: Played) -> JsonValue:
        """Return the commands that follow each event from outside, as the other decides them."""
        assert self._process.stdin is not None
        assert self._process.stdout is not None
        given: JsonObject = {"manifests": [*run.world.manifests], "history": [*run.history]}
        self._process.stdin.write(json.dumps(given) + "\n")
        self._process.stdin.flush()
        found: JsonValue = json.loads(self._process.stdout.readline())
        return found

    def close(self) -> None:
        self._process.communicate()


@pytest.fixture(scope="module")
def other() -> Iterator[Other]:
    process = Other()
    yield process
    process.close()


def replays(run: Played) -> None:
    """Check that deciding after each event and appending gives the history again.

    The run decided on events that it held all along; the replay reads them again from their JSON
    text. The other process reads the manifests again too.
    """
    manifests, events = run.manifests, read_history(json.loads(json.dumps(run.history)))
    replayed: list[JsonObject] = []
    found: list[list[JsonObject]] = []
    for event, known in zip(events, run.history, strict=True):
        if is_external(event):
            replayed.append(known)
            commands = decided(manifests, events[: event.sequence])
            found.append([command_json(command) for command in commands])
            replayed += [recorded_json(c, event.sequence + n) for n, c in enumerate(commands, 1)]
    assert replayed == run.history
    assert found == run.reactions


# --- The state is a fold -------------------------------------------------------------------------


def _call(call: Call) -> JsonValue:
    return [None if each is None else _event(each) for each in (call.request, call.result)]


def _event(event: Event) -> JsonObject:
    """Return an event without what the engine fills in, which no rule reads (``I-DECIDE-3``)."""
    return {n: item for n, item in event_json(event).items() if n not in {"time", "fireAt"}}


def _activation(found: Activation) -> JsonObject:
    child = found.child
    return {
        "step": found.step.id,
        "scope": found.scope.id,
        "scheduled": _event(found.scheduled),
        "attempt": found.attempt,
        "status": found.status,
        "delivered": found.delivered,
        "attempt failed": found.attempt_failed,
        "timed out": found.timed_out,
        "timers": [*found.timers],
        "task open": found.task_open,
        "child": None if child is None else [child.run, child.attempt, child.running],
        "items": [*found.items],
        "branches": [*found.branches],
        "scopes": [scope.id for scope in found.scopes],
        "calls": [[name, _call(call)] for name, call in found.calls.items()],
    }


def _scope(found: Scope) -> JsonObject:
    return {
        "holder": None if found.holder is None else found.holder.id,
        "place": [found.index, found.branch],
        "status": found.status,
        "output": [] if found.output is ABSENT else [found.output],
        "visits": dict[str, JsonValue](found.visits),
        "current": None if found.current is None else found.current.id,
        "results": dict[str, JsonValue](found.results),
    }


def told(state: State) -> JsonObject:
    """Return everything that a rule can read of ``state`` as data, orders included."""
    return {
        "value": [] if state.value is ABSENT else [state.value],
        "ended": state.ended,
        "next child": state.next_child,
        "signals": [_event(signal) for signal in state.signals],
        "consumed": list[JsonValue](sorted(state.consumed)),
        "activations": [[name, _activation(a)] for name, a in state.activations.items()],
        "scopes": [[name, _scope(scope)] for name, scope in state.scopes.items()],
    }


def folded(run: Played, length: int) -> State | None:
    """Return the state folded from the first events of the history.

    Every reaction has ended there. ``None`` when the run has no initial state.
    """
    first, *rest = run.events[:length]
    assert isinstance(first, EventRunStarted)
    program = run.manifests.program(first)
    value = initial_state(program, first)
    if isinstance(value, RunError):
        return None
    state = State(first, program.steps, value)
    for event in rest:
        state.apply(event)
    if not state.ended:
        state.react_to(length)
    return state


def played(choose: random.Random) -> Played:
    """Play a run, and compare the state after each reaction, as the rules left it, with the fold.

    The state is that of the history that the reaction recorded.
    """
    kept: list[State] = []

    class Kept(Reaction):
        def __init__(self, program: Program, kinds: Kinds, state: State, trigger: Event) -> None:
            super().__init__(program, kinds, state, trigger)
            kept.append(state)

    world = draw_world(choose)
    engine = Engine(choose, world)
    compared = 0
    with patch.object(DECIDE, "Reaction", Kept):
        while engine.step():
            # A stale event has no reaction, and leaves the state as it was.
            if len(kept) > compared:
                compared = len(kept)
                at = folded(engine.run, len(engine.run.history))
                assert at is None or told(kept[-1]) == told(at)
    assert compared > 0
    return engine.run


# --- The laws ------------------------------------------------------------------------------------


@given(choose=choices)
def test_a_run_keeps_its_laws_i_decide_2(other: Other, choose: random.Random) -> None:
    """One run is played for all the laws, since playing it is most of the work."""
    run = played(choose)
    assert text(run.history[-1], "type") in FINAL
    replays(run)
    assert other.reactions(run) == run.reactions
    # An event that a command recorded has been reacted to already (I-REACT-1).
    length = choose.randint(1, len(run.events))
    assert is_external(run.events[length - 1]) or decided(run.manifests, run.events[:length]) == ()
