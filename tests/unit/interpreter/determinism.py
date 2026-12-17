"""The answers of ``decide`` on a process with many members, to compare across processes."""

from tests.unit.interpreter.runs import Run, process, scripted

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.interpreter import Kinds
from processgrid.core.interpreter.commands import schedule_step
from processgrid.core.interpreter.reaction import Reaction
from processgrid.core.interpreter.registry import Entry
from processgrid.core.interpreter.values import EvaluationError, evaluate

NAMES = [f"m{n}" for n in range(20)]


def evaluating(reaction: Reaction, entry: Entry) -> None:
    """Schedule the step with what it writes, or the code of the error, as its input."""
    value = evaluate(reaction.program, reaction.state, entry.step, entry.scope, "with")
    given = value.code if isinstance(value, EvaluationError) else value
    reaction.emit(schedule_step(entry.activation, entry.step.kind, input=given))


def answers() -> list[list[JsonObject]]:
    """Return the commands of runs that begin with an object of many members."""
    fine: JsonObject = {name: f"${{ input.{name} }}" for name in NAMES}
    # Every member fails, and not all alike: the first in code-point order gives the error.
    errors = ["${ 1 / 0 }", "${ [1][3] }", "${ int('x') }"]
    broken: JsonObject = {name: errors[n % 3] for n, name in enumerate(NAMES)}
    input_type: JsonObject = {
        "type": "object",
        "properties": {name: {"type": "integer"} for name in NAMES},
        "required": list[JsonValue](NAMES),
        "additionalProperties": False,
    }
    found: list[list[JsonObject]] = []
    for written in (fine, broken):
        steps: JsonObject = {
            "weigh": {"kind": "skill", "uses": "weigh@^1", "with": written, "next": "done"},
            "done": {"kind": "end", "output": {}},
        }
        run = Run(
            process(steps, input_type=input_type),
            data={name: n for n, name in enumerate(NAMES)},
            kinds=Kinds([scripted("skill", evaluating)]),
        )
        found.append(run.start())
    return found
