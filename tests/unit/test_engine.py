"""The embedded engine, as a program uses it: ``processgrid.Engine`` and ``processgrid.sync``."""

import ast
import asyncio
import subprocess
import sys
import threading
from collections.abc import Awaitable, Callable
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING, cast

import pytest
from tests.unit.runtime.bench import (
    NUMBER,
    Package,
    call,
    code_skill,
    done,
    of,
    process,
    quiet,
    record,
    types,
    within,
)
from tests.unit.runtime.test_agents import Answers, agent_package, asks
from tests.unit.runtime.test_people import YES, asking
from tests.unit.runtime.test_redaction import HEAD, PASSWORD, SECRETS, secretive

import processgrid
from processgrid import (
    Engine,
    EngineError,
    InvalidInputError,
    InvalidPackageError,
    PathError,
    RunCancelledError,
    RunFailedError,
    TaskError,
)
from processgrid import sync as blocking
from processgrid.adapters.memory import MemorySecrets
from processgrid.core.schema.regex import MAX_PROGRAM, PatternTooLargeError

if TYPE_CHECKING:
    from processgrid.core._json import JsonObject

EXAMPLES = Path(__file__).resolve().parents[2] / "examples" / "quotes"
WEIGH = "def weigh(sample):\n    return sample['vial'] + '!'\n"
VIAL = {"vial": "V-1"}


def nested() -> object:
    """Return more nesting than any reader of it could follow."""
    value: object = 1
    for _ in range(5000):
        value = [value]
    return value


def weighing(package: str = "lab", name: str = "check") -> Package:
    steps: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    return Package([code_skill("weigh"), process(steps, name=name)], WEIGH, name=package)


def use(work: Callable[[Engine], Awaitable[None]], engine: Engine | None = None) -> None:
    """Do ``work`` with an engine, which is closed afterwards."""

    async def main() -> None:
        async with engine or Engine() as found:
            await within(work(found), 20)
            await found.close()
        assert len(asyncio.all_tasks()) == 1

    asyncio.run(main())


@pytest.mark.parametrize("name", ["quote.py", "quote_sync.py"])
def test_the_examples_take_twenty_lines(name: str) -> None:
    """A process with a ``code`` skill, a ``branch`` and a ``map``, through both APIs."""
    source = (EXAMPLES / name).read_text()
    docstring = ast.parse(source).body[0].end_lineno
    assert docstring is not None
    lines = [line for line in source.splitlines()[docstring:] if line.strip()]
    assert len(lines) <= 20
    found = subprocess.run(  # noqa: S603 - the example itself
        [sys.executable, str(EXAMPLES / name)], capture_output=True, text=True, check=True
    )
    assert found.stdout == "{'discount': False, 'prices': [75, 25]}\n"


def test_what_is_exported_has_a_docstring() -> None:
    assert processgrid.__all__ == sorted(processgrid.__all__, key=lambda n: (n == "skill", n))
    for name in processgrid.__all__:
        assert getattr(processgrid, name).__doc__, name
    public = {name for name in vars(Engine) if not name.startswith("_")}
    assert public == {name for name in vars(blocking.Engine) if not name.startswith("_")}
    for kind in (Engine, blocking.Engine):
        assert all(getattr(kind, name).__doc__ for name in public)


def test_the_exports_are_loaded_when_they_are_used() -> None:
    """The core is imported without the runtime, and each name comes from where the source says."""
    code = (
        "import sys, processgrid.core.canonical\n"
        "assert not {'asyncio', 'processgrid.runtime'} & sys.modules.keys()\n"
        "import processgrid\n"
        "assert set(processgrid.__all__) <= set(dir(processgrid))\n"
        "from processgrid import *\n"
        "assert Engine is processgrid.Engine\n"
    )
    subprocess.run([sys.executable, "-c", code], check=True)  # noqa: S603 - fixed code
    with pytest.raises(AttributeError, match="has no attribute 'Motor'"):
        getattr(processgrid, "Motor")  # noqa: B009 - a type checker knows that it is not there
    tree = ast.parse(Path(processgrid.__file__).read_text())
    written = {
        alias.name: (node.module or "").removeprefix("processgrid.")
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and (node.module or "").startswith("processgrid.")
        for alias in node.names
    }
    table = {
        name: module for module, names in vars(processgrid)["_MODULES"].items() for name in names
    }
    assert table == written
    assert sorted(table) == sorted(processgrid.__all__)


