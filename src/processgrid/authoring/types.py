"""The type of a manifest for a Python type, and the way its values are read and written."""

from typing import Literal, cast

from pydantic import TypeAdapter, ValidationError
from pydantic.errors import PydanticSchemaGenerationError, PydanticUserError
from pydantic_core import PydanticSerializationError

from processgrid.authoring.normalisation import profile_type
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.documents import Parsed, read_json
from processgrid.ports import TypedError
from processgrid.runtime.jsondata import json_data, write_json


class SkillError(Exception):
    """A function that cannot be a skill. ``diagnostics`` say what is wrong with its types."""

    def __init__(self, message: str, diagnostics: tuple[Diagnostic, ...] = ()) -> None:
        """Say what is wrong; each of ``diagnostics`` is at its place in the emitted schema."""
        lines = [f"{each.code} at '{each.pointer}': {each.message}" for each in diagnostics]
        super().__init__("\n".join([message, *lines]))
        self.diagnostics: tuple[Diagnostic, ...] = diagnostics


def type_name(native: object) -> str:
    """Return ``native`` as people know it."""
    return native.__qualname__ if isinstance(native, type) else repr(native)


def _form(native: object) -> type[object]:
    """Return ``native`` as what ``TypeAdapter`` takes: any annotation, not classes alone."""
    return cast("type[object]", native)


def _problems(failure: ValidationError) -> str:
    """Return what is wrong with a value, without the value: it may not be shown to everybody."""
    found = failure.errors(include_url=False, include_context=False, include_input=False)
    return "; ".join(
        f"{'.'.join(map(str, each['loc'])) or 'the value'}: {each['type']}" for each in found
    )


class NativeType:
    """A Python type with what Pydantic knows about it."""

    def __init__(self, native: object, mode: Literal["validation", "serialization"]) -> None:
        """Take ``native`` as the type of an input (``validation``) or of an output."""
        self.name = type_name(native)
        try:
            self._adapter: TypeAdapter[object] = TypeAdapter(_form(native))
            emitted = json_data(self._adapter.json_schema(mode=mode))
        except (PydanticSchemaGenerationError, PydanticUserError) as problem:
            raise SkillError(f"{self.name} has no JSON Schema: {problem.message}") from problem
        # A schema that Pydantic emits is an object.
        assert isinstance(emitted, dict)  # noqa: S101 - see above
        self.schema: JsonObject
        self.schema, problems = profile_type(emitted)
        if problems:
            raise SkillError(f"{self.name} has no type of the type profile", problems)

    def read(self, value: JsonValue) -> object:
        """Return the JSON data ``value`` as a value of the type."""
        try:
            return self._adapter.validate_json(write_json(value))
        except ValidationError as failure:
            message = f"The input is not a {self.name}: {_problems(failure)}"
            raise TypedError("input-invalid", message) from None

    def write(self, value: object) -> JsonValue:
        """Return ``value``, which a function returned, as JSON data."""
        try:
            text = self._adapter.dump_json(self._adapter.validate_python(value), by_alias=True)
        except ValidationError as failure:
            message = f"What was returned is not a {self.name}: {_problems(failure)}"
            raise TypedError("output-invalid", message) from None
        except PydanticSerializationError:
            message = f"What was returned cannot be written as a {self.name}"
            raise TypedError("output-invalid", message) from None
        reading = read_json(text)
        if not isinstance(reading, Parsed):
            raise TypedError("output-invalid", "What was returned cannot be written as JSON.")
        return reading.value
