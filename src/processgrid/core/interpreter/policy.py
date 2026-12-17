"""What the step policy says of a failure: whether it is retried, and where it is routed.

The state of a run needs both, because an attempt that fails leaves its activation active when the
failure is retried (``I-STATE-2``), and because a scope instance fails with a step whose failure is
not routed to another step.
"""

from decimal import Decimal

from processgrid.core.validator.graphs import Step
from processgrid.core.validator.values import items, member


def admits_retry(step: Step, attempt: int, error_type: str) -> bool:
    """Whether the ``retry`` of ``step`` repeats ``attempt`` after an error of ``error_type``.

    That is the part of ``I-RETRY-2`` that the manifest decides, for an attempt of a step and for
    a model call of an agent step alike. Whether the attempt was delivered and whether the step
    timed out is in the state (``Activation``).
    """
    retry = member(step.value, "retry")
    most = retry.get("maxAttempts", 1)
    # A whole number in a manifest valid under its schema, also when it is written as 3.0.
    assert isinstance(most, int | Decimal)  # noqa: S101 - see above
    if attempt >= most:
        return False
    return "retryOn" not in retry or error_type in items(retry, "retryOn")


def handler(step: Step) -> str | None:
    """Return the step that the ``onError`` of ``step`` routes to, ``None`` when it names none."""
    target = step.value.get("onError")
    return target if isinstance(target, str) else None
