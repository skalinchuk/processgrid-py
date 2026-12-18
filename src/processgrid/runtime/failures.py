"""The errors that the engine records for what fails outside the interpreter."""

import contextlib
import re
from typing import cast

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.interpreter.errors import MESSAGE_BOUND
from processgrid.ports import TypedError
from processgrid.runtime.jsondata import NotJsonError, json_data
from processgrid.runtime.redaction import Redactor

_ERROR_TYPE = re.compile(r"(?:[a-z][a-z0-9]*(?:-[a-z0-9]+)*/)?[a-z][a-z0-9]*(?:-[a-z0-9]+)*")
_TYPE_BOUND = 127
"""The form of an error type, as ``process.schema.json`` defines it, and its longest one."""


def _said(value: object) -> str:
    """Return the text of ``value``, empty when its owner's code fails to say it."""
    try:
        return str.__str__(value) if isinstance(value, str) else str.__str__(str(value))
    except Exception:
        return ""


def describe(failure: BaseException) -> TypedError:
    """Return ``failure``, raised by the code of a skill or an adapter, as a typed failure.

    Whatever the code put in the place of the type and of the message is text in what is returned.
    """
    if isinstance(failure, TypedError):
        members: dict[str, object] = {"type": None, "message": None, "payload": ABSENT}
        for name in members:
            # A subclass may have its own ways, and may not have called this one's __init__.
            with contextlib.suppress(Exception):
                members[name] = getattr(failure, name)
        message, payload = members["message"], members["payload"]
        return TypedError(
            _said(members["type"]),
            None if message is None else _said(message),
            # What is no JSON data is left out when the failure is recorded.
            cast("JsonValue | Absent", payload),
        )
    said, name = _said(failure), type(failure).__name__
    return TypedError("execution-failed", f"{name}: {said}" if said else name)


def error_json(failure: TypedError, redactor: Redactor) -> JsonObject:
    """Return ``failure`` as the error of an event: without secrets, and valid under its schema."""
    plain = describe(failure)
    kind, message = plain.type, plain.message
    # A type has the form of a name, so one that holds a secret cannot name it instead.
    proper = len(kind) <= _TYPE_BOUND and _ERROR_TYPE.fullmatch(kind) is not None
    if not proper or redactor.text(kind) != kind:
        kind, message = "execution-failed", f"The error type {kind!r} is not one. {message or ''}"
    error: JsonObject = {"type": kind}
    if message is not None:
        # Secrets are replaced first: a message cut inside one would show its beginning, and one
        # with a character that cannot be written would not be found once that is replaced.
        written = redactor.text(message).encode("utf-8", "replace").decode()
        text = redactor.text(written)[:MESSAGE_BOUND]
        if text:
            error["message"] = text
    if plain.payload is not ABSENT:
        try:
            payload = json_data(plain.payload)
        except NotJsonError:
            return error
        error["payload"] = redactor.value(payload)
    return error
