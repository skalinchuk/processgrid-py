"""The errors that the engine records for what fails outside the interpreter."""

import re

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.errors import MESSAGE_BOUND
from processgrid.ports import TypedError
from processgrid.runtime.jsondata import NotJsonError, json_data
from processgrid.runtime.redaction import Redactor

_ERROR_TYPE = re.compile(r"(?:[a-z][a-z0-9]*(?:-[a-z0-9]+)*/)?[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_TYPE_BOUND = 127
"""The form of an error type, as ``process.schema.json`` defines it, and its longest one."""


def describe(failure: BaseException) -> TypedError:
    """Return ``failure``, raised by the code of a skill or an adapter, as a typed failure."""
    if isinstance(failure, TypedError):
        return failure
    try:
        said = str(failure)
    except Exception:
        said = ""
    name = type(failure).__name__
    return TypedError("execution-failed", f"{name}: {said}" if said else name)


def error_json(failure: TypedError, redactor: Redactor) -> JsonObject:
    """Return ``failure`` as the error of an event: without secrets, and valid under its schema."""
    kind, message = failure.type, failure.message
    # A type has the form of a name, so one that holds a secret cannot name it instead.
    proper = len(kind) <= _TYPE_BOUND and _ERROR_TYPE.fullmatch(kind) is not None
    if not proper or redactor.text(kind) != kind:
        kind, message = "execution-failed", f"The error type {kind!r} is not one. {message or ''}"
    error: JsonObject = {"type": kind}
    if message is not None:
        # Secrets are replaced first: a message cut inside one would show its beginning.
        text = redactor.text(message.encode("utf-8", "replace").decode())[:MESSAGE_BOUND]
        if text:
            error["message"] = text
    if failure.payload is not ABSENT:
        try:
            payload: JsonValue = json_data(failure.payload)
        except NotJsonError:
            return error
        error["payload"] = redactor.value(payload)
    return error
