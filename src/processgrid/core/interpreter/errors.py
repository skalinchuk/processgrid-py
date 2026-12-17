"""The errors the interpreter creates (``I-ERROR-3``, ``E-ERR-1``).

An error that an event brings is passed on unchanged, as the ``RunError`` it is.
"""

from typing import Literal

from processgrid.core.interpreter.events import RunError
from processgrid.core.interpreter.values import EvaluationError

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


def core_error(error_type: CoreError) -> RunError:
    """Return an error of a core type, with no other member."""
    return RunError(type=error_type)


def expression_error(failure: EvaluationError) -> RunError:
    """Return the error of an evaluation that failed, with its code."""
    return RunError(type="expression-error", payload={"code": failure.code})
