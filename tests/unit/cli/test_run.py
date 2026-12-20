"""``pg run``, and the worked packages of the specification run end to end.

The two packages come from the release archive. What models, the skills of other runtimes and
people say in each run is in ``tests/data/worked/``; nothing is asked for real.
"""

import asyncio
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from tests.unit.release import unpack
from tests.unit.runtime.bench import Package, call, code_skill, done, process, record
from tests.unit.runtime.test_agents import agent_package
from tests.unit.test_engine import WEIGH, weighing

from processgrid import Engine, RunFailedError
from processgrid.adapters.memory import ScriptedModels, ScriptedSkills
from processgrid.cli.main import main
from processgrid.cli.recordings import Recordings, read_recordings, read_value
from processgrid.cli.report import dump_json
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, read_yaml

DATA = Path(__file__).resolve().parents[2] / "data" / "worked"
ROUTINE: JsonObject = {
    "requestNumber": "LR-2026-00102",
    "category": "routine-analysis",
    "urgent": False,
    "reply": {
        "subject": "Your request LR-2026-00102",
        "body": "We registered your request as LR-2026-00102. Sample S-100103 is too small: at"
        " least 100 g of soil are needed. Please send more of it. The quote for both samples is"
        " EUR 180.00.",
    },
}
URGENT: JsonObject = {
    "requestNumber": "LR-2026-00103",
    "category": "urgent-analysis",
    "urgent": True,
    "reply": {
        "subject": "Your urgent request LR-2026-00103",
        "body": "We registered your request as LR-2026-00103 and handle it as urgent. Your sample"
        " was accepted. The quote, with the surcharge for urgent work, is EUR 187.50.",
    },
}
OUT_OF_SCOPE: JsonObject = {
    "type": "request-out-of-scope",
    "message": "Request R-000104 asks for nothing the laboratory analyses.",
    "payload": {"reason": "The request asks for a valuation, not for an analysis."},
}
REFUSED: JsonObject = {
    "type": "reply-not-written",
    "message": "No reply to R-000102 passed its check.",
}

ROUTES: list[tuple[str, str, str | None, JsonObject]] = [
    ("routine", "routine", None, ROUTINE),
    ("urgent", "urgent", "urgent", URGENT),
    ("out-of-scope", "out-of-scope", None, {"error": OUT_OF_SCOPE}),
    ("routine", "refused-reply", None, {"error": REFUSED}),
]
"""The input, the responses, the answers and the result of each run."""


