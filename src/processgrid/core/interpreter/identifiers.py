"""The identifiers of a run: activations, scope instances, timers, keys and child runs.

They are strings with a grammar ("Identifiers", ``E-ID``, and "The idempotency key", ``E-KEY``). A
scope instance is named by the activation that holds it and the item or branch it is of, such as
``measure#1[0]`` or ``checks#1.ph``; the root scope instance, which the specification gives no name,
is ``ROOT``, the empty string. An activation in it is the scope instance, ``/`` and a frame.
"""

from dataclasses import dataclass

ROOT = ""
"""The root scope instance, in which the graph of the process runs."""

RUN_BOUND = 128
"""The most characters of the identifier of a run (``E-ID-10``)."""

ACTIVATION_BOUND = 1024
"""The most characters of an activation."""

TIMER_BOUND = 1100
"""The most characters of the identifier of a timer."""

KEY_BOUND = 1300
"""The most characters of an idempotency key."""

TIMEOUT = "timeout"
RETRY = "retry"
WAIT = "wait"
DUE = "due"
DEADLINE = "deadline"


@dataclass(frozen=True, slots=True)
class Frame:
    """The last frame of an activation: its scope instance, its step and its visit."""

    scope: str
    step: str
    visit: int


@dataclass(frozen=True, slots=True)
class Holder:
    """What holds a scope instance: an activation, and the item or the branch of it."""

    activation: str
    index: int | None = None
    branch: str | None = None


@dataclass(frozen=True, slots=True)
class TimerName:
    """The parts of the identifier of a timer (``E-ID-7``).

    ``purpose`` is ``timeout``, ``retry``, ``wait``, ``due`` or ``deadline``; ``number`` the
    attempt of a retry or the level of a deadline; ``turn`` the turn whose model call is retried.
    """

    activation: str
    purpose: str
    number: int | None = None
    turn: int | None = None


def activation_in(scope: str, step: str, visit: int) -> str:
    """Return the activation of the visit ``visit`` of ``step`` in ``scope`` (``E-ID-4``)."""
    return f"{scope}/{step}#{visit}" if scope else f"{step}#{visit}"


def parse_activation(activation: str) -> Frame:
    """Return the last frame of ``activation``."""
    scope, _, frame = activation.rpartition("/")
    # A frame has one "#": which side it is sought from makes no difference.
    step, _, visit = frame.partition("#")  # pragma: no mutate - see above
    return Frame(scope, step, int(visit))


def item_scope(activation: str, index: int) -> str:
    """Return the scope instance of the item ``index`` of a map activation."""
    return f"{activation}[{index}]"


def branch_scope(activation: str, branch: str) -> str:
    """Return the scope instance of the branch ``branch`` of a parallel activation."""
    return f"{activation}.{branch}"


def parse_scope(scope: str) -> Holder:
    """Return what holds ``scope``, a scope instance other than the root."""
    if scope.endswith("]"):
        activation, _, index = scope.removesuffix("]").rpartition("[")
        return Holder(activation, index=int(index))
    activation, _, branch = scope.rpartition(".")
    return Holder(activation, branch=branch)


def timeout_timer(activation: str) -> str:
    """Return the timer of the timeout of a step."""
    return f"{activation}/{TIMEOUT}"


def retry_timer(activation: str, attempt: int) -> str:
    """Return the timer of the delay before ``attempt``."""
    return f"{activation}/{RETRY}-{attempt}"


def model_retry_timer(activation: str, turn: int, attempt: int) -> str:
    """Return the timer of the delay before ``attempt`` of the model call of ``turn``."""
    return f"{activation}/model-{turn}/{RETRY}-{attempt}"


def wait_timer(activation: str) -> str:
    """Return the timer of the length of time or the instant a wait step waits for."""
    return f"{activation}/{WAIT}"


def due_timer(activation: str) -> str:
    """Return the timer of the due time of a human task."""
    return f"{activation}/{DUE}"


def deadline_timer(activation: str, level: int) -> str:
    """Return the timer of the timeout of a human task: level 0, or 1 after its escalation."""
    return f"{activation}/{DEADLINE}-{level}"


def parse_timer(timer: str) -> TimerName:
    """Return the parts of the identifier ``timer``."""
    activation, _, last = timer.rpartition("/")
    purpose, _, number = last.partition("-")
    # A frame of an activation holds "#", and the name of a model call does not.
    before, _, call = activation.rpartition("/")
    turn = None
    if "#" not in call:
        activation, turn = before, int(call.removeprefix("model-"))
    return TimerName(activation, purpose, int(number) if number else None, turn)


def step_key(run: str, activation: str) -> str:
    """Return the idempotency key of the attempts of a skill step (``E-KEY-1``)."""
    return f"{run}/{activation}"


def model_call(turn: int) -> str:
    """Return the name of the model call of ``turn`` (``E-ID-6``)."""
    return f"model-{turn}"


def tool_call(turn: int, index: int) -> str:
    """Return the name of the tool call ``index`` of ``turn``."""
    return f"tool-{turn}.{index}"


def guardrail_call(check: str, index: int) -> str:
    """Return the name of the call of the guardrail ``index`` of ``check``."""
    return f"guardrail-{check}-{index}"


def call_key(run: str, activation: str, call: str) -> str:
    """Return the idempotency key of ``call``, the name of a call of an agent step."""
    return f"{run}/{activation}/{call}"


def child_run(run: str, number: int) -> str:
    """Return the identifier of the child run ``number`` of ``run``, counted from 1 (``E-ID-2``)."""
    return f"{run}~{number}"
