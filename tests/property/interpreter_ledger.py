"""The order rules of a history, checked event by event, with no part of the interpreter.

A ``Ledger`` is given the events of a run as JSON data, in their order, and fails with an
``AssertionError`` at the first that breaks a rule of ``semantics/events.md`` or of the life of what
it is about: an activation, a timer, a task, a child run, a call of an agent. It keeps its own
account, from the text of the specification alone, so that an error in the state of the
interpreter is not repeated here. ``settle`` is called after each reaction, and checks what must
hold whenever a run waits for something from outside.

It serves the engine of these tests too: ``open`` is everything that an event from outside may still
be about (``E-HIST-7``), also when its activation has ended and the answer would be stale.
"""

from collections import Counter
from dataclasses import dataclass, field
from typing import Literal

from tests.property.interpreter_worlds import EFFECTS, World

from processgrid.core._json import JsonObject, JsonValue, json_equal

FINAL = frozenset({"run.completed", "run.failed", "run.cancelled"})
EITHER = frozenset({"step.completed", "step.failed", "agent.tool-call-failed"})
"""The events that come from outside or are recorded by a command."""
EXTERNAL = EITHER | {
    "run.started",
    "run.cancel-requested",
    "step.started",
    "timer.fired",
    "signal.received",
    "human-task.claimed",
    "human-task.delegated",
    "human-task.answered",
    "agent.model-call-completed",
    "agent.model-call-failed",
    "agent.tool-call-completed",
    "agent.guardrail-completed",
    "agent.guardrail-failed",
    "agent.approval-granted",
    "agent.approval-denied",
    "subprocess.completed",
    "subprocess.failed",
}

type Topic = Literal[
    "attempt", "timer", "task", "model", "tool", "guardrail", "approval", "child", "signal"
]
"""What an event from outside is about."""


def text(value: JsonObject, name: str) -> str:
    found = value[name]
    assert isinstance(found, str)
    return found


def whole(value: JsonObject, name: str) -> int:
    found = value[name]
    assert isinstance(found, int)
    return found


def member(value: JsonObject, name: str) -> JsonObject:
    """Return the object ``name`` of ``value``, the empty one when there is none."""
    found = value.get(name, {})
    assert isinstance(found, dict)
    return found


def items(value: JsonObject, name: str) -> list[JsonValue]:
    found = value.get(name, [])
    assert isinstance(found, list)
    return found


@dataclass
class Entered:
    """An activation, as the history tells it."""

    id: str
    scope: str
    step: JsonObject
    scheduled: JsonObject
    attempt: int = 1
    active: bool = True
    failed: JsonObject | None = None
    """The failure of the current attempt, until it is retried."""
    timers: list[str] = field(default_factory=list[str])
    started: JsonObject | None = None
    """The fan-out of a map or a parallel step."""
    joined: bool = False
    ends: dict[str, tuple[int, str]] = field(default_factory=dict[str, tuple[int, str]])
    """How each item or branch ended, with the sequence of the event that ended it."""

    @property
    def kind(self) -> str:
        return text(self.step, "kind")

    @property
    def children(self) -> list[str]:
        """The scope instances of the items or the branches."""
        if self.started is None:
            return []
        if self.kind == "map":
            return [f"{self.id}[{n}]" for n in range(len(items(self.started, "items")))]
        return [f"{self.id}.{name}" for name in items(self.started, "branches")]


@dataclass(frozen=True)
class Open:
    """Something that an event from outside can be about, by the event that asked for it."""

    topic: Topic
    key: str
    asked: JsonObject


def place(event: JsonObject) -> str:
    """Return which call of its activation an event about an agent step is about."""
    if "guardrail" in event:
        guardrail = member(event, "guardrail")
        return f"{guardrail['check']}-{guardrail['index']}"
    return f"{event['turn']}.{event['index']}"


