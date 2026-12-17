"""A random engine: it plays a run of a drawn process to its end, as the interpreter decides it.

``play(choose)`` draws a process (``interpreter_worlds``) and runs it. The engine appends an event
from outside, calls ``decide`` and applies the commands, again and again (``E-ORD-2``). For a while
it draws the events at random from all that the history allows (``E-HIST-7``): results, failures and
late answers about what has been given up, deliveries begun again, timers that fire early or late,
answers of people who claim and delegate, signals that nobody waits for, and the cancellation of the
run. Then it answers whatever is still asked, so that the run ends.

Every event and every command is checked against its schema, and every event by the ``Ledger`` of
the run, so a run that breaks a rule fails while it is played. An answer given a second time is
never recorded (``E-HIST-7``), but the interpreter is asked what it would do: nothing.

The module is also a program: it reads runs from its standard input, one JSON document a line,
and writes the commands of every reaction, so that another process can decide on the same runs.
"""

import json
import sys
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, field
from random import Random

from tests.property.interpreter_ledger import Ledger, Open, Topic, text
from tests.property.interpreter_worlds import EXITS_LOOP, GUARDRAILS, SIGNALS, World, draw_world
from tests.unit.interpreter.runs import PACKAGE, SCHEMAS, TIME, check, started

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import (
    Command,
    Event,
    Manifests,
    PinnedManifest,
    Unbuilt,
    command_json,
    decide,
    read_history,
)
from processgrid.core.interpreter.commands import recorded
from processgrid.core.interpreter.events import UNKNOWN, event_json, is_external, read_event

MOVES = 25
"""The most events that the engine draws at random before it answers what is asked."""
LONGEST = 400
"""The most answers that a run may need to end; a run of these processes needs far fewer."""
ERRORS = ("unavailable", "timeout", "execution-failed", "output-invalid", "lab/scale-broken")
RESULTS: dict[Topic, tuple[str, str]] = {
    "attempt": ("step.completed", "step.failed"),
    "model": ("agent.model-call-completed", "agent.model-call-failed"),
    "tool": ("agent.tool-call-completed", "agent.tool-call-failed"),
    "guardrail": ("agent.guardrail-completed", "agent.guardrail-failed"),
    "child": ("subprocess.completed", "subprocess.failed"),
}
"""The events that answer what was asked for: with its result, and with an error."""


@dataclass
class Played:
    """A run that was played to its end."""

    world: World
    manifests: Manifests
    history: list[JsonObject] = field(default_factory=list[JsonObject])
    events: list[Event] = field(default_factory=list[Event])
    """The same events as typed values, each read from its JSON data."""
    reactions: list[list[JsonObject]] = field(default_factory=list[list[JsonObject]])
    """The commands that followed each event from outside."""


def manifests_of(manifests: Iterable[JsonObject]) -> Manifests:
    return Manifests([PinnedManifest(PACKAGE, each) for each in manifests], SCHEMAS)


def decided(manifests: Manifests, history: Iterable[Event]) -> tuple[Command, ...]:
    """Return the commands after ``history``; every step kind has its rules."""
    found = decide(manifests, tuple(history))
    assert not isinstance(found, Unbuilt)
    return found


def recorded_json(command: Command, sequence: int) -> JsonObject:
    """Return the event that ``command`` records, with what the engine fills in."""
    event = event_json(recorded(command, sequence))
    return {name: TIME if item == UNKNOWN else item for name, item in event.items()}


_valid: set[str] = set()
"""What was found valid, without the members that say where in the history it is."""


def valid(value: JsonObject, what: str) -> JsonObject:
    """Return ``value`` when it is valid against the schema of an ``event`` or a ``command``.

    Most of a run repeats what another run held. The schemas say nothing of ``sequence``,
    ``cause`` and ``time`` together with another member, so a value that differs from a valid one
    in these alone is valid when they are.
    """
    rest = {name: item for name, item in value.items() if name not in {"sequence", "cause", "time"}}
    places = [value[name] for name in ("sequence", "cause") if name in value]
    known = f"{what} {sorted(value)} {json.dumps(rest)}"
    if known not in _valid:
        check(value, what)
        _valid.add(known)
    assert all(type(each) is int and each > 0 for each in places)
    assert value.get("time", TIME) == TIME
    return value


