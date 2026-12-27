"""Further rules of processes: PGV076 to PGV086, and PGV118.

PGV085 covers every duration the rule lists, in processes, triggers and policies; PGV118 every
reachable step of every graph.

Of the identifiers that PGV118 bounds only the activation needs a check: a step identifier and a
branch name have at most 63 characters, so the longest suffix of a timer (``/model-1/retry-2``,
16 characters) and of an idempotency key (a run identifier of 128 characters and ``/``, before
the activation, and ``/guardrail-output-0``, 19 characters, after it) keep a timer of an
activation within 1024 characters within 1100, and a key within 1300.
"""

import re
from collections.abc import Iterator

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel.checker import closest
from processgrid.core.diagnostics import Fix, Replacement, child
from processgrid.core.validator.context import Context
from processgrid.core.validator.graphs import Step, as_list, as_object
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.scope import declared, process_scope

CORE_ERRORS = (
    "timeout",
    "cancelled",
    "unavailable",
    "execution-failed",
    "expression-error",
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
)
"""The core error types, in the order of the table of the specification."""

MIN_BRANCHES = 2
"""The fewest branches of a parallel step."""

ACTIVATION_BOUND = 1024
"""The most characters of an activation."""

_COMPONENT = re.compile(r"([0-9]+)(ms|d|h|m|s)")
_MILLISECONDS = {"d": 86_400_000, "h": 3_600_000, "m": 60_000, "s": 1000, "ms": 1}


def milliseconds(duration: str) -> int:
    """Return the length of ``duration``, a duration valid under its schema, in milliseconds."""
    return sum(int(n) * _MILLISECONDS[unit] for n, unit in _COMPONENT.findall(duration))


def _quoted(names: list[str]) -> str:
    return ", ".join(f"'{name}'" for name in names) or "none"


def _spec(manifest: Manifest) -> JsonObject:
    return as_object(manifest.value.get("spec"))


def _steps(context: Context, kind: str) -> Iterator[tuple[Manifest, Step]]:
    for manifest in context.manifests:
        if manifest.kind == "Process":
            for step in process_scope(context, manifest).process.steps:
                if kind in {step.kind, "*"}:
                    yield manifest, step


@rule("PGV076")
def parallel_too_few_branches(context: Context) -> Iterator[Finding]:
    """Report a parallel step with fewer than two branches."""
    for manifest, step in _steps(context, "parallel"):
        count = len(as_object(step.value.get("branches")))
        if count < MIN_BRANCHES:
            yield Finding(
                source=manifest.source,
                pointer=child(step.pointer, "branches"),
                message=f"A parallel step needs at least two branches; it has {count}.",
                fix="Add a branch, or replace the step by its one branch.",
            )


@rule("PGV077")
def end_output_or_fail(context: Context) -> Iterator[Finding]:
    """Report an end step without exactly one of ``output`` and ``fail``."""
    for manifest, step in _steps(context, "end"):
        output, fail = "output" in step.value, "fail" in step.value
        if output == fail:
            reason = "both output and fail" if output else "neither output nor fail"
            yield Finding(
                source=manifest.source,
                pointer=step.pointer,
                message=f"The end step has {reason}.",
                fix="Give it either output or fail.",
            )


def _processes(context: Context) -> Iterator[Manifest]:
    return (manifest for manifest in context.manifests if manifest.kind == "Process")


@rule("PGV078")
def state_without_initial_state(context: Context) -> Iterator[Finding]:
    """Report a process with a state type but no ``initialState``."""
    for manifest in _processes(context):
        spec = _spec(manifest)
        if "state" in spec and "initialState" not in spec:
            yield Finding(
                source=manifest.source,
                pointer="/spec",
                message="The process has a state type but no initialState.",
                fix="Add initialState with a value of the state type.",
            )


@rule("PGV079")
def nothing_to_set(context: Context) -> Iterator[Finding]:
    """Report an ``initialState`` or a set step of a process without a state type."""
    for manifest in _processes(context):
        spec = _spec(manifest)
        if "state" in spec:
            continue
        found: list[tuple[str, str]] = []
        if "initialState" in spec:
            found.append(("/spec/initialState", "initialState"))
        for step in process_scope(context, manifest).process.steps:
            if step.kind == "set":
                found.append((step.pointer, f"the set step '{step.id}'"))
        for pointer, member in found:
            yield Finding(
                source=manifest.source,
                pointer=pointer,
                message=f"The process has no state type, so {member} has nothing to set.",
                fix=f"Declare a state type, or remove {member}.",
            )


