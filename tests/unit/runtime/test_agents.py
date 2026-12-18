"""The calls of an agent step: the conversation of a model, tools, guardrails and approvals."""

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path

import pytest
from tests.unit.runtime.bench import (
    TEXT,
    VIAL,
    Bench,
    Package,
    code_skill,
    done,
    follows_the_interpreter,
    manifest,
    of,
    prepare,
    process,
    record,
    until,
)

from processgrid.adapters.memory import RecordedSkillResult, ScriptedSkills
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.ports import (
    ModelRequest,
    ModelResponse,
    SkillRequest,
    ToolCall,
    ToolResult,
    TypedError,
    Usage,
)
from processgrid.runtime.executor import Run
from processgrid.runtime.people import TaskError

MODEL: JsonObject = {
    "type": "model-provider",
    "configuration": {"provider": "example", "model": "example-2026-01-15"},
}
ENVIRONMENT: JsonObject = {"connections": {"assistant": {"connection": "model"}}}
BOOLEAN: JsonObject = {"pass": {"type": "boolean"}}
VERDICT = record(**BOOLEAN)


class Answers:
    """A model that gives the answers of a list in order, and keeps what it was asked."""

    def __init__(
        self,
        answers: Iterable[JsonValue | ModelResponse | BaseException],
        spoil: Callable[[JsonValue], None] | None = None,
    ) -> None:
        self._answers = list(answers)
        self._spoil = spoil
        self.requests: list[ModelRequest] = []

    def serves(self, provider: str) -> bool:
        return provider == "example"

    async def complete(self, request: ModelRequest) -> ModelResponse:
        self.requests.append(request)
        if self._spoil is not None and request.input is not ABSENT:
            self._spoil(request.input)
        answer = self._answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer if isinstance(answer, ModelResponse) else ModelResponse(output=answer)


def asks(*calls: tuple[str, JsonValue]) -> ModelResponse:
    """Return a response that asks for tools."""
    return ModelResponse(tool_calls=tuple(ToolCall(name, value) for name, value in calls))


def agent_package(
    *, skills: Iterable[str] = (), step: JsonObject | None = None, **policy: JsonValue
) -> Package:
    """Return a package whose process calls the agent ``judge``, which may call ``skills``."""
    names = list(skills)
    agent: JsonObject = {
        "description": "Judges a vial.",
        "model": {"connection": "assistant", "parameters": {"temperature": 0}},
        "instructions": {"file": "../prompts/judge.md"},
        "input": VIAL,
        "output": TEXT,
        "skills": [f"{name}@^1" for name in names],
        "policy": {"maxTurns": 5, **policy},
    }
    steps: JsonObject = {
        "judge": {
            "kind": "agent",
            "uses": "judge@^1",
            "with": "${ input }",
            "next": "done",
            **(step or {}),
        },
        "done": done("judge"),
    }
    environment = manifest("Environment", "bench", ENVIRONMENT, None)
    model = manifest("Connection", "model", MODEL, None)
    return Package(
        [
            manifest("Agent", "judge", agent),
            environment,
            model,
            process(steps),
            *(code_skill(name, effects=["network.write"]) for name in names),
            code_skill("inspect", output_type=VERDICT),
        ],
        files={"prompts/judge.md": "Judge the vial. Write ${ nothing }."},
    )


def test_the_first_turn_is_given_the_agent_and_its_input(tmp_path: Path) -> None:
    """I-AGENT-2, without an earlier turn, and C-APPLY-7 for ``call-model``."""
    deployment = prepare(agent_package(skills=["weigh"]), tmp_path)

    async def main() -> None:
        models = Answers(["fine"])
        bench = Bench(models=models)
        assert (await bench.final(await bench.start(deployment)))["output"] == "fine"
        (request,) = models.requests
        assert (request.caller, request.turn, request.attempt) == ("judge", 1, 1)
        assert request.key == "r1/judge#1/model-1"
        assert request.instructions == "Judge the vial. Write ${ nothing }."
        assert request.input == {"vial": "V-1"}
        assert request.output == TEXT
        assert request.parameters == {"temperature": 0}
        assert request.connection.provider == "example"
        assert request.connection.model == "example-2026-01-15"
        assert request.connection.endpoint is None
        assert await request.connection.credentials() is None
        (tool,) = request.tools
        assert (tool.name, tool.description, tool.input) == ("weigh", "Works.", VIAL)
        assert request.turns == ()
        follows_the_interpreter(deployment.manifests, await bench.history())

    asyncio.run(main())


