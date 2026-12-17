"""The errors the interpreter creates (``I-ERROR-3``, ``E-ERR-1``), and the typed failures.

An error that an event brings is passed on unchanged, as the ``RunError`` it is.
"""

from typing import TYPE_CHECKING, Literal

from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.events import RunError
from processgrid.core.interpreter.manifests import Program
from processgrid.core.interpreter.state import Scope, State
from processgrid.core.interpreter.values import (
    EvaluationError,
    evaluate,
    evaluate_text,
)
from processgrid.core.validator.graphs import Step
from processgrid.core.validator.values import member, text

if TYPE_CHECKING:
    from processgrid.core._json import JsonObject

type CoreError = Literal[
    "timeout",
    "cancelled",
    "unavailable",
    "execution-failed",
    "input-invalid",
    "output-invalid",
    "state-invalid",
    "tool-not-allowed",
    "approval-denied",
    "max-turns-exceeded",
    "budget-exceeded",
    "guardrail-failed",
    "loop-limit-exceeded",
    "limit-exceeded",
]
"""The core error types but ``expression-error``, which ``expression_error`` creates."""


MESSAGE_BOUND = 4096
"""The longest message of an error, in code points."""


def core_error(error_type: CoreError) -> RunError:
    """Return an error of a core type, with no other member."""
    return RunError(type=error_type)


def expression_error(failure: EvaluationError) -> RunError:
    """Return the error of an evaluation that failed, with its code."""
    return RunError(type="expression-error", payload={"code": failure.code})


def typed_failure(
    program: Program, state: State, step: Step, scope: Scope, at: Literal["fail", "onError"]
) -> RunError:
    """Return the error of the typed failure that ``step`` writes at the member ``at``.

    Its ``type`` is the ``error`` of the failure. The ``message`` is evaluated before the
    ``payload``, each when the failure has it, and the first evaluation that fails gives an
    ``expression-error`` instead. A failure of ``onError`` reads the error of the step itself
    (``I-ERROR-1``), one of an ``end`` step what the step reads (``I-END-2``).

    An error has a message of 1 to 4096 code points: an evaluated one that is longer is cut to its
    first 4096, and an empty one is left out.
    """
    found: JsonObject = {"type": text(member(step.value, at), "error")}
    failed = at == "onError"
    message = evaluate_text(
        program, state, step, scope, at, "message", bound=MESSAGE_BOUND, failed=failed
    )
    if isinstance(message, EvaluationError):
        return expression_error(message)
    payload = evaluate(program, state, step, scope, at, "payload", failed=failed)
    if isinstance(payload, EvaluationError):
        return expression_error(payload)
    for name, value in (("message", message), ("payload", payload)):
        if value is not ABSENT:
            found[name] = value
    return RunError.model_validate(found)
