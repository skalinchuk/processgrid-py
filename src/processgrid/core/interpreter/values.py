"""The evaluation of what a step writes, with the values of the scopes (``I-STATE-8``).

A value of a manifest is JSON data in which strings may be expressions or templates. ``evaluate``
gives the value of one, written at a path of a step, as an expression of that step reads the run
in a scope instance: ``input``, ``state``, ``steps`` and the items of the enclosing map steps.

The members of an object are evaluated in ascending order of the code points of their names
(``I-DECIDE-4``) and the items of an array in their order; the first evaluation that fails gives the
error. A member whose value is a plain path to an absent field is left out.

A title, instructions and a message are texts: ``evaluate_text`` gives one as a command holds it.
"""

from collections.abc import Mapping
from dataclasses import dataclass, field
from decimal import Decimal

from processgrid.core._json import JsonValue
from processgrid.core.cel import CelValue, Checked, Failed
from processgrid.core.cel import evaluate as evaluate_expression
from processgrid.core.cel.functions import format_double
from processgrid.core.cel.templates import Form
from processgrid.core.diagnostics import ABSENT, Absent, child
from processgrid.core.interpreter.events import EventRunStarted
from processgrid.core.interpreter.manifests import Program, UnusableManifestError
from processgrid.core.interpreter.state import Scope, State
from processgrid.core.validator.checked import PLAIN, STEPS, Variables, check_string
from processgrid.core.validator.graphs import Step
from processgrid.core.validator.scope import ITEM
from processgrid.core.validator.values import member

INPUT = "input"
"""The variable that holds the input of the run."""


@dataclass(frozen=True, slots=True)
class EvaluationError:
    """An evaluation that failed, with the ``code`` of its error."""

    code: str


type Evaluated = JsonValue | Absent | EvaluationError
"""What an evaluation gives: a value, nothing, or an error."""


class _Failure(Exception):  # noqa: N818 - a signal inside this module, not an error
    def __init__(self, code: str) -> None:
        self.code = code


@dataclass(frozen=True, slots=True)
class _Place:
    """A value of the process to evaluate: the program, the types and the values it reads."""

    program: Program
    variables: Variables
    values: Mapping[str, JsonValue]
    converted: dict[str, CelValue] = field(default_factory=dict[str, CelValue])
    """The CEL values of the variables that an expression of the place has read."""

    def evaluate(self, value: JsonValue, pointer: str) -> Evaluated:
        try:
            # Only the forms member and expression read differently from a manifest string.
            return self._value(value, pointer, PLAIN)  # pragma: no mutate - see above
        except _Failure as failure:
            return EvaluationError(failure.code)

    def _value(self, value: JsonValue, at: str, form: Form) -> JsonValue | Absent:
        match value:
            case str():
                return self._string(value, at, form)
            case dict():
                found = {
                    name: self._value(value[name], child(at, name), "member")
                    for name in sorted(value)
                }
                return {name: item for name, item in found.items() if item is not ABSENT}
            case list():
                return [self._item(item, child(at, index)) for index, item in enumerate(value)]
            case _:
                return value

    def _item(self, value: JsonValue, at: str) -> JsonValue:
        # Only the forms member and expression read differently from a manifest string.
        found = self._value(value, at, PLAIN)  # pragma: no mutate - see above
        # Only the value of a member may be left out.
        assert found is not ABSENT  # noqa: S101 - see above
        return found

    def _string(self, text: str, at: str, form: Form) -> JsonValue | Absent:
        program = self.program
        checked = check_string(program.context, program.process, at, text, form, self.variables)
        if not isinstance(checked, Checked):
            where = f"the expression at {at} of {program.process.describe()} cannot be used: "
            if checked is None:
                raise UnusableManifestError(where + "it reads a value whose type is not known")
            problem = checked.diagnostics[0]
            raise UnusableManifestError(f"{where}{problem.code}: {problem.message}")
        found = evaluate_expression(checked, self.values, self.converted)
        if isinstance(found, Failed):
            raise _Failure(found.diagnostics[0].code)
        return found