def test_a_later_turn_is_given_every_earlier_one_with_its_results(tmp_path: Path) -> None:
    """I-AGENT-2: outputs, failures and refusals, in the order of the turns and of the calls.

    Turn 1 asks for three tools: one works, one fails, and one needs an approval that is refused.
    Turn 2 asks for a tool that the agent does not have, with arguments that are not valid, and for
    one whose approval is refused without a reason. Their results arrive in another order.
    """
    package = agent_package(
        skills=["weigh", "shake", "discard"], approvals=[{"effect": "money.move"}]
    )
    package.manifests[-2] = code_skill("discard", effects=["money.move"])
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        weighed = asyncio.Event()

        class Tools:
            def runs(self, package: str, name: str) -> bool:
                return bool(package and name)

            async def run(self, request: SkillRequest) -> JsonValue:
                if request.name == "weigh":
                    await weighed.wait()
                    return "12 g"
                weighed.set()
                raise TypedError("lab/stuck", "The shaker is stuck.", {"since": 3})

        vial: JsonObject = {"vial": "V-1"}
        models = Answers(
            [
                asks(("weigh", vial), ("shake", vial), ("discard", vial)),
                asks(("burn", vial), ("weigh", {"vial": 7}), ("discard", {"vial": "V-2"})),
                "settled",
            ]
        )
        bench = Bench(models=models, executors=[Tools()])
        run = await bench.start(deployment)

        async def refuse(reason: str | None) -> None:
            await until(lambda: bool(bench.executor.approvals(run)))
            (approval,) = bench.executor.approvals(run)
            assert (approval.skill, approval.effects) == ("discard", ("money.move",))
            await bench.executor.decide_approval(
                run, approval.id, granted=False, by="user:ada", reason=reason
            )

        await refuse("Keep the vial.")
        await refuse(None)
        assert (await bench.final(run))["output"] == "settled"

        first, second, third = models.requests
        assert first.turns == ()
        assert [(call.name, call.arguments) for call, _ in second.turns[0].calls] == [
            ("weigh", vial),
            ("shake", vial),
            ("discard", vial),
        ]
        assert [result for _, result in second.turns[0].calls] == [
            ToolResult(output="12 g"),
            ToolResult(
                error={
                    "type": "lab/stuck",
                    "message": "The shaker is stuck.",
                    "payload": {"since": 3},
                }
            ),
            ToolResult(error={"type": "approval-denied", "message": "Keep the vial."}),
        ]
        assert third.turns[0] == second.turns[0]
        assert [call.name for call, _ in third.turns[1].calls] == ["burn", "weigh", "discard"]
        assert [result for _, result in third.turns[1].calls] == [
            ToolResult(error={"type": "tool-not-allowed"}),
            ToolResult(error={"type": "input-invalid"}),
            ToolResult(error={"type": "approval-denied"}),
        ]
        assert (third.turn, third.key) == (3, "r1/judge#1/model-3")
        # Beside the turns, every turn is given the same.
        for name in ("caller", "parameters", "instructions", "input", "output", "tools"):
            assert getattr(first, name) == getattr(third, name)
        follows_the_interpreter(deployment.manifests, await bench.history())

    asyncio.run(main())


def test_the_conversation_is_that_of_one_activation(tmp_path: Path) -> None:
    """I-AGENT-2: a step entered twice has two conversations, and each sees its own turns."""
    package = agent_package(skills=["weigh"])
    again: JsonObject = {
        "judge": {
            "kind": "agent",
            "uses": "judge@^1",
            "with": "${ input }",
            "next": "second",
        },
        "second": {
            "kind": "agent",
            "uses": "judge@^1",
            "with": {"vial": "${ steps.judge.output }"},
            "next": "done",
        },
        "done": done("second"),
    }
    package.manifests[3] = process(again)
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        vial: JsonObject = {"vial": "V-1"}
        models = Answers([asks(("weigh", vial)), "one", asks(("weigh", vial)), "two"])
        results = [RecordedSkillResult(skill="weigh", output=text) for text in ("1 g", "2 g")]
        bench = Bench(models=models, executors=[ScriptedSkills(results)])
        assert (await bench.final(await bench.start(deployment)))["output"] == "two"
        assert models.requests[2].turns == ()
        assert models.requests[2].input == {"vial": "one"}
        ((_, result),) = models.requests[3].turns[0].calls
        assert result == ToolResult(output="2 g")

    asyncio.run(main())