class Ledger:
    """The account of one history (see the module)."""

    def __init__(self, world: World) -> None:
        self.world = world
        self.length = 0
        self.ended = False
        self.activations: dict[str, Entered] = {}
        self.open: dict[tuple[Topic, str], Open] = {}
        self.claimant: dict[str, str | None] = {}
        self.assignees: dict[str, list[str]] = {}
        self.children = 0
        self._stopping: set[str] = set()
        """The child runs that were asked to stop, which may still answer."""
        self.signals: dict[int, str] = {}
        self.consumed: set[int] = set()
        self.current: dict[str, str] = {}
        """The activation entered last in each scope instance."""
        self.visits: Counter[tuple[str, str]] = Counter()
        self._timers: set[str] = set()
        self._asked: set[tuple[str, str]] = set()
        self._answers: dict[tuple[str, str], JsonObject] = {}
        self._approved: dict[tuple[str, str], JsonObject] = {}
        self._trigger = 0
        self._cause = 0

    # --- What the engine asks --------------------------------------------------------------------

    def active(self, activation: str) -> bool:
        found = self.activations.get(activation)
        return found is not None and found.active

    def outstanding(self) -> list[Open]:
        """Return what is open and still matters: an answer to it is effective."""
        return [each for each in self.open.values() if self._matters(each)]

    def _matters(self, each: Open) -> bool:
        owner = text(each.asked, "activation")
        if not self.active(owner):
            return False
        return each.topic != "attempt" or each.asked["attempt"] == self.activations[owner].attempt

    # --- The events ------------------------------------------------------------------------------

    def add(self, event: JsonObject) -> None:
        """Take the next event, or fail with the rule that it breaks."""
        kind, sequence = text(event, "type"), whole(event, "sequence")
        assert sequence == self.length + 1, "E-ORD-1: the sequences have no gap"
        assert not self.ended, "E-HIST-4: nothing follows the final event"
        assert (kind == "run.started") == (sequence == 1), "E-HIST-2: run.started is the first"
        if "cause" in event:
            assert kind not in EXTERNAL - EITHER, f"E-HIST-6: {kind} comes from outside"
            cause = whole(event, "cause")
            assert self._trigger <= cause < sequence, "E-HIST-5: the cause is of this reaction"
            assert cause >= self._cause, "I-REACT-2: events are reacted to in their order"
            self._cause = cause
        else:
            assert kind in EXTERNAL, f"E-HIST-6: {kind} is recorded by a command"
            self._trigger = self._cause = sequence
        self.length = sequence
        family = kind.split(".")[0]
        match family:
            case "run":
                self._run(kind)
            case "step":
                self._step(kind, event)
            case "timer":
                self._timer(kind, event)
            case "signal":
                self.signals[sequence] = text(event, "name")
            case "human-task":
                self._task(kind, event)
            case "agent":
                self._agent(kind, event)
            case "subprocess":
                self._child(kind, event)
            case _:
                self._fan(kind, event)

    def settle(self) -> None:
        """Check what holds after a reaction: the run has ended, or waits for something."""
        for each in self.activations.values():
            if each.active:
                assert each.failed is None, f"{each.id} failed and neither ended nor waits"
            else:
                assert each.timers == [], f"{each.id} has ended and its timers {each.timers} run"
            if each.started is not None and each.active:
                assert not each.joined, f"{each.id} joined and did not end"
                inner = [self.current[scope] for scope in each.children if scope in self.current]
                assert any(map(self.active, inner)), f"nothing runs in {each.id}"
        for (topic, key), asked in self.open.items():
            if topic in {"task", "child"} and key not in self._stopping:
                owner = text(asked.asked, "activation")
                assert self.active(owner), f"{owner} has ended and its {topic} {key} is open"
        active = [each for each in self.activations.values() if each.active]
        # Only a wait, on a condition, may have nothing but its timeout to wait for.
        waiting = {
            text(each.asked, "activation")
            for each in self.outstanding()
            if not each.key.endswith("/timeout")
        }
        for each in active:
            if each.kind not in {"map", "parallel", "wait"}:
                assert each.id in waiting, f"{each.id} waits for nothing"
            elif each.kind == "wait" and self.waits_for_signal(each) is None:
                assert each.timers, f"{each.id} waits for nothing"
        assert bool(active) != self.ended, "the run has ended exactly when nothing is active"

    def waits_for_signal(self, activation: Entered) -> str | None:
        """Return the name of the signal that a wait step waits for."""
        name = member(activation.step, "until").get("signal")
        return None if name is None else str(name)

    def _run(self, kind: str) -> None:
        if kind in FINAL:
            self.ended = True
            active = [each.id for each in self.activations.values() if each.active]
            assert active == [], "a run ends when nothing in it is active"

    # --- Steps -----------------------------------------------------------------------------------

    def _of(self, event: JsonObject) -> Entered:
        found = self.activations.get(text(event, "activation"))
        assert found is not None, f"{event['type']} about an activation that was never scheduled"
        return found

    def _about_active(self, event: JsonObject) -> Entered:
        found = self._of(event)
        assert found.active, f"{event['type']} about {found.id}, which has ended"
        return found

    def _close(self, topic: Topic, key: str) -> Open:
        """Take away what was open: an answer is recorded at most once."""
        found = self.open.pop((topic, key), None)
        assert found is not None, f"E-HIST-7: the {topic} {key} is not outstanding"
        return found

    def _ask(self, topic: Topic, key: str, event: JsonObject) -> None:
        assert (topic, key) not in self._asked, f"the {topic} {key} is asked for twice"
        self._asked.add((topic, key))
        self.open[topic, key] = Open(topic, key, event)

    def _step(self, kind: str, event: JsonObject) -> None:
        match kind:
            case "step.scheduled":
                self._scheduled(event)
            case "step.started":
                assert ("attempt", _attempt(event)) in self.open, "E-HIST-7: nothing to start"
            case "step.completed":
                self._completed(event)
            case "step.failed":
                self._failed(event)
            case "step.retry-scheduled":
                self._retry(event)
            case _:
                found = self._about_active(event)
                assert found.failed is None, f"{found.id} is cancelled while it is retried"
                self._end(found)

    def _scheduled(self, event: JsonObject) -> None:
        identifier, attempt = text(event, "activation"), whole(event, "attempt")
        if attempt == 1:
            self._enter(identifier, event)
        else:
            found = self._about_active(event)
            assert attempt == found.attempt + 1, "E-ID-5: the attempts are numbered in order"
            first = {name: found.scheduled.get(name) for name in ("uses", "input", "invocation")}
            assert {name: event.get(name) for name in first} == first, "I-RETRY-4: the same input"
            found.attempt = attempt
        if "invocation" in event:
            self._ask("attempt", _attempt(event), event)

    def _enter(self, identifier: str, event: JsonObject) -> None:
        assert identifier not in self.activations, f"{identifier} is entered twice"
        scope, _, frame = identifier.rpartition("/")
        name, _, visit = frame.partition("#")
        self.visits[scope, name] += 1
        assert int(visit) == self.visits[scope, name], "E-ID-4: the visits are numbered in order"
        assert not self.active(self.current.get(scope, "")), "I-STATE-3: one active activation"
        step = self.world.steps[name]
        assert event["kind"] == step["kind"]
        if scope:
            holder = holder_of(scope)
            assert self.active(holder), f"{identifier} is entered in what has ended"
            assert scope in self.activations[holder].children, f"{scope} is no item and no branch"
            assert not self.activations[holder].joined, f"{scope} goes on after the join"
            assert scope not in self.activations[holder].ends, f"{scope} goes on after its end"
        self.activations[identifier] = Entered(identifier, scope, step, event)
        self.current[scope] = identifier

    def _completed(self, event: JsonObject) -> None:
        found = self._of(event)
        if "cause" not in event:
            self._close("attempt", _attempt(event))
            if not found.active or found.attempt != event["attempt"]:
                return  # it came too late
        assert found.active, f"{found.id} completes after it has ended"
        assert event["attempt"] == found.attempt, "I-STATE-2: the current attempt completes"
        if "signal" in event:
            signal = whole(event, "signal")
            assert signal not in self.consumed, "I-WAIT-5: a signal is consumed once"
            assert self.signals[signal] == member(found.step, "until")["signal"]
            self.consumed.add(signal)
        if found.kind == "agent":
            self._guarded(found, "output", event["output"])
        self._end(found)
        if found.kind == "end":
            self._scope_ended(found, event, "completed")

    def _failed(self, event: JsonObject) -> None:
        found = self._of(event)
        if "cause" not in event:
            self._close("attempt", _attempt(event))
            if not found.active or found.attempt != event["attempt"]:
                return  # it came too late
        assert found.active, f"{found.id} fails after it has ended"
        assert event["attempt"] == found.attempt, "I-STATE-2: the current attempt fails"
        found.failed, found.active = event, False
        if not isinstance(found.step.get("onError"), str):
            self._scope_ended(found, event, "failed")

    def _retry(self, event: JsonObject) -> None:
        found = self._of(event)
        if "turn" in event:
            assert found.active, "a model call of a step that has ended is tried again"
        else:
            assert found.failed is not None, "I-RETRY-3: an attempt that failed is tried again"
            assert found.failed["sequence"] == event["cause"], "I-RETRY-3"
            most = whole(member(found.step, "retry"), "maxAttempts")
            assert whole(event, "attempt") == found.attempt + 1 <= most, "I-RETRY-2"
            self._ends_of(found).pop(found.scope, None)
            found.failed, found.active = None, True
        self._start_timer(found, text(event, "timer"), event)

    def _end(self, found: Entered) -> None:
        found.active, found.failed = False, None

    def _ends_of(self, found: Entered) -> dict[str, tuple[int, str]]:
        """Return the ends of the items or the branches among which ``found`` is."""
        return self.activations[holder_of(found.scope)].ends if found.scope else {}

    def _scope_ended(self, found: Entered, event: JsonObject, how: str) -> None:
        self._ends_of(found)[found.scope] = whole(event, "sequence"), how

    # --- Timers, tasks and child runs ------------------------------------------------------------

    def _start_timer(self, found: Entered, timer: str, event: JsonObject) -> None:
        assert found.active, f"{timer} starts after {found.id} has ended"
        assert timer not in self._timers, f"{timer} starts twice"
        self._timers.add(timer)
        found.timers.append(timer)
        self.open["timer", timer] = Open("timer", timer, {**event, "activation": found.id})

    def _timer(self, kind: str, event: JsonObject) -> None:
        timer = text(event, "timer")
        if kind == "timer.started":
            owner, _, _ = timer.rpartition("/")
            self._start_timer(self.activations[owner], timer, event)
            return
        owner = text(self._close("timer", timer).asked, "activation")
        self.activations[owner].timers.remove(timer)

    def _task(self, kind: str, event: JsonObject) -> None:
        task = text(event, "activation")
        match kind:
            case "human-task.created":
                self._about_active(event)
                self._ask("task", task, event)
                self.assignees[task] = [str(each) for each in items(event, "assignees")]
                self.claimant[task] = None
            case "human-task.answered" | "human-task.timed-out" | "human-task.cancelled":
                self._close("task", task)
            case _:
                assert ("task", task) in self.open, f"{kind} about a task that is not open"
                if kind == "human-task.escalated":
                    self.assignees[task] = [str(each) for each in items(event, "assignees")]
                    self.claimant[task] = None
                elif kind != "human-task.overdue":
                    self.claimant[task] = text(
                        event, "by" if kind == "human-task.claimed" else "to"
                    )

    def _child(self, kind: str, event: JsonObject) -> None:
        if kind == "subprocess.started":
            found = self._about_active(event)
            self.children += 1
            assert text(event, "runId").endswith(f"~{self.children}"), "E-ID-2"
            assert event["attempt"] == found.attempt
            if event["mode"] == "sync":
                self._ask("child", _attempt(event), event)
        elif kind == "subprocess.cancel-requested":
            self._about_active(event)
            assert ("child", _attempt(event)) in self.open, "a child run that has ended"
            assert _attempt(event) not in self._stopping, "a child run is asked to stop once"
            self._stopping.add(_attempt(event))
        else:
            self._close("child", _attempt(event))

    # --- Maps and branches -----------------------------------------------------------------------

    def _fan(self, kind: str, event: JsonObject) -> None:
        found = self._about_active(event)
        assert kind.split(".", maxsplit=1)[0] == found.kind
        if kind.endswith(".started"):
            assert found.started is None, f"{found.id} fans out twice"
            found.started = event
            names = [str(name) for name in items(event, "branches")]
            assert names == sorted(member(found.step, "branches")), "I-PARALLEL-1"
            return
        assert found.started is not None, f"{found.id} joins what it never started"
        assert not found.joined, f"{found.id} joins twice"
        found.joined = True
        # An end that the interpreter has not reacted to at the join is not counted as one.
        reacted = {
            scope: how for scope, (at, how) in found.ends.items() if at <= whole(event, "cause")
        }
        ends = {scope: reacted.get(scope, "cancelled") for scope in found.children}
        if found.kind == "map":
            counts = Counter(ends.values())
            told = {how: event[how] for how in ("completed", "failed", "cancelled")}
            assert told == {how: counts[how] for how in told}, "I-MAP-7: each item counts once"
            return
        for how in ("completed", "failed", "cancelled"):
            names = [scope.rpartition(".")[2] for scope in ends if ends[scope] == how]
            assert event[how] == sorted(names), "I-PARALLEL-4: each branch counts once"

    # --- Agents ----------------------------------------------------------------------------------

    def _agent(self, kind: str, event: JsonObject) -> None:
        activation = text(event, "activation")
        match kind:
            case "agent.model-call-requested":
                found = self._about_active(event)
                assert whole(event, "turn") <= whole(self._policy(found), "maxTurns")
                self._guarded(found, "input", found.scheduled["input"])
                self._ask("model", _call(event), event)
            case "agent.model-call-completed" | "agent.model-call-failed":
                self._close("model", _call(event))
                if kind == "agent.model-call-completed" and self.active(activation):
                    self._answers[activation, str(event["turn"])] = event
            case "agent.approval-requested":
                found = self._about_active(event)
                needed = self._needed(found, event)
                assert needed, "an approval that the policy does not want"
                assert event["effects"] == needed, "I-AGENT-4: the effects the policy names"
                assert json_equal(event["arguments"], self._wanted(found, event))
                self._ask("approval", f"{activation}/{place(event)}", event)
            case "agent.approval-granted" | "agent.approval-denied":
                asked = self._close("approval", f"{activation}/{place(event)}").asked
                if kind == "agent.approval-granted":
                    self._approved[activation, place(event)] = asked
            case "agent.tool-call-requested" | "agent.guardrail-requested":
                self._made(event)
            case "agent.tool-call-failed" if "cause" in event:
                self._about_active(event)
                error = member(event, "error")["type"]
                assert error in {"tool-not-allowed", "input-invalid"}, "I-AGENT-4"
            case _:
                topic: Topic = "guardrail" if "guardrail" in event else "tool"
                self._close(topic, f"{activation}/{place(event)}")
                if kind == "agent.guardrail-completed":
                    self._answers[activation, place(event)] = event

    def _made(self, event: JsonObject) -> None:
        """Check a call of a tool or a guardrail: no call skips its approval."""
        found = self._about_active(event)
        tool = event["type"] == "agent.tool-call-requested"
        value = event["arguments" if tool else "value"]
        assert json_equal(value, self._wanted(found, event)), "the call is the one asked for"
        if self._needed(found, event):
            approved = self._approved.get((found.id, place(event)))
            assert approved is not None, "I-AGENT-4: a call without the approval it needs"
            assert approved["skill"] == event["skill"], "I-AGENT-7: the skill that was approved"
            assert json_equal(approved["arguments"], value), "I-AGENT-7: what was approved"
        self._ask("tool" if tool else "guardrail", f"{found.id}/{place(event)}", event)

    def _policy(self, found: Entered) -> JsonObject:
        return self.world.policies[text(found.step, "uses").split("@")[0]]

    def _needed(self, found: Entered, event: JsonObject) -> list[JsonValue]:
        """Return the effects of the skill of a call that the policy wants approved."""
        wanted = {
            str(each["effect"])
            for each in items(self._policy(found), "approvals")
            if isinstance(each, dict)
        }
        return list[JsonValue](sorted(EFFECTS[text(member(event, "skill"), "name")] & wanted))

    def _wanted(self, found: Entered, event: JsonObject) -> JsonValue:
        """Return the value that the call of ``event`` must have, and check its skill."""
        name = text(member(event, "skill"), "name")
        if "guardrail" in event:
            guardrail = member(event, "guardrail")
            check, index = text(guardrail, "check"), whole(guardrail, "index")
            assert self._guardrails(found, check)[index] == f"{name}@^1", "E-ID-6"
            return found.scheduled["input"] if check == "input" else self._last_output(found)
        response = self._answers[found.id, str(event["turn"])]
        asked = items(response, "toolCalls")[whole(event, "index")]
        assert isinstance(asked, dict)
        assert asked["name"] == name, "I-AGENT-4: the tool that the model asked for"
        return asked["arguments"]

    def _last_output(self, found: Entered) -> JsonValue:
        outputs = [
            each["output"]
            for (activation, _), each in self._answers.items()
            if activation == found.id and "output" in each
        ]
        return outputs[-1]

    def _guardrails(self, found: Entered, check: str) -> list[str]:
        return [
            str(each["uses"])
            for each in items(self._policy(found), "guardrails")
            if isinstance(each, dict) and each["check"] == check
        ]

    def _guarded(self, found: Entered, check: str, value: JsonValue) -> None:
        """Check that every guardrail of ``check`` has passed ``value``."""
        for index in range(len(self._guardrails(found, check))):
            answer = self._answers.get((found.id, f"{check}-{index}"))
            assert answer is not None, f"I-AGENT-15: the guardrail {check} {index} is skipped"
            assert member(answer, "verdict")["pass"] is True, "I-AGENT-15: a verdict that fails"
        if check == "output":
            assert json_equal(value, self._last_output(found)), "I-AGENT-15: what was checked"


def _attempt(event: JsonObject) -> str:
    return f"{event['activation']} attempt {event['attempt']}"


def _call(event: JsonObject) -> str:
    return f"{event['activation']}/{event['turn']} attempt {event['attempt']}"


def holder_of(scope: str) -> str:
    """Return the activation that ``scope``, an item or a branch, is of."""
    return scope.rpartition("[" if scope.endswith("]") else ".")[0]