def test_a_process_is_named_with_its_package_and_its_version(tmp_path: Path) -> None:
    roots = [weighing(name).write(tmp_path) for name in ("lab", "other")]

    async def work(engine: Engine) -> None:
        with pytest.raises(LookupError, match="no package that was loaded has the process"):
            await engine.start("check", VIAL)
        await engine.load(roots[0])
        for name in ("check", "lab/check", "check@1.0.0", "lab/check@1.0.0"):
            assert await engine.result(await engine.start(name, VIAL)) == "V-1!"
        await engine.load(roots[1])
        with pytest.raises(LookupError, match="several packages have the process 'check'"):
            await engine.start("check", VIAL)
        assert await engine.result(await engine.start("other/check", VIAL)) == "V-1!"
        for name in ("check@2.0.0", "third/check", "lab/weigh"):
            with pytest.raises(LookupError):
                await engine.start(name, VIAL)
        with pytest.raises(LookupError, match="the engine has no run 'r1'"):
            await engine.result("r1")

    use(work)


def test_nothing_runs_before_everything_was_validated(tmp_path: Path) -> None:
    """A package that is not valid is refused with its diagnostics, and so is an input."""
    ran = tmp_path / "ran"
    package = weighing()
    package.code = f"import pathlib\n\npathlib.Path({str(ran)!r}).touch()\n{WEIGH}"
    root = package.write(tmp_path)
    broken = Package([process({"weigh": call("weigh"), "done": done("weigh")})], name="broken")
    broken.write(tmp_path)

    async def work(engine: Engine) -> None:
        with pytest.raises(InvalidPackageError) as refused:
            await engine.load(tmp_path / "broken")
        assert [found.code for found in refused.value.diagnostics] == ["PGV015"]
        with pytest.raises(PathError):
            await engine.load(tmp_path)
        await engine.load(root)
        for wrong in (None, {"vial": 1}, {"vial": {1}}, {"vial": "a", "more": 1}):
            with pytest.raises(InvalidInputError):
                await engine.start("check", wrong)
        assert not ran.exists()
        await engine.result(await engine.start("check", VIAL))
        assert ran.exists()

    use(work)


def test_a_process_that_this_engine_cannot_run_is_refused(tmp_path: Path) -> None:
    root = agent_package().write(tmp_path)

    async def without(engine: Engine) -> None:
        await engine.load(root, environment="bench")
        with pytest.raises(InvalidPackageError, match="cannot be run here") as refused:
            await engine.start("check", VIAL)
        assert [found.code for found in refused.value.diagnostics] == ["PGV042"]

    async def with_model(engine: Engine) -> None:
        await engine.load(str(root))
        assert await engine.result(await engine.start("check", VIAL)) == "fine"

    use(without)
    use(with_model, Engine(models=Answers(["fine"])))


def test_how_a_run_ends(tmp_path: Path) -> None:
    package = weighing()
    package.code = "from processgrid import TypedError\n\ndef weigh(i):\n"
    package.code += "    raise TypedError('lab/broken', 'It broke.', {'at': 1})\n"
    root = package.write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(root)
        with pytest.raises(RunFailedError, match="failed: lab/broken: It broke") as failed:
            await engine.result(await engine.start("check", VIAL))
        assert (failed.value.error.type, failed.value.error.payload) == ("lab/broken", {"at": 1})

    use(work)


def test_a_process_without_an_input_is_started_with_none(tmp_path: Path) -> None:
    ends: JsonObject = {"done": {"kind": "end", "output": 1}}
    root = Package([process(ends, input_type=record(), output_type=NUMBER)]).write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(root)
        empty: JsonObject = {}
        for given in (None, empty):
            run = await engine.start("check", given)
            assert await engine.result(run) == 1
        assert (await engine.history(run))[0]["input"] == {}
        with pytest.raises(InvalidInputError):
            await engine.start("check", {"a": 1})

    use(work)


def test_an_input_type_whose_pattern_is_beyond_the_bound_is_an_error_of_the_engine(
    tmp_path: Path,
) -> None:
    beyond = f"^(?:ab){{{MAX_PROGRAM // 2 + 1}}}$"
    ends: JsonObject = {"done": {"kind": "end", "output": 1}}
    typed = record(code={"type": "string", "pattern": beyond})
    root = Package([process(ends, input_type=typed, output_type=NUMBER)]).write(tmp_path)

    async def work(engine: Engine) -> None:
        # The pattern is portable: the package is valid. Only matching it meets the bound, and
        # the input is neither accepted nor refused as invalid.
        await engine.load(root)
        with pytest.raises(PatternTooLargeError, match=f"more than {MAX_PROGRAM} instructions"):
            await engine.start("check", {"code": "ab"})

    use(work)