def state_fields(context: Context, manifest: Manifest) -> list[str] | None:
    """Return the fields of the state type of ``manifest`` when it is a usable closed record.

    ``None`` when the process has no state type, or one that is not used (see "How the rules are
    applied") or is no closed record.
    """
    found = declared(context, manifest, "/spec/state") if "state" in _spec(manifest) else None
    if found is None:
        return None
    schema = as_object(found.follow().schema)
    if schema.get("type") != "object" or schema.get("additionalProperties") is not False:
        return None
    return list(as_object(schema.get("properties")))


@rule("PGV080")
def state_not_closed(context: Context) -> Iterator[Finding]:
    """Report a state type that is not a closed record."""
    for manifest in _processes(context):
        if "state" not in _spec(manifest) or declared(context, manifest, "/spec/state") is None:
            continue
        if state_fields(context, manifest) is None:
            yield Finding(
                source=manifest.source,
                pointer="/spec/state",
                message="The state type is not a closed record.",
                fix=(
                    "Write the state as an object with properties and"
                    " 'additionalProperties: false'."
                ),
            )


@rule("PGV081")
def assign_unknown_field(context: Context) -> Iterator[Finding]:
    """Report a key of ``assign`` that is not a field of the state type."""
    for manifest, step in _steps(context, "set"):
        fields = state_fields(context, manifest)
        if fields is None:
            continue
        assign = as_object(step.value.get("assign"))
        at = child(step.pointer, "assign")
        for name in assign:
            if name in fields:
                continue
            near = closest(name, fields)
            text = f"Assign a field of the state: {_quoted(fields)}."
            fix: str | Fix = text
            if near is not None:
                renamed: JsonObject = {near if k == name else k: v for k, v in assign.items()}
                fix = Fix(text, Replacement(at, renamed))
            yield Finding(
                source=manifest.source,
                pointer=child(at, name),
                message=f"'{name}' is not a field of the state.",
                fix=fix,
            )


def declared_errors(manifest: Manifest) -> list[str]:
    """Return the names of the error types that ``manifest`` declares in ``errors``."""
    return list(as_object(_spec(manifest).get("errors")))


@rule("PGV082")
def retry_on_impossible(context: Context) -> Iterator[Finding]:
    """Report an entry of ``retryOn`` that the step cannot fail with."""
    for manifest, step in _steps(context, "*"):
        retry_on = as_list(as_object(step.value.get("retry")).get("retryOn"))
        allowed: list[str] = list(CORE_ERRORS)
        if step.kind == "subprocess":
            called = context.target(manifest, child(step.pointer, "uses"))
            if called is None:
                continue
            allowed += declared_errors(called)
        at = child(child(step.pointer, "retry"), "retryOn")
        for index, error in enumerate(retry_on):
            if error not in allowed:
                yield Finding(
                    source=manifest.source,
                    pointer=child(at, index),
                    message=f"The step cannot fail with '{error}'.",
                    fix=f"Name an error type the step can fail with: {_quoted(allowed)}.",
                )


def _failures(step: Step) -> Iterator[tuple[str, JsonObject]]:
    if step.kind == "end" and isinstance(step.value.get("fail"), dict):
        yield child(step.pointer, "fail"), as_object(step.value.get("fail"))
    if isinstance(step.value.get("onError"), dict):
        yield child(step.pointer, "onError"), as_object(step.value.get("onError"))


@rule("PGV083")
def failure_undeclared(context: Context) -> Iterator[Finding]:
    """Report a failure whose error type the process does not declare."""
    for manifest, step in _steps(context, "*"):
        names = declared_errors(manifest)
        for at, failure in _failures(step):
            error = str(failure.get("error"))
            if error not in names:
                yield Finding(
                    source=manifest.source,
                    pointer=child(at, "error"),
                    message=f"The process does not declare the error type '{error}'.",
                    fix=f"Declare '{error}' in errors, or use a declared type: {_quoted(names)}.",
                )


