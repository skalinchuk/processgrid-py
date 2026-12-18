"""The files that ``pg run`` is given: the input, the recorded responses and the answers.

Each is one document of YAML or JSON. Nothing in them is guessed: a member that is not known, or a
value of the wrong kind, is refused with its place before the process is started. So is a response
that says nothing, or more than one thing.

Responses::

    models:                       # what the models answered, each used once, the first that fits
      - caller: request-classifier      # the agent or the prompt skill that calls
        turn: 1                         # optional: the turn of the agent
        input: {...}                    # optional: the input of the agent
        output: {...}                   # or toolCalls: [{name: ..., arguments: {...}}], or error
        usage: {inputTokens: 1, outputTokens: 2, cost: {amount: 1, currency: EUR}}    # optional
    skills:                       # what skills returned that run elsewhere, used in the same way
      - skill: register-request
        input: {...}                    # optional
        output: {...}                   # or error: {type: ..., message: ..., payload: ...}

Answers::

    tasks:
      - step: approveUrgent             # the step that creates the task
        by: group:lab-managers          # who answers it
        answer: {...}
    approvals:
      - skill: send-mail                # the tool or the guardrail that the agent wants to call
        by: user:ada
        granted: true
        reason: ...                     # optional: why it is refused
"""

from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import ClassVar, Self

from pydantic import Field, ValidationError, model_validator

from processgrid.adapters.memory import RecordedModelResponse, RecordedSkillResult
from processgrid.cli.reading import PathError
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.documents import Parsed, read_json, read_yaml
from processgrid.core.model.base import ClosedModel
from processgrid.ports import ToolCall, Usage
from processgrid.runtime.directories import read_file


class _Cost(ClosedModel):
    amount: int = Field(ge=0)
    currency: str


class _Usage(ClosedModel):
    input_tokens: int = Field(default=0, ge=0, alias="inputTokens")
    output_tokens: int = Field(default=0, ge=0, alias="outputTokens")
    cost: _Cost | None = None


class _Error(ClosedModel):
    type: str
    message: str | None = None
    payload: JsonValue = None


class _ToolCall(ClosedModel):
    name: str
    arguments: JsonValue


class _Result(ClosedModel):
    results: ClassVar[tuple[str, ...]] = ("output", "error")
    """The members of which a recording has one."""

    input: JsonValue = None
    output: JsonValue = None
    error: _Error | None = None

    @model_validator(mode="after")
    def _has_one_result(self) -> Self:
        names = {field.alias or name: name for name, field in type(self).model_fields.items()}
        written = [each for each in self.results if names[each] in self.model_fields_set]
        if len(written) != 1:
            has = " and ".join(written) or "none"
            raise ValueError(f"it needs one of {', '.join(self.results)}, and has {has}")
        if written != ["output"] and not getattr(self, names[written[0]]):
            raise ValueError(f"its {written[0]} is empty")
        return self

    def value(self, name: str) -> JsonValue | Absent:
        """Return the member ``name``, ``ABSENT`` when it was not written."""
        if name not in self.model_fields_set:
            return ABSENT
        found: JsonValue = getattr(self, name)
        return found

    def failure(self) -> JsonObject | None:
        """Return the error that was recorded."""
        if self.error is None:
            return None
        found: JsonObject = {"type": self.error.type}
        if self.error.message is not None:
            found["message"] = self.error.message
        if "payload" in self.error.model_fields_set:
            found["payload"] = self.error.payload
        return found


class _Model(_Result):
    results: ClassVar[tuple[str, ...]] = ("output", "toolCalls", "error")

    caller: str
    turn: int | None = None
    tool_calls: tuple[_ToolCall, ...] = Field(default=(), alias="toolCalls")
    usage: _Usage = _Usage()

    def recorded(self) -> RecordedModelResponse:
        """Return the response as the scripted provider replays it."""
        cost: JsonObject | None = None
        if self.usage.cost is not None:
            cost = {"amount": self.usage.cost.amount, "currency": self.usage.cost.currency}
        return RecordedModelResponse(
            caller=self.caller,
            turn=self.turn,
            input=self.value("input"),
            output=self.value("output"),
            tool_calls=tuple(ToolCall(each.name, each.arguments) for each in self.tool_calls),
            error=self.failure(),
            usage=Usage(self.usage.input_tokens, self.usage.output_tokens, cost),
        )


class _Skill(_Result):
    skill: str

    def recorded(self) -> RecordedSkillResult:
        """Return the result as the scripted executor replays it."""
        return RecordedSkillResult(
            skill=self.skill,
            input=self.value("input"),
            output=self.value("output"),
            error=self.failure(),
        )


class _Responses(ClosedModel):
    models: tuple[_Model, ...] = ()
    skills: tuple[_Skill, ...] = ()


class TaskAnswer(ClosedModel):
    """The answer to the next task of a step."""

    step: str
    by: str
    answer: JsonValue


class ApprovalAnswer(ClosedModel):
    """The decision on the next call of a skill that needs an approval."""

    skill: str
    by: str
    granted: bool
    reason: str | None = None


class _Answers(ClosedModel):
    tasks: tuple[TaskAnswer, ...] = ()
    approvals: tuple[ApprovalAnswer, ...] = ()


@dataclass(frozen=True, slots=True)
class Recordings:
    """Everything that stands for models, other runtimes and people in one run."""

    models: Sequence[RecordedModelResponse] = ()
    skills: Sequence[RecordedSkillResult] = ()
    tasks: Sequence[TaskAnswer] = ()
    approvals: Sequence[ApprovalAnswer] = ()


def read_value(path: str) -> JsonValue:
    """Return the JSON data of the file at ``path``; ``PathError`` when it holds none."""
    content = read_file(Path(path))
    reading = read_json(content) if path.endswith(".json") else read_yaml(content)
    if not isinstance(reading, Parsed):
        raise PathError(f"{path} cannot be read: {reading.diagnostics[0].message}")
    return reading.value


def _read[M: ClosedModel](path: str, kind: type[M]) -> M:
    try:
        return kind.model_validate(read_value(path))
    except ValidationError as failure:
        first = failure.errors(include_url=False, include_input=False)[0]
        place = "/".join(map(str, first["loc"]))
        raise PathError(f"{path} is not such a file: at '{place}': {first['msg']}") from None


def read_recordings(responses: str | None, answers: str | None) -> Recordings:
    """Return what the files ``responses`` and ``answers`` hold; ``PathError`` if they are wrong."""
    replies = _Responses() if responses is None else _read(responses, _Responses)
    people = _Answers() if answers is None else _read(answers, _Answers)
    return Recordings(
        tuple(each.recorded() for each in replies.models),
        tuple(each.recorded() for each in replies.skills),
        people.tasks,
        people.approvals,
    )