class Engine:
    """Plays one run (see the module)."""

    def __init__(self, choose: Random, world: World) -> None:
        self.choose = choose
        self.ledger = Ledger(world)
        self.run = Played(world, manifests_of(world.manifests))
        self._answered: list[JsonObject] = []
        self._failing = choose.choice([0, 1, 1, 3])
        """How many of ten answers drawn at random are failures."""
        self._moves = choose.randint(0, MOVES)
        self._answers = 0

    def play(self) -> Played:
        """Play the run to its end, which it must reach."""
        while self.step():
            pass
        return self.run

    def step(self) -> bool:
        """Record one event from outside and what follows it; false when the run has ended."""
        if self.ledger.ended:
            self._repeat()
            return False
        if not self.run.history:
            self._record(started(self.run.world.pins, self.run.world.input))
            self._react()
        elif self._moves > 0:
            self._moves -= 1
            self._send(self._move())
        else:
            self._answers += 1
            assert self._answers <= LONGEST, "a run that gets every answer ends"
            self._send(self._answer())
        return True

    # --- The history -----------------------------------------------------------------------------

    def _record(self, event: JsonObject) -> None:
        valid(event, "event")
        self.ledger.add(event)
        self.run.history.append(event)
        self.run.events.append(read_event(event))

    def _react(self) -> None:
        commands = decided(self.run.manifests, self.run.events)
        for command in commands:
            valid(command_json(command), "command")
            self._record(recorded_json(command, len(self.run.history) + 1))
        self.ledger.settle()
        self.run.reactions.append([command_json(command) for command in commands])

    def _event(self, event: JsonObject) -> JsonObject:
        return {"sequence": len(self.run.history) + 1, "time": TIME, **event}

    def _send(self, event: JsonObject) -> None:
        self._record(self._event(event))
        self._react()
        if text(event, "type") not in {"step.started", "signal.received", "run.cancel-requested"}:
            self._answered.append(event)
        if self.choose.randint(1, 4) == 1:
            self._repeat()

    def _repeat(self) -> None:
        """Ask what follows an answer that was given already: nothing."""
        ended = [each for each in self._answered if not text(each, "type").startswith("human-task")]
        if ended:
            again = read_event(valid(self._event(self.choose.choice(ended)), "event"))
            assert decided(self.run.manifests, [*self.run.events, again]) == (), "a repeated answer"

    # --- Events drawn at random ------------------------------------------------------------------

    def _move(self) -> JsonObject:
        """Return any event that the history allows."""
        choose = self.choose
        chance = choose.randint(0, 59)
        if chance == 0:
            return {"type": "run.cancel-requested", **choose.choice([{}, {"reason": "No need."}])}
        found = list(self.ledger.open.values())
        if chance <= 6 or not found:
            signal: JsonObject = {"type": "signal.received", "name": choose.choice(SIGNALS)}
            return {**signal, **choose.choice([{}, {"payload": {"v": 1}}, {"payload": "no"}])}
        # A run in which most timers fire first would seldom get far.
        others = [each for each in found if each.topic != "timer"]
        early = not others or choose.randint(0, 7) == 0
        return self._about(choose.choice(found if early else others), good=False)

    def _about(self, asked: Open, *, good: bool) -> JsonObject:
        """Return an event about ``asked``; a ``good`` one leads to the end of the run."""
        if asked.topic == "timer":
            return {"type": "timer.fired", "timer": asked.key}
        about: JsonObject = {"activation": text(asked.asked, "activation")}
        if asked.topic == "task":
            return self._act(about, good=good)
        names = ("attempt", "turn", "index", "guardrail", "runId")
        about.update({name: asked.asked[name] for name in names if name in asked.asked})
        if asked.topic == "attempt" and not good and self.choose.randint(0, 3) == 0:
            return {"type": "step.started", **about}
        fails = not good and self.choose.randint(0, 9) < self._failing
        if asked.topic == "approval":
            reason = self.choose.choice([{}, {"reason": "Not now."}]) if fails else {}
            kind = "agent.approval-denied" if fails else "agent.approval-granted"
            return {"type": kind, **about, "by": "user:lee", **reason}
        if fails:
            return {"type": RESULTS[asked.topic][1], **about, "error": self._error()}
        match asked.topic:
            case "model":
                result = self._response(good=good)
            case "guardrail":
                result = self._verdict(good=good)
            case _:
                result = {"output": self._value(good=good)}
        return {"type": RESULTS[asked.topic][0], **about, **result}

    def _value(self, *, good: bool) -> JsonObject:
        """Return an output of the type of every step; a good one leaves every loop."""
        return {"v": EXITS_LOOP if good else self.choose.randint(0, EXITS_LOOP)}

    def _error(self) -> JsonObject:
        error: JsonObject = {"type": self.choose.choice(ERRORS)}
        more: list[JsonObject] = [{}, {"message": "It broke."}, {"payload": None}]
        return {**error, **self.choose.choice(more)}

    def _verdict(self, *, good: bool) -> JsonObject:
        if good or self.choose.randint(0, 9) >= self._failing:
            return {"verdict": {"pass": True}}
        reason = self.choose.choice([{}, {"reason": ""}])
        return {"verdict": {"pass": False, **reason}}

    def _response(self, *, good: bool) -> JsonObject:
        choose = self.choose
        usage: JsonObject = {
            "inputTokens": choose.randint(0, 20),
            "outputTokens": choose.randint(0, 20),
            "cost": {"amount": choose.randint(0, 10), "currency": "EUR"},
        }
        if good or choose.randint(0, 3) == 0:
            return {"output": self._value(good=good), "usage": usage}
        if choose.randint(0, 9) < self._failing:
            return {"output": "not a number", "usage": usage}
        names = ("weigh", "notify", "store", "notify", "store", GUARDRAILS[0], "unknown")
        calls: list[JsonValue] = []
        for _ in range(choose.randint(1, 3)):
            arguments: JsonValue = self._value(good=False) if choose.randint(0, 5) else {"w": 1}
            calls.append({"name": choose.choice(names), "arguments": arguments})
        return {"toolCalls": calls, "usage": usage}

    def _act(self, about: JsonObject, *, good: bool) -> JsonObject:
        """Return what a person does who may do it (``E-HIST-9``)."""
        task = text(about, "activation")
        claimant = self.ledger.claimant[task]
        by = claimant or self.choose.choice(self.ledger.assignees[task])
        chance = 9 if good else self.choose.randint(0, 5)
        if chance == 0 and claimant is None:
            return {"type": "human-task.claimed", **about, "by": by}
        if chance == 0:
            return {"type": "human-task.delegated", **about, "by": by, "to": "user:lee"}
        answer = self._value(good=good)
        return {"type": "human-task.answered", **about, "by": by, "answer": answer}

    # --- The answers that end a run --------------------------------------------------------------

    def _answer(self) -> JsonObject:
        """Return an answer that something still waits for."""
        waited: list[JsonObject] = [
            {"type": "signal.received", "name": name, "payload": self._value(good=True)}
            for each in self.ledger.activations.values()
            if each.active and (name := self.ledger.waits_for_signal(each)) is not None
        ]
        asked = [self._about(each, good=True) for each in self.ledger.outstanding()]
        return self.choose.choice([*waited, *asked])


def play(choose: Random) -> Played:
    """Draw a process and play a run of it."""
    return Engine(choose, draw_world(choose)).play()


def reactions(manifests: Manifests, events: Sequence[Event]) -> Iterator[list[JsonObject]]:
    """Yield the commands that follow each event from outside of a history."""
    for length, event in enumerate(events, 1):
        if is_external(event):
            yield [command_json(each) for each in decided(manifests, events[:length])]


def main() -> None:
    """Answer each run of the standard input with the commands of its reactions."""
    for line in sys.stdin:
        run = json.loads(line)
        events = list(read_history(run["history"]))
        print(json.dumps(list(reactions(manifests_of(run["manifests"]), events))), flush=True)


if __name__ == "__main__":
    main()
