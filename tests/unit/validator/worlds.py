"""Worlds of manifests checked by a chosen set of rules, for the tests of the rules."""

from collections.abc import Collection, Mapping

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.documents import Parsed
from processgrid.core.validator import (
    Document,
    Environment,
    Link,
    Registry,
    World,
    discover,
    validate,
)
from processgrid.core.validator.context import Context
from processgrid.core.validator.engine import accept

SCHEMAS = _spec.schema_set()

type Files = Mapping[str, bytes | Link]


def world(
    manifests: Mapping[str, JsonValue],
    *,
    files: Files | None = None,
    environment: Environment | None = None,
    registry: Registry | None = None,
) -> World:
    """Return the world of ``manifests``, given already read, and the files and contexts given.

    A file of ``files`` whose name ends in ``.yaml`` is a document of manifests as well.
    """
    documents = [Document(name, Parsed(value)) for name, value in manifests.items()]
    documents += [
        Document(name, content)
        for name, content in (files or {}).items()
        if name.endswith(".yaml") and isinstance(content, bytes)
    ]
    return World(tuple(documents), files, environment, registry)


def context_of(
    manifests: Mapping[str, JsonValue],
    *,
    files: Files | None = None,
    registry: Registry | None = None,
) -> Context:
    """Return the context of the manifests, files and registry, as the rules receive it."""
    return accept(world(manifests, files=files, registry=registry), SCHEMAS)[0]


def check(
    codes: Collection[str],
    manifests: Mapping[str, JsonValue],
    *,
    files: Files | None = None,
    environment: Environment | None = None,
    registry: Registry | None = None,
) -> list[Diagnostic]:
    """Return the diagnostics of the rules of ``codes`` for the world, and every ``PGS`` one."""
    rules = [registered for registered in discover() if registered.code in codes]
    given = world(manifests, files=files, environment=environment, registry=registry)
    return validate(given, SCHEMAS, rules)


def where(found: list[Diagnostic]) -> list[tuple[str, str | None, str]]:
    """Return the code, source and pointer of each diagnostic."""
    return [(d.code, d.source, d.pointer) for d in found]


def told(found: list[Diagnostic]) -> list[tuple[str, str | None]]:
    """Return the message and the description of the fix of each diagnostic."""
    return [(d.message, d.fix.description if d.fix else None) for d in found]


def closed(**properties: JsonValue) -> JsonObject:
    """Return a closed record of ``properties``, each required."""
    required: list[JsonValue] = [*sorted(properties)]
    return {
        "type": "object",
        "properties": dict(properties),
        "required": required,
        "additionalProperties": False,
    }