def test_a_turn_that_was_tried_again_is_in_the_conversation_once(tmp_path: Path) -> None:
    """I-AGENT-2: an output that is not valid is no response of the turn, its retry is."""
    step: JsonObject = {"retry": {"maxAttempts": 3}}
    deployment = prepare(agent_package(skills=["weigh"], step=step), tmp_path)

    async def main() -> None:
        models = Answers([7, TypedError("unavailable"), asks(("weigh", {"vial": "a"})), "fine"])
        results = [RecordedSkillResult(skill="weigh", output="1 g")]
        bench = Bench(models=models, executors=[ScriptedSkills(results)])
        assert (await bench.final(await bench.start(deployment)))["output"] == "fine"
        assert [(r.turn, r.attempt, len(r.turns)) for r in models.requests] == [
            (1, 1, 0),
            (1, 2, 0),
            (1, 3, 0),
            (2, 1, 1),
        ]
        # A retry is the same call.
        assert len({request.key for request in models.requests[:3]}) == 1

    asyncio.run(main())


@pytest.mark.parametrize(
    ("answer", "kind", "message"),
    [
        (ModelResponse(), "execution-failed", "neither an output nor tool calls"),
        (
            ModelResponse(output="x", tool_calls=(ToolCall("weigh", {}),)),
            "execution-failed",
            "neither an output nor tool calls, or both",
        ),
        (ModelResponse(output="x", usage=Usage(-1, 0)), "execution-failed", "answered badly"),
        (asks(("", {})), "execution-failed", "answered badly"),
        (asks((5, {})), "execution-failed", ""),  # type: ignore[arg-type]  # as it may come
        (asks(("a\ud800", {})), "output-invalid", "a string with a lone surrogate"),
        (asks(("weigh", {"x": float("nan")})), "output-invalid", "is not finite"),  # type: ignore[dict-item]
        (asks(*[("weigh", 1)] * 20_000), "output-invalid", "more than 50000 values"),
        (
            ModelResponse(output="x", usage=Usage(1, 1, {"amount": float("nan")})),  # type: ignore[dict-item]
            "output-invalid",
            "is not finite",
        ),
        (ModelResponse(output="x", usage=Usage(1.5, 1)), "execution-failed", "badly"),  # type: ignore[arg-type]
        (ModelResponse(output="x", usage=None), "execution-failed", "AttributeError"),  # type: ignore[arg-type]
        (ValueError("no route"), "execution-failed", "ValueError: no route"),
        (asyncio.CancelledError(), "execution-failed", "cancelled itself"),
        (TypedError("unavailable", "Busy."), "unavailable", "Busy."),
    ],
)
def test_a_bad_answer_of_a_model_fails_the_call(
    answer: ModelResponse | BaseException, kind: str, message: str, tmp_path: Path
) -> None:
    """E-HIST-8: exactly one of an output and tool calls; and a crash is a typed failure."""
    deployment = prepare(agent_package(), tmp_path)

    async def main() -> None:
        bench = Bench(models=Answers([answer]))
        error = (await bench.final(await bench.start(deployment)))["error"]
        assert isinstance(error, dict)
        assert error["type"] == kind
        assert message in str(error["message"])
        assert len(of(await bench.history(), "agent.model-call-failed")) == 1

    asyncio.run(main())


def test_the_cost_is_accounted_in_the_currency_of_the_budget(tmp_path: Path) -> None:
    budget: JsonObject = {"cost": {"amount": 10, "currency": "EUR"}}
    deployment = prepare(agent_package(skills=["weigh"], budget=budget), tmp_path)

    async def main() -> None:
        def costs(currency: str) -> Usage:
            return Usage(5, 7, {"amount": 10, "currency": currency})

        ask = replace(asks(("weigh", {"vial": "a"})), usage=costs("EUR"))
        bench = Bench(
            models=Answers([ask, ModelResponse(output="x", usage=costs("USD")), "x"]),
            executors=[ScriptedSkills([RecordedSkillResult(skill="weigh", output="1 g")])],
        )
        final = await bench.final(await bench.start(deployment))
        assert final["error"] == {"type": "budget-exceeded"}
        usage = of(await bench.history(), "agent.model-call-completed")[0]["usage"]
        cost: JsonObject = {"amount": 10, "currency": "EUR"}
        assert usage == {"inputTokens": 5, "outputTokens": 7, "cost": cost}
        for run in ("r2", "r3"):
            error = (await bench.final(await bench.start(deployment, run=run)))["error"]
            assert isinstance(error, dict)
            assert "reports no cost in EUR" in str(error["message"])

    asyncio.run(main())


def guarded(*, approvals: bool = False) -> Package:
    named: list[JsonValue] = [{"effect": "network.write"}] if approvals else []
    package = agent_package(
        guardrails=[{"check": "input", "uses": "inspect@^1"}],
        approvals=named,
        step={},
    )
    package.manifests[-1] = code_skill("inspect", output_type=VERDICT, effects=["network.write"])
    return package


