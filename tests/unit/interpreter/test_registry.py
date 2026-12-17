"""The interface of a step kind, and the registry that finds the kinds."""

import importlib
import sys
import textwrap
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING

import pytest
from tests.unit.interpreter.runs import TIME, Run, process, reaction, scripted

from processgrid import _spec
from processgrid.core.interpreter import Kinds, Unbuilt, discover, registry
from processgrid.core.interpreter.commands import schedule_step, start_timer
from processgrid.core.interpreter.events import RunError, read_event
from processgrid.core.interpreter.identifiers import TimerName
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import UnbuiltError

if TYPE_CHECKING:
    from processgrid.core._json import JsonObject

KIND = '''
from processgrid.core.interpreter.registry import StepKind

OTHER = 1
"""Not a step kind."""


class {name}(StepKind):
    name = "{kind}"

    def enter(self, reaction, entry):
        pass
'''


def nothing(_reaction: object, _entry: object) -> None:
    pass


@pytest.fixture
def package(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Return the empty package ``some_kinds``, which can be imported."""
    directory = tmp_path / "some_kinds"
    directory.mkdir()
    (directory / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.setattr(sys, "path", [str(tmp_path), *sys.path])
    importlib.invalidate_caches()
    for name in [n for n in sys.modules if n.split(".")[0] == "some_kinds"]:
        monkeypatch.delitem(sys.modules, name)
    return directory


def test_a_kind_is_found_because_its_module_is_there(package: Path) -> None:
    for name, kind in [("Pause", "wait"), ("Assign", "set")]:
        (package / f"{kind}_.py").write_text(KIND.format(name=name, kind=kind), encoding="utf-8")
    # A module that uses another kind does not define it again.
    (package / "also.py").write_text("from some_kinds.wait_ import Pause\n", encoding="utf-8")
    found = discover("some_kinds")
    assert found.names == ("set", "wait")
    assert type(found.of("wait")).__name__ == "Pause"


def test_the_example_of_the_documentation_is_a_kind(package: Path) -> None:
    text = str(registry.__doc__)
    example = textwrap.dedent(
        text[text.index("    class Pause") : text.index("**What a method calls")]
    )
    imports = """
        from processgrid.core.interpreter.commands import complete_step, start_timer
        from processgrid.core.interpreter.entry import begin, start_timeout
        from processgrid.core.interpreter.identifiers import TimerName, wait_timer
        from processgrid.core.interpreter.reaction import Reaction
        from processgrid.core.interpreter.registry import Entry, StepKind
        from processgrid.core.interpreter.state import Activation
    """
    source = f"{textwrap.dedent(imports)}\n\n{example}"
    (package / "pause.py").write_text(source, encoding="utf-8")
    hold: JsonObject = {"kind": "wait", "until": {"type": "duration", "duration": "1s"}}
    steps: JsonObject = {
        "hold": {**hold, "timeout": "1m", "next": "done"},
        "done": {"kind": "end", "output": {}},
    }
    run = Run(process(steps), kinds=discover().replacing(discover("some_kinds").of("wait")))
    started = run.start()
    assert [each["type"] for each in started] == ["schedule-step", "start-timer", "start-timer"]
    assert [each["type"] for each in run.send("timer.fired", timer="hold#1/wait")] == [
        "complete-step",
        "cancel-timer",
        "schedule-step",
        "complete-step",
        "complete-run",
    ]


def test_the_kinds_of_the_engine_are_in_its_package() -> None:
    found = discover()
    for name in found.names:
        assert type(found.of(name)).__module__.startswith("processgrid.core.interpreter.steps.")


def test_every_kind_of_step_of_the_specification_has_a_module() -> None:
    schemas = (PurePosixPath(path) for path in _spec.files())
    steps = sorted(path.name.split(".")[0] for path in schemas if path.parent.name == "steps")
    assert len(steps) == 10
    assert discover().names == tuple(steps)


def test_a_kind_without_a_module_is_named() -> None:
    with pytest.raises(UnbuiltError, match=r"^the step kind 'map'$") as missing:
        Kinds([scripted("set", nothing)]).of("map")
    assert missing.value.unbuilt == Unbuilt("the step kind 'map'")
    assert missing.value.unbuilt.describe() == "the step kind 'map' is not implemented yet"


def test_two_kinds_of_one_name_are_refused() -> None:
    with pytest.raises(ValueError, match=r"^two modules define the step kind 'set'$"):
        Kinds([scripted("set", nothing), scripted("set", nothing)])


def test_a_registry_with_a_kind_in_the_place_of_another_leaves_the_first_as_it_is() -> None:
    old, new, other = scripted("set", nothing), scripted("set", nothing), scripted("end", nothing)
    first = Kinds([old])
    second = first.replacing(new, other)
    assert (first.names, second.names) == (("set",), ("end", "set"))
    assert (first.of("set"), second.of("set"), second.of("end")) == (old, new, other)


def waiting() -> Reaction:
    hold: JsonObject = {"kind": "wait", "until": {"type": "signal", "signal": "go"}, "next": "done"}
    it = reaction(Run(process({"hold": hold, "done": {"kind": "end", "output": {}}})))
    it.emit(schedule_step("hold#1", "wait"))
    for purpose in ("timeout", "wait"):
        it.emit(start_timer(f"hold#1/{purpose}", duration=5))
    return it


def test_a_timeout_cancels_the_timers_unless_the_kind_does_otherwise_i_timeout_2() -> None:
    it = waiting()
    scripted("wait", nothing).timed_out(it, it.state.activations["hold#1"])
    timers = [(c.type, getattr(c, "timer", None)) for c in it.commands[3:]]
    assert timers == [("cancel-timer", "hold#1/timeout"), ("cancel-timer", "hold#1/wait")]


def test_a_rule_that_a_kind_lacks_is_an_error_of_the_engine() -> None:
    kind = scripted("wait", nothing)
    it = waiting()
    hold = it.state.activations["hold#1"]
    signal = read_event({"type": "signal.received", "sequence": 9, "time": TIME, "name": "go"})
    assert signal.type == "signal.received"
    lacks = r"^the step kind 'wait' has no "
    with pytest.raises(NotImplementedError, match=lacks + r"a rule for a later attempt$"):
        kind.retried(it, hold)
    with pytest.raises(NotImplementedError, match=lacks + r"a rule for the timer due$"):
        kind.timer_fired(it, hold, TimerName("hold#1", "due"))
    with pytest.raises(NotImplementedError, match=lacks + r"a rule for signal\.received$"):
        kind.received(it, hold, signal)
    with pytest.raises(NotImplementedError, match=lacks + r"a rule for signal\.received$"):
        kind.signal_received(it, signal)
    with pytest.raises(NotImplementedError, match=lacks + r"a rule for a change of the state$"):
        kind.state_changed(it)
    scope = it.state.scope("hold#1[0]")
    with pytest.raises(
        NotImplementedError, match=lacks + r"a rule for the completion of hold#1\[0\]$"
    ):
        kind.scope_completed(it, hold, scope)
    with pytest.raises(
        NotImplementedError, match=lacks + r"a rule for the failure of hold#1\[0\]$"
    ):
        kind.scope_failed(it, hold, scope, RunError(type="timeout"))