def waiting() -> Package:
    steps: JsonObject = {
        "wait": {
            "kind": "wait",
            "until": {"type": "signal", "signal": "go-on"},
            "next": "done",
        },
        "done": {"kind": "end", "output": "went on"},
    }
    return Package([process(steps)])


def test_signals_and_cancellation(tmp_path: Path) -> None:
    root = waiting().write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(root)
        run = await engine.start("check", VIAL)
        await engine.settled(run)
        assert await engine.tasks(run) == []
        with pytest.raises(ValueError, match="/by"):
            await engine.signal(run, "go-on", by="somebody")
        assert await engine.signal(run, "go-on", {"a": 1}, by="user:ada")
        assert await engine.result(run) == "went on"
        await engine.settled(run)
        assert not await engine.signal(run, "go-on")
        assert not await engine.cancel(run)
        received = of(await engine.history(run), "signal.received")
        assert [(event["by"], event["payload"]) for event in received] == [("user:ada", {"a": 1})]

        run = await engine.start("check", VIAL)
        assert await engine.cancel(run, reason="Not needed.", by="user:ada")
        with pytest.raises(RunCancelledError, match="was cancelled: Not needed") as cancelled:
            await engine.result(run)
        assert cancelled.value.reason == "Not needed."
        run = await engine.start("check", VIAL)
        await engine.cancel(run)
        with pytest.raises(RunCancelledError, match=r"was cancelled$"):
            await engine.result(run)

    use(work)


@pytest.mark.parametrize(
    "payload",
    [float("nan"), {"x": object()}, {"x": ["\ud800"]}, {"\ud800": 1}, nested(), [0] * 60000],
)
def test_a_bad_signal_is_a_mistake_of_its_sender(tmp_path: Path, payload: object) -> None:
    """The sender is told, and the run goes on: ``False`` would say that it has ended."""
    root = waiting().write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(root)
        run = await engine.start("check", VIAL)
        before = await engine.history(run)
        with pytest.raises(ValueError, match=r"the payload of signal.received holds"):
            await engine.signal(run, "go-on", payload)  # type: ignore[arg-type]
        assert await engine.history(run) == before
        assert await engine.signal(run, "go-on", (1, 2.5))  # type: ignore[arg-type]
        assert await engine.result(run) == "went on"
        with pytest.raises(ValueError, match="holds"):
            await engine.signal(run, "go-on", payload)  # type: ignore[arg-type]

    use(work)


def test_what_a_caller_says_is_looked_at_first(tmp_path: Path) -> None:
    """A lone surrogate, or what is no text, reaches no history, whichever call it is in."""
    root = asking().write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(root)
        run = await engine.start("check", VIAL)
        await engine.settled(run)
        (task,) = await engine.tasks(run)
        for bad in ("user:\ud800", 5, ["user:ada"], object()):
            by: str = bad  # type: ignore[assignment]  # as a caller without types may have it
            for refused in (
                engine.signal(run, by),
                engine.signal(run, "go-on", by=by),
                engine.cancel(run, reason=by),
                engine.cancel(run, by=by),
                engine.answer_task(task, YES, by=by),
                engine.answer_task(task, {"approved": object()}, by="user:bob"),
                engine.claim_task(task, by=by),
                engine.claim_task(replace(task, id=by), by="user:ada"),
                engine.delegate_task(task, by=by, to="user:bob"),
                engine.delegate_task(task, by="user:ada", to=by),
            ):
                with pytest.raises(ValueError, match=r"holds|/"):
                    await refused
        assert types(await engine.history(run))[-1] == "human-task.created"
        await engine.answer_task(task, YES, by="user:ada")
        assert await engine.result(run) == "true"

    use(work, Engine(groups={"user:ada": ["group:managers"]}))