def _values(state: State, scope: Scope, variables: Variables) -> dict[str, JsonValue]:
    """Return the values that an expression in ``scope`` reads, of the steps ``variables`` types."""
    values: dict[str, JsonValue] = {INPUT: state.started.input}
    if state.value is not ABSENT:
        values["state"] = state.value
    # Static validation lets an expression read only the steps that are certain to have ended.
    names = member(variables.types[STEPS].schema, "properties")
    values[STEPS] = {name: state.result(scope, name) for name in names}
    while scope.holder is not None:
        holder = scope.holder
        if scope.index is not None:
            name = str(holder.step.value.get("as", ITEM))
            # The nearest item of a name is the one that is read.
            values.setdefault(name, holder.items[scope.index])
        scope = holder.scope
    return values


def evaluate(
    program: Program,
    state: State,
    step: Step,
    scope: Scope,
    *path: str | int,
    failed: bool = False,
) -> Evaluated:
    """Return the value that ``step`` writes at ``path``, evaluated in ``scope``.

    ``path`` is the members and indexes that lead to the value, such as ``"with"`` or ``"cases", 0,
    "when"``; ``ABSENT`` when the step writes nothing there. With ``failed``, the value is of the
    typed failure of the step's ``onError``, which reads the error of the step itself.
    """
    value: JsonValue | Absent = step.value
    pointer = step.pointer
    for part in path:
        pointer = child(pointer, part)
        match value:
            case dict():
                value = value.get(str(part), ABSENT)
            case list():
                value = value[int(part)]
            case _:
                return ABSENT
    if value is ABSENT:
        return ABSENT
    variables = program.variables(step, failed=failed)
    values = _values(state, scope, variables)
    place = _Place(program, variables, values, {**state.converted})
    found = place.evaluate(value, pointer)
    # The input alone has one value and one type in every step of the process.
    state.converted.update({n: v for n, v in place.converted.items() if n == INPUT})
    return found


def fit(text: str, bound: int) -> str | Absent:
    """Return ``text`` for a member of at most ``bound`` code points (``I-DECIDE-8``).

    A longer text is cut to its first ``bound``, and an empty one is left out.
    """
    return text[:bound] or ABSENT


def evaluate_text(  # noqa: PLR0913 - those of evaluate, and the bound
    program: Program,
    state: State,
    step: Step,
    scope: Scope,
    *path: str | int,
    bound: int,
    failed: bool = False,
) -> str | Absent | EvaluationError:
    """Return the text that ``step`` writes at ``path``, evaluated and within ``bound``.

    The parameters are those of ``evaluate``, and ``ABSENT`` is also an empty text. A text is a
    template: one that is a whole value is written as an expression embedded in a template is, and
    a value that no template can embed is refused with ``UnusableManifestError``.
    """
    match evaluate(program, state, step, scope, *path, failed=failed):
        case EvaluationError() | Absent() as nothing:
            return nothing
        case str() as text:
            return fit(text, bound)
        case bool() as truth:
            return "true" if truth else "false"
        case int() as number:
            return str(number)
        case Decimal() as number:
            return format_double(float(number))
        case _:
            where = "/".join(map(str, path))
            raise UnusableManifestError(
                f"the {where} of the step {step.id} cannot be used: its value is not a text"
            )


def evaluate_initial_state(program: Program, started: EventRunStarted) -> Evaluated:
    """Return the ``initialState`` of the process, evaluated with ``input`` alone (``I-RUN-5``).

    ``ABSENT`` for a process without a state type.
    """
    spec = member(program.process.value, "spec")
    if "initialState" not in spec:
        return ABSENT
    values = {INPUT: started.input}
    place = _Place(program, program.initial_variables(), values)
    return place.evaluate(spec["initialState"], "/spec/initialState")