@pytest.mark.parametrize(
    ("result", "kind"),
    [
        (RecordedSkillResult(skill="inspect", output={"pass": True}), None),
        (RecordedSkillResult(skill="inspect", output={"pass": False}), "guardrail-failed"),
        (RecordedSkillResult(skill="inspect", output={"pass": "no"}), "output-invalid"),
        (RecordedSkillResult(skill="inspect", error={"type": "unavailable"}), "unavailable"),
    ],
)
def test_a_guardrail_gives_a_verdict(
    result: RecordedSkillResult, kind: str | None, tmp_path: Path
) -> None:
    """E-HIST-8 for a verdict, and C-APPLY-7 for ``call-guardrail``."""
    deployment = prepare(guarded(), tmp_path)

    async def main() -> None:
        bench = Bench(models=Answers(["fine"]), executors=[ScriptedSkills([result])])
        final = await bench.final(await bench.start(deployment))
        error = final.get("error")
        assert (error["type"] if isinstance(error, dict) else None) == kind
        history = await bench.history()
        failed = kind in ("output-invalid", "unavailable")
        assert len(of(history, "agent.guardrail-failed")) == int(failed)
        assert len(of(history, "agent.guardrail-completed")) == int(not failed)
        follows_the_interpreter(deployment.manifests, history)

    asyncio.run(main())


def test_an_approval_is_decided_once_by_somebody_who_exists(tmp_path: Path) -> None:
    """C-APPLY-7 for ``request-approval``, and E-HIST-7 for the decision."""
    package = guarded(approvals=True)
    listed: JsonObject = {**ENVIRONMENT, "principals": ["user:ada"]}
    package.manifests[1] = manifest("Environment", "bench", listed, None)
    deployment = prepare(package, tmp_path)

    async def main() -> None:
        skills = ScriptedSkills([RecordedSkillResult(skill="inspect", output={"pass": True})])
        bench = Bench(models=Answers(["fine"]), executors=[skills])
        run = await bench.start(deployment)
        (approval,) = bench.executor.approvals(run)
        assert approval.id == "judge#1/guardrail-input-0"
        assert approval.arguments == {"vial": "V-1"}

        async def decide(run: Run, identifier: str, by: str) -> None:
            await bench.executor.decide_approval(
                run, identifier, granted=True, by=by, reason="ignored"
            )

        with pytest.raises(TaskError, match="'user:bob' does not exist in the environment"):
            await decide(run, approval.id, "user:bob")
        with pytest.raises(TaskError, match=r"no open approval 'judge#1/tool-1\.0'"):
            await decide(run, "judge#1/tool-1.0", "user:ada")
        await decide(run, approval.id, "user:ada")
        with pytest.raises(TaskError, match="no open approval"):
            await decide(run, approval.id, "user:ada")
        assert (await bench.final(run))["output"] == "fine"
        granted = of(await bench.history(), "agent.approval-granted")
        assert [event["by"] for event in granted] == ["user:ada"]

    asyncio.run(main())


def test_outstanding_calls_of_an_agent_are_made_again_after_a_restart(tmp_path: Path) -> None:
    """C-APPLY-8 and I-AGENT-12: the call that waits, with its key, and no call that is done."""
    deployment = prepare(agent_package(skills=["weigh", "shake"]), tmp_path)

    async def main() -> None:
        class Tools:
            def __init__(self, *, shakes: bool) -> None:
                self.shakes = shakes
                self.keys: list[str] = []

            def runs(self, package: str, name: str) -> bool:
                return bool(package and name)

            async def run(self, request: SkillRequest) -> JsonValue:
                self.keys.append(request.call.key)
                if request.name == "shake" and not self.shakes:
                    await asyncio.Event().wait()
                return request.name

        vial: JsonObject = {"vial": "V-1"}
        tools = Tools(shakes=False)
        first = Bench(models=Answers([asks(("weigh", vial), ("shake", vial))]), executors=[tools])
        run = await first.start(deployment)
        await until(lambda: any(e.type == "agent.tool-call-completed" for e in run.events))
        await first.executor.close()

        again, models = Tools(shakes=True), Answers(["fine"])
        second = Bench(models=models, executors=[again], store=first.store)
        await second.executor.resume(deployment, "r1")
        assert (await second.final(second.executor.run("r1")))["output"] == "fine"
        assert tools.keys == ["r1/judge#1/tool-1.0", "r1/judge#1/tool-1.1"]
        assert again.keys == ["r1/judge#1/tool-1.1"]
        assert len(models.requests) == 1
        assert [r.output for _, r in models.requests[0].turns[0].calls] == ["weigh", "shake"]

    asyncio.run(main())