def test_a_decision_is_looked_at_first(tmp_path: Path) -> None:
    root = agent_package(skills=["weigh"], approvals=[{"effect": "network.write"}])
    root.code = WEIGH
    path = root.write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(path)
        run = await engine.start("check", VIAL)
        await engine.settled(run)
        (approval,) = await engine.approvals(run)
        for granted in (True, False):
            for by, reason in (("user:ada", "\ud800"), ("user:\ud800", None)):
                with pytest.raises(ValueError, match="holds a string with a lone surrogate"):
                    await engine.decide_approval(approval, granted=granted, by=by, reason=reason)
        await engine.decide_approval(approval, granted=True, by="user:ada", reason="Why not.")
        assert await engine.result(run) == "fine"

    use(work, Engine(models=Answers([asks(("weigh", {"vial": "V-1"})), "fine"])))


def test_groups_that_cannot_be_read_break_no_run(tmp_path: Path) -> None:
    """The mistake is raised to who answers, and the run goes on."""
    root = asking().write(tmp_path)
    groups: dict[str, list[str]] = {"user:ada": 5}  # type: ignore[dict-item]

    async def work(engine: Engine) -> None:
        await engine.load(root)
        run = await engine.start("check", VIAL)
        await engine.settled(run)
        (task,) = await engine.tasks(run)
        with pytest.raises(TypeError):
            await engine.answer_task(task, YES, by="user:ada")
        await engine.answer_task(task, YES, by="user:cleo")
        assert await engine.result(run) == "true"

    use(work, Engine(groups=groups))


def test_an_input_that_is_none_without_a_secret(tmp_path: Path) -> None:
    """A secret that a run resolved is replaced in the next input too, which may be of no type."""
    package = secretive(f"{HEAD}    return {{}}\n", record())
    short: JsonObject = {"type": "string", "maxLength": 12}
    steps: JsonObject = {"weigh": call("weigh"), "done": {"kind": "end", "output": "x"}}
    package.manifests[-1] = process(steps, input_type=record(vial=short))
    root = package.write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(root)
        assert await engine.result(await engine.start("check", VIAL)) == "x"
        with pytest.raises(InvalidInputError):
            await engine.start("check", {"vial": PASSWORD})

    use(work, Engine(secrets=MemorySecrets(SECRETS)))


def test_a_task_is_answered(tmp_path: Path) -> None:
    root = asking().write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(root)
        run = await engine.start("check", VIAL)
        waiter = asyncio.create_task(engine.result(run))
        await engine.settled(run)
        (task,) = await engine.tasks(run)
        with pytest.raises(TaskError):
            await engine.answer_task(task, YES, by="user:bob")
        await engine.claim_task(task, by="user:ada")
        await engine.delegate_task(task, by="user:ada", to="user:bob")
        await engine.answer_task(task, YES, by="user:bob")
        assert await waiter == "true"
        assert await engine.approvals(run) == []

    use(work, Engine(groups={"user:ada": ["group:managers"]}))


def test_waiting_for_a_run_does_not_hold_up_another(tmp_path: Path) -> None:
    """A caller that gives up waiting changes nothing of the run."""
    root = waiting().write(tmp_path)

    async def work(engine: Engine) -> None:
        await engine.load(root)
        run = await engine.start("check", VIAL)
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(engine.result(run), 0.01)
        await quiet()
        assert types(await engine.history(run))[-1] == "step.scheduled"
        await engine.signal(run, "go-on")
        assert await engine.result(run) == "went on"

    use(work)


def test_an_engine_stays_in_its_event_loop() -> None:
    engine = Engine()
    asyncio.run(engine.close())
    with pytest.raises(EngineError, match="another event loop"):
        asyncio.run(engine.close())


# --- Without an event loop -----------------------------------------------------------------------


def test_the_blocking_engine(tmp_path: Path) -> None:
    asks, weighs = asking().write(tmp_path), weighing("scale", name="weigh-it").write(tmp_path)
    with blocking.Engine(groups={"user:ada": ["group:managers"]}) as engine:
        engine.load(asks)
        engine.load(weighs)
        assert engine.result(engine.start("weigh-it", VIAL)) == "V-1!"
        run = engine.start("check", VIAL)
        engine.settled(run)
        (task,) = engine.tasks(run)
        engine.claim_task(task, by="user:ada")
        engine.delegate_task(task, by="user:ada", to="user:bob")
        engine.answer_task(task, YES, by="user:bob")
        assert engine.result(run) == "true"
        assert not engine.signal(run, "go-on")
        assert engine.approvals(run) == []
        assert types(engine.history(run))[0] == "run.started"
        cancelled = engine.start("check", VIAL)
        assert engine.cancel(cancelled)
        with pytest.raises(RunCancelledError):
            engine.result(cancelled)
    engine.close()
    with pytest.raises(EngineError, match="the engine was closed"):
        engine.tasks(run)
    assert not any(each.name == "processgrid" for each in threading.enumerate())


