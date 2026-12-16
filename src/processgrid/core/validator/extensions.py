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

from collections.abc import Iterator
from dataclasses import dataclass
from urllib.parse import urldefrag, urljoin

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, child
from processgrid.core.documents import Parsed, read_json
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.types import NoSchemaError, Type
from processgrid.core.schema.validation import TYPE_REFERENCE
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Found, Manifest, resolve_file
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
"""The URI under which a document or a file of the world is named when a type refers to another.

A relative reference of a type resolves against the URI of the document that holds it, as a path
resolves against the directory of its manifest.
"""

_SCHEMA_MAPS = frozenset({"properties", "$defs"})
_SCHEMA_LISTS = frozenset({"anyOf", "oneOf", "prefixItems"})
_SCHEMA_SINGLE = frozenset({"items", "additionalProperties", "propertyNames"})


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


def _references(schema: JsonValue) -> Iterator[str]:
    """Yield every ``$ref`` of the schema ``schema``, in document order."""
    if not isinstance(schema, dict):
        return
    reference = schema.get("$ref")
    if isinstance(reference, str):
        yield reference
    for keyword, value in schema.items():
        if keyword in _SCHEMA_MAPS and isinstance(value, dict):
            for member in value.values():
                yield from _references(member)
        elif keyword in _SCHEMA_LISTS and isinstance(value, list):
            for item in value:
                yield from _references(item)
        elif keyword in _SCHEMA_SINGLE:
            yield from _references(value)


def _schema_file(context: Context, holder: Manifest, uri: str, reference: str) -> JsonValue | None:
    """Return the schema file that ``reference``, in the document at ``uri``, names, if it is one.

    The file is resolved as a file reference is, inside the package of ``holder``.
    """
    files = context.world.files_for(holder.source)
    if files is None:
        return None
    directory = uri.removeprefix(BASE).rpartition("/")[0]
    path = reference.partition("#")[0]
    found = resolve_file(files, context.world.names, directory, holder.root, path)
    if not isinstance(found, Found) or found.content is None:
        return None
    reading = read_json(found.content)
    if not isinstance(reading, Parsed):
        return None
    schema = reading.value
    if context.schemas.validate(schema, TYPE_REFERENCE) or check_profile(Type(schema)):
        return None
    return schema


def _documents(context: Context, holder: Manifest, pointer: str) -> dict[str, JsonValue] | None:
    """Return the type at ``pointer`` of ``holder`` and the schema files it reaches, by URI.

    ``None`` when the type is not a profile schema or a reference reaches no schema file.
    """
    if not context.type_accepted(holder, pointer):
        return None
    documents: dict[str, JsonValue] = {BASE + holder.source: Type(holder.value, pointer).schema}
    waiting = list(documents)
    while waiting:
        uri = waiting.pop()
        for reference in _references(documents[uri]):
            target = urldefrag(urljoin(uri, reference)).url
            if target in documents:
                continue
            schema = _schema_file(context, holder, uri, reference)
            if schema is None:
                return None
            documents[target] = schema
            waiting.append(target)
    return documents


def documents_of(context: Context, holder: Manifest, pointer: str) -> dict[str, JsonValue] | None:
    """Return the documents of the type at ``pointer`` of ``holder`` (``_documents``), cached."""
    key = (documents_of, holder.source, pointer)
    return context.memo(key, lambda: _documents(context, holder, pointer))


@dataclass(frozen=True, slots=True)
class Root:
    """The root schema of a type, its references followed, and its pointer in the manifest.

    ``pointer`` is ``None`` when the root lies in a schema file of the package.
    """

    schema: JsonValue
    pointer: str | None


def type_root(context: Context, holder: Manifest, pointer: str) -> Root | None:
    """Return the root of the type at ``pointer`` of ``holder``; ``None`` when it is not used."""
    documents = documents_of(context, holder, pointer)
    if documents is None:
        return None
    start = BASE + holder.source
    uri, at = start, ""
    schema = documents[uri]
    followed: set[tuple[str, str]] = set()
    while isinstance(schema, dict) and isinstance(schema.get("$ref"), str):
        if (uri, at) in followed:
            return None
        followed.add((uri, at))  # pragma: no mutate - a mutant loops for ever on a cycle
        uri, at = urldefrag(urljoin(uri, str(schema["$ref"])))
        try:
            schema = Type(documents[uri], at).schema
        except NoSchemaError:
            return None
    return Root(schema, pointer + at if uri == start else None)


def validate(
    context: Context, holder: Manifest, pointer: str, value: JsonValue
) -> tuple[Diagnostic, ...] | None:
    """Return the violations of ``value`` against the type at ``pointer`` of ``holder``.

    Their pointers point into ``value``. ``None`` when the type is not used or the validation is
    not decided.
    """
    documents = documents_of(context, holder, pointer)
    if documents is None:
        return None
    return context.schemas.validate_value(value, documents, BASE + holder.source)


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
