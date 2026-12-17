"""The timeout of a step, and the timers that belong to a step kind."""

from tests.unit.interpreter.kinds import KINDS
from tests.unit.interpreter.runs import Run, command, pin, process, scripted, skill

from processgrid.core._json import JsonObject
from processgrid.core.interpreter.commands import start_timer
from processgrid.core.interpreter.entry import begin
from processgrid.core.interpreter.identifiers import TimerName, model_retry_timer, wait_timer
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.state import Activation

END: JsonObject = {"kind": "end", "output": {}}
ERROR: JsonObject = {"type": "unavailable"}
TIMEOUT: JsonObject = {"type": "timeout"}


def weighing() -> Run:
    weigh: JsonObject = {
        "kind": "skill",
        "uses": "weigh@^1",
        "timeout": "1m",
        "retry": {"maxAttempts": 3},
        "next": "done",
    }
    return Run(
        process({"weigh": weigh, "done": END}), skill("weigh"), pins=[pin("weigh")], kinds=KINDS
    )


def test_a_timeout_fails_the_current_attempt_and_is_not_retried_i_timeout_2() -> None:
    run = weighing()
    run.start()
    run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)
    run.send("timer.fired", timer="weigh#1/retry-2")
    assert run.send("timer.fired", timer="weigh#1/timeout") == [
        command("fail-step", activation="weigh#1", attempt=2, error=TIMEOUT),
        command("fail-run", error=TIMEOUT),
    ]


def test_a_timeout_while_a_retry_waits_fails_the_last_attempt_i_timeout_1() -> None:
    run = weighing()
    run.start()
    run.send("step.failed", activation="weigh#1", attempt=1, error=ERROR)
    assert run.send("timer.fired", timer="weigh#1/timeout") == [
        command("cancel-timer", timer="weigh#1/retry-2"),
        command("fail-step", activation="weigh#1", attempt=1, error=TIMEOUT),
        command("fail-run", error=TIMEOUT),
    ]


def test_a_timeout_emits_what_the_kind_lists_first_i_timeout_2() -> None:
    def ending(reaction: Reaction, activation: Activation) -> None:
        reaction.emit(start_timer(wait_timer(activation.id), duration=7))

    run = weighing()
    run.start()
    run.kinds = KINDS.replacing(scripted("skill", _nothing, timed_out=ending))
    found = run.send("timer.fired", timer="weigh#1/timeout")
    assert [each["type"] for each in found][:2] == ["start-timer", "fail-step"]


def _nothing(_reaction: Reaction, _entry: Entry) -> None:
    raise AssertionError


def test_a_timer_of_a_kind_is_given_to_the_kind() -> None:
    fired: list[tuple[str, TimerName]] = []

    def noting(reaction: Reaction, activation: Activation, timer: TimerName) -> None:
        del reaction
        fired.append((activation.id, timer))

    def waiting(reaction: Reaction, entry: Entry) -> None:
        begin(reaction, entry)
        for timer in (wait_timer(entry.activation), model_retry_timer(entry.activation, 3, 2)):
            reaction.emit(start_timer(timer, duration=5))

    run = weighing()
    run.kinds = KINDS.replacing(scripted("skill", waiting, timer_fired=noting))
    run.start()
    assert run.send("timer.fired", timer="weigh#1/wait") == []
    assert run.send("timer.fired", timer="weigh#1/model-3/retry-2") == []
    assert fired == [
        ("weigh#1", TimerName("weigh#1", "wait")),
        ("weigh#1", TimerName("weigh#1", "retry", 2, 3)),
    ]