def test_the_blocking_engine_in_a_running_event_loop(tmp_path: Path) -> None:
    """As in a notebook: the call works, and holds the loop up until it returns."""
    root = weighing().write(tmp_path)

    async def main() -> object:
        with blocking.Engine() as engine:
            engine.load(root)
            return engine.result(engine.start("check", VIAL))

    assert asyncio.run(main()) == "V-1!"


def test_a_skill_in_the_loop_of_the_blocking_engine_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It would wait for itself; a plain function runs in a thread of its own and may wait."""
    for define, outcome in (("async def", "cannot wait for the engine"), ("def", None)):
        package = weighing("lab" if outcome else "other")
        # The code of one digest runs once in a process: the engine is looked up at each call.
        package.code = (
            f"{define} weigh(i):\n    import held\n\n    return str(held.ENGINE.tasks('x'))\n"
        )
        root = package.write(tmp_path)
        with blocking.Engine() as engine:
            engine.load(root)
            held = ModuleType("held")
            vars(held)["ENGINE"] = engine
            monkeypatch.setitem(sys.modules, "held", held)
            run = engine.start("check", VIAL)
            with pytest.raises(RunFailedError, match=outcome or "has no run 'x'"):
                engine.result(run)


LISTED = "def weigh(sample):\n    return {'weights': [1, 2]}\n"
FAILING = (
    "from processgrid import TypedError\n\ndef weigh(sample):\n"
    "    raise TypedError('lab/broken', None, {'weights': [1, 2]})\n"
)


def spoil(value: object) -> None:
    """Change a JSON object everywhere in it."""
    assert isinstance(value, dict)
    found = cast("JsonObject", value)
    weights = found["weights"]
    assert isinstance(weights, list)
    weights.append(3)
    found["more"] = 1


def listing(code: str) -> Package:
    weights = record(weights={"type": "array", "items": NUMBER})
    steps: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    skill = code_skill("weigh", output_type=weights)
    return Package([skill, process(steps, output_type=weights)], code)


def test_a_caller_cannot_change_how_a_run_ended(tmp_path: Path) -> None:
    """Every read is that of the recorded outcome, whatever was done with the one before."""
    completes = listing(LISTED).write(tmp_path / "completes")
    fails = listing(FAILING).write(tmp_path / "fails")

    async def work(engine: Engine) -> None:
        await engine.load(completes)
        run = await engine.start("check", VIAL)
        spoil(await engine.result(run))
        assert await engine.result(run) == {"weights": [1, 2]}
        assert (await engine.history(run))[-1]["output"] == {"weights": [1, 2]}
        await engine.load(fails)
        run = await engine.start("check", VIAL)
        for spoiled in (True, False):
            with pytest.raises(RunFailedError) as failed:
                await engine.result(run)
            assert failed.value.error.payload == {"weights": [1, 2]}
            if spoiled:
                spoil(failed.value.error.payload)

    use(work)
    with blocking.Engine() as engine:
        engine.load(completes)
        run = engine.start("check", VIAL)
        spoil(engine.result(run))
        assert engine.result(run) == {"weights": [1, 2]}


def test_a_caller_cannot_change_what_people_are_asked(tmp_path: Path) -> None:
    """The form of a task, and the arguments of a call that waits for an approval."""
    root = asking().write(tmp_path / "task")
    agent = agent_package(skills=["weigh"], approvals=[{"effect": "network.write"}])
    agent.code = WEIGH

    async def tasks(engine: Engine) -> None:
        await engine.load(root)
        run = await engine.start("check", VIAL)
        await engine.settled(run)
        [task] = await engine.tasks(run)
        form = deepcopy(task.form)
        assert isinstance(task.form, dict)
        task.form.clear()
        assert (await engine.tasks(run))[0].form == form

    async def approvals(engine: Engine) -> None:
        await engine.load(agent.write(tmp_path / "approval"))
        run = await engine.start("check", VIAL)
        await engine.settled(run)
        [approval] = await engine.approvals(run)
        assert isinstance(approval.arguments, dict)
        approval.arguments["vial"] = "V-2"
        assert (await engine.approvals(run))[0].arguments == VIAL

    use(tasks)
    use(approvals, Engine(models=Answers([asks(("weigh", {"vial": "V-1"}))])))
