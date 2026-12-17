"""The types of the errors that the interpreter creates."""

from typing import get_args

from processgrid.core.interpreter.errors import CoreError, core_error, expression_error
from processgrid.core.interpreter.events import model_json
from processgrid.core.interpreter.values import EvaluationError
from processgrid.core.validator.rules.processes import CORE_ERRORS


def test_the_interpreter_creates_the_core_error_types_and_no_other_e_err_1() -> None:
    named: tuple[CoreError, ...] = get_args(CoreError.__value__)
    created = [core_error(name) for name in named]
    evaluation = expression_error(EvaluationError("PGX301"))
    assert sorted(e.type for e in [*created, evaluation]) == sorted(CORE_ERRORS)
    assert [model_json(error) for error in created] == [{"type": name} for name in named]
    assert model_json(evaluation) == {"type": "expression-error", "payload": {"code": "PGX301"}}