@pytest.fixture(scope="module")
def packages(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return the directory of the two worked packages."""
    return unpack("examples/packages", tmp_path_factory.mktemp("packages"))


def mapping(value: JsonValue) -> JsonObject:
    assert isinstance(value, dict)
    return value


def pg(capsys: pytest.CaptureFixture[str], *argv: object) -> tuple[int, JsonValue, str]:
    """Run ``pg run`` and return its code, the JSON data it printed, and its errors."""
    code = main(["run", *map(str, argv)])
    captured = capsys.readouterr()
    result: JsonValue = json.loads(captured.out) if captured.out else None
    return code, result, captured.err


def files(given: str, responses: str | Path | None, answers: str | None = None) -> list[object]:
    """Return the options that name the worked data."""
    found: list[object] = ["--input", DATA / f"{given}.input.json"]
    if responses is not None:
        path = responses if isinstance(responses, Path) else DATA / f"{responses}.responses.yaml"
        found += ["--responses", path]
    return found + ([] if answers is None else ["--answers", DATA / f"{answers}.answers.yaml"])


async def through_the_api(packages: Path, given: str, recordings: Recordings) -> JsonValue:
    """Run the worked process with ``processgrid.Engine``, as a program does."""
    models = ScriptedModels(recordings.models)
    skills = ScriptedSkills(recordings.skills)
    async with Engine(models=models, executors=[skills]) as engine:
        await engine.load(packages / "sample-reception")
        run = await engine.start("sample-request", read_value(str(DATA / f"{given}.input.json")))
        for answer in recordings.tasks:
            await engine.settled(run)
            (task,) = await engine.tasks(run)
            await engine.answer_task(task, answer.answer, by=answer.by)
        try:
            output = await engine.result(run)
        except RunFailedError as failed:
            error: JsonObject = {"type": failed.error.type, "message": failed.error.message}
            if isinstance(failed.error.payload, dict):
                error["payload"] = failed.error.payload
            return {"error": error}
        assert not models.left
        assert not skills.left
        return output


@pytest.mark.parametrize("route", ROUTES, ids=lambda route: route[1])
def test_the_worked_packages_run_to_their_end(
    packages: Path,
    capsys: pytest.CaptureFixture[str],
    route: tuple[str, str, str | None, JsonObject],
) -> None:
    """Both packages take part: the first step is a skill of ``lab-records``."""
    given, responses, answers, expected = route
    worked = packages / "sample-reception"
    options = files(given, responses, answers)
    failed = "error" in expected
    assert pg(capsys, worked, "sample-request", *options) == (int(failed), expected, "")
    recordings = read_recordings(
        str(DATA / f"{responses}.responses.yaml"),
        None if answers is None else str(DATA / f"{answers}.answers.yaml"),
    )
    result = asyncio.run(through_the_api(packages, given, recordings))
    assert result == expected


def test_the_outputs_are_of_the_output_type_of_the_process(packages: Path) -> None:
    """Checked by ``jsonschema``, with the definitions of the schema file written into the type."""
    reception = packages / "sample-reception"
    reading = read_yaml((reception / "processes/sample-request.yaml").read_bytes())
    assert isinstance(reading, Parsed)
    text = dump_json(reading.value).replace("../types/request.schema.json#", "#")
    schema = json.loads(text)["spec"]["output"]
    types = json.loads((reception / "types/request.schema.json").read_bytes())
    validator = Draft202012Validator({**schema, "$defs": types["$defs"]})

    def errors(output: JsonObject) -> int:
        # As in tests.unit.cli.disk: the stub's second overload makes the member partly unknown.
        found = validator.iter_errors(json.loads(dump_json(output)))  # pyright: ignore[reportUnknownMemberType]
        return len(list(found))

    assert errors(ROUTINE) == errors(URGENT) == 0
    assert errors({**ROUTINE, "category": "other"}) == 1


def test_a_missing_answer_ends_the_run(
    packages: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """Nobody is waited for: no answer, a refused answer and an answer that is not of the form."""
    worked = packages / "sample-reception"
    code, result, _ = pg(capsys, worked, "sample-request", *files("urgent", "urgent"))
    why = "No answer is given for the task of the step 'approveUrgent'."
    assert (code, result) == (1, {"error": {"type": "cancelled", "message": why}})
    for wrong in (
        {"by": "user:mallory", "answer": {"approved": True, "comment": ""}},
        {"by": "group:lab-managers", "answer": {"approved": "yes"}},
    ):
        answers = tmp_path / "answers.json"
        answers.write_text(json.dumps({"tasks": [{"step": "approveUrgent", **wrong}]}))
        options = [*files("urgent", "urgent"), "--answers", answers]
        code, result, _ = pg(capsys, worked, "sample-request", *options)
        assert code == 1
        error = mapping(mapping(result)["error"])
        assert error["type"] == "cancelled"
        assert str(error["message"]).startswith(
            "The answer for the step 'approveUrgent' is refused"
        )


def test_an_unexpected_model_request_fails_the_run(
    packages: Path, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    """A request that no recording fits is a failure with a type and never reaches a model."""
    recorded = read_yaml((DATA / "routine.responses.yaml").read_bytes())
    assert isinstance(recorded, Parsed)
    responses = mapping(recorded.value)
    responses["models"] = []
    path = tmp_path / "responses.json"
    path.write_text(dump_json(responses))
    options = files("routine", path)
    code, result, _ = pg(capsys, packages / "sample-reception", "sample-request", *options)
    message = "No recorded response fits the model call of 'request-classifier', turn 1."
    assert (code, result) == (1, {"error": {"type": "execution-failed", "message": message}})


def test_a_process_that_cannot_run_is_refused(
    packages: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Its diagnostics go to standard error, and nothing to standard output."""
    worked = packages / "sample-reception"
    code, result, errors = pg(capsys, worked, "sample-request", *files("routine", None))
    assert (code, result) == (1, None)
    # The skills of another runtime, and the secrets that their code would be given.
    assert [line.split()[1] for line in errors.splitlines()] == ["PGV091"] * 4 + ["PGV041"] * 2


def test_a_run_that_waits_for_a_signal_ends(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """The command sends none. What a skill prints is not mixed with the result."""
    code = "def weigh(sample):\n    print('weighing')\n    return sample['vial']\n"
    wait: JsonObject = {"type": "signal", "signal": "go-on"}
    steps: JsonObject = {
        "send": {**call("weigh"), "next": "wait"},
        "wait": {"kind": "wait", "until": wait, "next": "done"},
        "done": done("send"),
    }
    root = Package([code_skill("weigh"), process(steps)], code).write(tmp_path)
    given = tmp_path / "input.json"
    given.write_text('{"vial": "V-1"}')
    status, result, errors = pg(capsys, root, "check", "--input", given)
    why = "The run waits for a signal, and nobody sends one."
    assert (status, result) == (1, {"error": {"type": "cancelled", "message": why}})
    assert errors == "weighing\n"


APPROVED_CALL: JsonValue = [
    {
        "caller": "judge",
        "turn": 1,
        "toolCalls": [{"name": "weigh", "arguments": {"vial": "V-1"}}],
    },
    {"caller": "judge", "turn": 2, "output": "Done."},
]
"""A model that asks for a tool which needs an approval, and then answers."""


@pytest.mark.parametrize(
    ("granted", "expected"), [(True, 0), (False, 0), (None, 1)], ids=["yes", "no", "nobody"]
)
def test_a_call_that_needs_an_approval(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], granted: bool | None, expected: int
) -> None:
    """The decision is taken from the answers; without one the run is cancelled."""
    package = agent_package(skills=["weigh"], approvals=[{"effect": "network.write"}])
    package.code = WEIGH
    root = package.write(tmp_path)
    given, responses, answers = (tmp_path / f"{name}.json" for name in ("i", "r", "a"))
    given.write_text('{"vial": "V-1"}')
    responses.write_text(json.dumps({"models": APPROVED_CALL}))
    decision = {"skill": "weigh", "by": "user:ada", "granted": granted}
    answers.write_text(json.dumps({"approvals": [] if granted is None else [decision]}))
    options = ["--input", given, "--responses", responses, "--answers", answers]
    status, result, _ = pg(capsys, root, "check", *options)
    assert status == expected
    if granted is None:
        why = "No decision is given on the call of 'weigh'."
        assert result == {"error": {"type": "cancelled", "message": why}}
    else:
        assert result == "Done."


def branches(join: str) -> Package:
    """Return a package with a parallel step: a task in each of two branches, and an approval."""

    def asks(name: str) -> JsonObject:
        human: JsonObject = {
            "kind": "human",
            "title": name,
            "form": {"type": "string"},
            "assignees": ["user:ada"],
            "next": f"{name}End",
        }
        ended: JsonObject = {"kind": "end", "output": f"${{ steps.{name}.output }}"}
        return {"start": name, "steps": {name: human, f"{name}End": ended}}

    package = agent_package(skills=["weigh"], approvals=[{"effect": "network.write"}])
    package.code = WEIGH
    judged = package.manifests[3]["spec"]
    assert isinstance(judged, dict)
    agent: JsonObject = {
        "start": "judge",
        "steps": {
            "judge": {
                "kind": "agent",
                "uses": "judge@^1",
                "with": "${ input }",
                "next": "judgeEnd",
            },
            "judgeEnd": {"kind": "end", "output": "${ steps.judge.output }"},
        },
    }
    parallel: JsonObject = {
        "kind": "parallel",
        "join": join,
        "branches": {"a": asks("first"), "b": asks("second"), "c": agent},
        "next": "done",
    }
    ended: JsonObject = {"kind": "end", "output": "done"}
    judged |= {"start": "all", "steps": {"all": parallel, "done": ended}}
    return package


APPROVED = {"skill": "weigh", "by": "user:ada", "granted": True}


def answered(step: str, by: str = "user:ada") -> JsonObject:
    return {"step": step, "by": by, "answer": "yes"}


@pytest.mark.parametrize(
    ("join", "answers", "why"),
    [
        ("first", {"tasks": [answered("first")]}, None),
        ("first", {"tasks": [answered("second")]}, None),
        ("first", {"approvals": [APPROVED]}, None),
        ("first", {"tasks": [answered("first", "user:bob"), answered("second")]}, None),
        ("first", {"tasks": [answered("first", "user:bob"), answered("first")]}, None),
        (
            "all",
            {"tasks": [answered("second")], "approvals": [APPROVED]},
            "No answer is given for the task of the step 'first'.",
        ),
        (
            "all",
            {"tasks": [answered("second"), answered("first", "user:bob")]},
            "The answer for the step 'first' is refused: 'user:bob' is not an assignee of the"
            " task.",
        ),
        (
            "first",
            {},
            "No answer is given for the task of the step 'first'. No answer is given for the task"
            " of the step 'second'. No decision is given on the call of 'weigh'.",
        ),
    ],
)
def test_every_task_and_approval_is_tried(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    join: str,
    answers: JsonObject,
    why: str | None,
) -> None:
    """An answer for any of them is given; the run ends when there is none for any."""
    root = branches(join).write(tmp_path)
    given, responses, people = (tmp_path / f"{name}.json" for name in ("i", "r", "a"))
    given.write_text('{"vial": "V-1"}')
    responses.write_text(json.dumps({"models": APPROVED_CALL}))
    people.write_text(json.dumps(answers))
    options = ["--input", given, "--responses", responses, "--answers", people]
    status, result, _ = pg(capsys, root, "check", *options)
    if why is None:
        assert (status, result) == (0, "done")
    else:
        assert (status, result) == (1, {"error": {"type": "cancelled", "message": why}})


@pytest.mark.parametrize(
    ("name", "content", "reason"),
    [
        ("--responses", "models: [{caller: a, outptu: 1}]", "at 'models/0/outptu'"),
        ("--responses", "models: [{caller: a, usage: {inputTokens: -1}}]", "usage/inputTokens"),
        ("--responses", "skills: {}", "at 'skills'"),
        ("--responses", "skills: [{skill: a}]", "at 'skills/0': Value error, it needs one of out"),
        ("--responses", "skills: [{skill: a, output: 1, error: {type: b}}]", "has output and err"),
        ("--responses", "skills: [{skill: a, error: null}]", "its error is empty"),
        ("--responses", "models: [{caller: a}]", "at 'models/0'"),
        ("--responses", "models: [{caller: a, output: 1, toolCalls: []}]", "output and toolCalls"),
        ("--responses", "models: [{caller: a, toolCalls: []}]", "its toolCalls is empty"),
        ("--answers", "tasks: [{step: a, by: b}]", "at 'tasks/0/answer'"),
        ("--answers", "a: [", "cannot be read"),
        ("--input", "a: 1\na: 2", "cannot be read"),
        ("--input", "{vial: 5}", "not of the input type"),
    ],
)
def test_a_file_that_cannot_be_used(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], name: str, content: str, reason: str
) -> None:
    """Nothing runs, and the command says what is wrong, with its place."""
    root = weighing().write(tmp_path)
    given, wrong = tmp_path / "input.yaml", tmp_path / "wrong.yaml"
    given.write_text("vial: V-1")
    wrong.write_text(content)
    options = ["--input", wrong] if name == "--input" else ["--input", given, name, wrong]
    code, result, errors = pg(capsys, root, "check", *options)
    assert (code, result) == (2, None)
    assert errors.startswith("pg run: ")
    assert reason in errors


