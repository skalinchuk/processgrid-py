"""Reading the members of a manifest valid under its schema, and of the values in it."""

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.validator.resolve import Manifest


def member(value: JsonValue, name: str) -> JsonObject:
    """Return the object at ``name`` of ``value``, ``{}`` when there is none."""
    found = value.get(name) if isinstance(value, dict) else None
    return found if isinstance(found, dict) else {}


def items(value: JsonValue, name: str) -> list[JsonValue]:
    """Return the array at ``name`` of ``value``, ``[]`` when there is none."""
    found = value.get(name) if isinstance(value, dict) else None
    return found if isinstance(found, list) else []


def text(value: JsonValue, name: str) -> str | None:
    """Return the string at ``name`` of ``value``, ``None`` when there is none."""
    found = value.get(name) if isinstance(value, dict) else None
    return found if isinstance(found, str) else None


def spec_of(manifest: Manifest) -> JsonObject:
    """Return the ``spec`` of a manifest, ``{}`` when it has none."""
    return member(manifest.value, "spec")