@rule("PGV084")
def core_error_declared(context: Context) -> Iterator[Finding]:
    """Report a name of ``errors`` that is the name of a core error type."""
    for manifest in _processes(context):
        for name in declared_errors(manifest):
            if name in CORE_ERRORS:
                yield Finding(
                    source=manifest.source,
                    pointer=child("/spec/errors", name),
                    message=f"'{name}' is a core error type and cannot be declared.",
                    fix=f"Choose another name, such as '{manifest.name}-{name}'.",
                )


def _durations(value: JsonObject, at: str, *path: str) -> Iterator[tuple[str, JsonValue]]:
    """Yield the member at ``path`` below ``value``, at ``at``, when it is there."""
    for name in path[:-1]:
        value = as_object(value.get(name))
        at = child(at, name)
    if path[-1] in value:
        yield child(at, path[-1]), value[path[-1]]


def _positive_durations(context: Context) -> Iterator[tuple[Manifest, str, JsonValue]]:
    for manifest in context.manifests:
        spec = _spec(manifest)
        found: list[tuple[str, JsonValue]] = []
        if manifest.kind == "Process":
            for step in process_scope(context, manifest).process.steps:
                found += _durations(step.value, step.pointer, "timeout")
                found += _durations(step.value, step.pointer, "retry", "backoff", "delay")
                found += _durations(step.value, step.pointer, "retry", "backoff", "maxDelay")
                if as_object(step.value.get("onTimeout")).get("action") == "escalate":
                    found += _durations(step.value, step.pointer, "onTimeout", "timeout")
        elif manifest.kind == "Trigger":
            # A cron schedule has no interval, so the interval of a schedule is the only one.
            positions = {
                "schedule": ("schedule", "interval"),
                "condition": ("interval",),
                "api": ("timeout",),
            }
            path = positions.get(str(spec.get("type")))
            found = [] if path is None else list(_durations(spec, "/spec", *path))
        elif manifest.kind == "Policy":
            found = [
                *_durations(spec, "/spec", "gates", "drift", "window"),
                *_durations(spec, "/spec", "canary", "window"),
            ]
        for pointer, value in found:
            yield manifest, pointer, value


@rule("PGV085")
def duration_not_positive(context: Context) -> Iterator[Finding]:
    """Report a duration of zero where the duration must be greater than zero."""
    for manifest, pointer, value in _positive_durations(context):
        if milliseconds(str(value)) == 0:
            yield Finding(
                source=manifest.source,
                pointer=pointer,
                message="The duration must be greater than zero.",
                fix="Write a positive duration.",
            )


@rule("PGV086")
def max_delay_below_delay(context: Context) -> Iterator[Finding]:
    """Report a ``maxDelay`` less than the ``delay`` beside it."""
    for manifest, step in _steps(context, "*"):
        backoff = as_object(as_object(step.value.get("retry")).get("backoff"))
        delay, most = str(backoff.get("delay")), backoff.get("maxDelay")
        if isinstance(most, str) and milliseconds(most) < milliseconds(delay):
            at = child(child(child(step.pointer, "retry"), "backoff"), "maxDelay")
            yield Finding(
                source=manifest.source,
                pointer=at,
                message=f"maxDelay {most} is less than delay {delay}.",
                fix=Fix(f"Make maxDelay at least {delay}.", Replacement(at, delay)),
            )


def activation(step: Step) -> str:
    """Return the activation of the first visit of ``step``, with every item index 0."""
    frame = f"{step.id}#1"
    holder = step.graph.holder
    graph = step.graph
    while holder is not None:
        scope = "[0]" if holder.kind == "map" else "." + graph.pointer.rsplit("/", 1)[1]
        frame = f"{holder.id}#1{scope}/{frame}"
        graph = holder.graph
        holder = graph.holder
    return frame


@rule("PGV118")
def activation_too_long(context: Context) -> Iterator[Finding]:
    """Report a reachable step whose first activation is longer than its bound."""
    for manifest in _processes(context):
        for step in process_scope(context, manifest).facts:
            length = len(activation(step))
            if length > ACTIVATION_BOUND:
                yield Finding(
                    source=manifest.source,
                    pointer=step.pointer,
                    message=(
                        f"The activation of the first visit of '{step.id}' has {length}"
                        f" characters, more than its bound of {ACTIVATION_BOUND}."
                    ),
                    fix=(
                        f"Shorten the identifiers of '{step.id}', of the map and parallel steps"
                        " around it and of their branches, or nest fewer map and parallel steps."
                    ),
                )
