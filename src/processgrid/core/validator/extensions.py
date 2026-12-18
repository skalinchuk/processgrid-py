"""What the packages of a world declare, and the types their declarations give.

A package extends the core in four ways ("Extension points"), each a map of its descriptor's
``spec``: ``effects``, ``triggerTypes``, ``connectionTypes`` and ``adapters``. A declaration is
visible to the manifests of the declaring package and of every package that depends on it
directly; a manifest of no package sees none (a world without a descriptor has "no declarations of
packages"). ``available`` gives what one manifest sees, or ``None`` when that is not known: the
descriptor of its package was rejected, or a dependency of its package resolves to no package of
the world, so that a name the manifest uses may be declared where it cannot be seen.

The core's own vocabulary is here too: the core effects, the read-only ones, and the built-in
connection type ``model-provider``.

A declaration holds types: the configuration of a connection type or an adapter, the ``config`` and
``context`` of a trigger type. ``type_root`` gives the root schema of such a type, its references
followed, and ``validate`` checks a value against it. A type is a document of its own, written
inline or in schema files of the package that it refers to; a type that the profile rejects, or
whose references do not resolve, is not used, and both give ``None``.
"""

from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, child
from processgrid.core.validator.bundling import bundle, definition_at
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.values import member, spec_of

CORE_EFFECTS = (
    "network.read",
    "network.write",
    "filesystem.read",
    "filesystem.write",
    "database.read",
    "database.write",
    "message.send",
    "money.move",
    "code.execute",
    "model.invoke",
)
"""The effects the specification defines, in the order of its table."""

READ_ONLY_EFFECTS = frozenset({"network.read", "filesystem.read", "database.read", "model.invoke"})
"""The effects that change nothing outside the engine; every other effect may."""

MODEL_INVOKE = "model.invoke"
"""The effect of calling a model."""

MODEL_PROVIDER = "model-provider"
"""The one built-in connection type."""

MODEL_PROVIDER_CONFIGURATION = "schemas/common/model-provider-configuration.schema.json"
"""The schema of the configuration of a ``model-provider`` connection."""

MODEL_PROVIDER_SECRETS = {"credentials": False}
"""The secrets of ``model-provider``, each with whether it is required."""

MEMBERS = ("effects", "triggerTypes", "connectionTypes", "adapters")
"""The members of a descriptor's ``spec`` that declare."""

BASE = "https://package.invalid/"
"""The URI below which the type of a declaration is named when a value is validated against it."""


@dataclass(frozen=True, slots=True)
class Declaration:
    """A name a package declares: its descriptor, the declaration's pointer there and its value.

    ``value`` is the declaration itself: a description, and the types and secrets of its member.
    """

    name: str
    holder: Manifest
    pointer: str
    value: JsonObject


def _descriptors(context: Context, manifest: Manifest) -> list[Manifest] | None:
    """Return the descriptors whose declarations ``manifest`` sees; ``None`` when that is not known.

    They are the descriptors of its own package and of the packages it depends on directly.
    """
    own = context.package_of(manifest)
    if own is None:
        return []
    if own.descriptor is None:
        return None
    found = [own.descriptor]
    for name, _ in own.dependencies:
        dependency = context.resolver.dependency(own, name)
        if dependency is None or dependency.descriptor is None:
            return None
        if dependency is not own:
            found.append(dependency.descriptor)
    return found


def _declared(descriptors: list[Manifest], kind: str) -> dict[str, Declaration]:
    found: dict[str, Declaration] = {}
    for holder in descriptors:
        declared = member(spec_of(holder), kind)
        for name in declared:
            at = child(child("/spec", kind), name)
            found.setdefault(name, Declaration(name, holder, at, member(declared, name)))
    return found


def available(context: Context, manifest: Manifest, member: str) -> dict[str, Declaration] | None:
    """Return the declarations of ``member`` that ``manifest`` sees, by name.

    ``member`` is one of ``MEMBERS``. ``None`` when what the manifest sees is not known.
    """
    if member not in MEMBERS:
        raise ValueError(f"no package declares {member!r}")

    def compute() -> dict[str, Declaration] | None:
        descriptors = _descriptors(context, manifest)
        return None if descriptors is None else _declared(descriptors, member)

    return context.memo((available, manifest.root, member), compute)


def closest(name: str, candidates: list[str]) -> str | None:
    """Return the candidate that differs least from ``name``, when one is close enough."""
    best: tuple[int, str] | None = None
    for candidate in candidates:
        apart = distance(name, candidate)
        if apart * 3 <= max(len(name), len(candidate)) and (best is None or apart < best[0]):
            best = (apart, candidate)
    return None if best is None else best[1]


def distance(first: str, second: str) -> int:
    """Return the number of characters inserted, deleted or replaced to turn one into the other."""
    row = list(range(len(second) + 1))
    for index, character in enumerate(first, start=1):
        previous, row[0] = row[0], index
        for column, other in enumerate(second, start=1):
            current = min(row[column] + 1, row[column - 1] + 1, previous + (character != other))
            previous, row[column] = row[column], current
    return row[-1]


@dataclass(frozen=True, slots=True)
class Root:
    """The root schema of a type, its references followed, and its pointer in the manifest.

    ``pointer`` is ``None`` when the root lies in a schema file of the package.
    """

    schema: JsonValue
    pointer: str | None


def type_root(context: Context, holder: Manifest, pointer: str) -> Root | None:
    """Return the root of the type at ``pointer`` of ``holder``; ``None`` when it is not used."""
    found = bundle(context, holder, pointer)
    if found.type is None:
        return None
    root = found.type.follow()
    in_file = definition_at(root.pointer) in found.carried
    return Root(root.schema, None if in_file else pointer + root.pointer)


def validate(
    context: Context, holder: Manifest, pointer: str, value: JsonValue
) -> tuple[Diagnostic, ...] | None:
    """Return the violations of ``value`` against the type at ``pointer`` of ``holder``.

    Their pointers point into ``value``. ``None`` when the type is not used or the validation is
    not decided.
    """
    found = bundle(context, holder, pointer).type
    if found is None:
        return None
    uri = BASE + holder.source
    return context.schemas.validate_value(value, {uri: found.document}, uri)


def is_record(schema: JsonValue) -> bool:
    """Whether ``schema`` is a record: an object whose ``additionalProperties`` is a boolean."""
    return (
        isinstance(schema, dict)
        and schema.get("type") == "object"
        and isinstance(schema.get("additionalProperties"), bool)
    )


def is_closed_record(schema: JsonValue) -> bool:
    """Whether ``schema`` is a closed record: an object with ``additionalProperties: false``."""
    return is_record(schema) and isinstance(schema, dict) and not schema["additionalProperties"]