def test_what_does_not_exist(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A process, an environment, a package and a file that are not there."""
    root = weighing().write(tmp_path)
    given = tmp_path / "input.yaml"
    given.write_text("vial: V-1")
    for argv in (
        (root, "other", "--input", given),
        (root, "check", "--input", given, "--environment", "prod"),
        (tmp_path / "none", "check", "--input", given),
        (root, "check", "--input", tmp_path / "none.yaml"),
    ):
        code, result, errors = pg(capsys, *argv)
        assert (code, result) == (2, None)
        assert errors.startswith("pg run: ")
    assert pg(capsys, root, "check", "--input", given) == (0, "V-1!", "")


def test_recorded_errors_are_replayed(tmp_path: Path) -> None:
    """An error with all its members, and one with its type alone."""
    path = tmp_path / "responses.yaml"
    path.write_text(
        "models: [{caller: a, error: {type: model-refused}}]\n"
        "skills: [{skill: s, error: {type: lost, message: Gone., payload: null}}]\n"
    )
    found = read_recordings(str(path), None)
    assert found.models[0].error == {"type": "model-refused"}
    assert found.skills[0].error == {"type": "lost", "message": "Gone.", "payload": None}


def test_an_answer_that_one_task_refuses_is_left_for_another(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Two items open one step for different people, and the answers come in the other order."""
    ask: JsonObject = {
        "kind": "human",
        "title": "Look at it",
        "form": {"type": "string"},
        "assignees": ["${ item }"],
        "next": "out",
    }
    out: JsonObject = {"kind": "end", "output": "${ steps.ask.output }"}
    each: JsonObject = {
        "kind": "map",
        "items": "${ input.people }",
        "concurrency": 2,
        "body": {"start": "ask", "steps": {"ask": ask, "out": out}},
        "next": "done",
    }
    people: JsonObject = {"type": "array", "items": {"type": "string"}}
    answers_type: JsonObject = {"type": "array", "items": {"type": "string"}}
    steps: JsonObject = {"each": each, "done": {"kind": "end", "output": "${ steps.each.output }"}}
    package = Package([process(steps, input_type=record(people=people), output_type=answers_type)])
    root = package.write(tmp_path)
    given, answers = tmp_path / "i.json", tmp_path / "a.json"
    given.write_text(json.dumps({"people": ["user:ada", "user:bob"]}))
    tasks = [{"step": "ask", "by": f"user:{name}", "answer": name} for name in ("bob", "ada")]
    answers.write_text(json.dumps({"tasks": tasks}))
    assert pg(capsys, root, "check", "--input", given, "--answers", answers)[:2] == (
        0,
        ["ada", "bob"],
    )
    answers.write_text(json.dumps({"tasks": tasks[:1]}))
    status, result, _ = pg(capsys, root, "check", "--input", given, "--answers", answers)
    assert status == 1
    why = "No answer is given for the task of the step 'ask'."
    assert result == {"error": {"type": "cancelled", "message": why}}
