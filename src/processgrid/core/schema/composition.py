"""Types composed from the types of several documents, as one schema of the type profile.

A type of the profile is a schema at its position in a document, and a reference in it names a
definition of that document (``processgrid.core.schema.types``). Static validation builds types
out of types of other documents: the type of a value is a record of the types its members read
from the scopes, the scope ``steps`` a record of the output types of other manifests. ``Composer``
puts the schemas of many documents into one: each embedded schema keeps its references, renamed to
the definitions of its own document, which are carried along under a prefix of that document.

``spec_type`` does the same for a schema of the specification, whose references lead into other
files of the specification: the error a step fails with, the identifier of a run, the input of a
metric. Each schema it reaches becomes a definition of one document.
"""

from collections.abc import Callable, Iterator, Mapping

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import child
from processgrid.core.schema.types import Type
from processgrid.core.schema.validation import SchemaSet

DEFINITIONS = "#/$defs/"
"""How a reference to a definition of the same document begins."""

_SCHEMA_MAPS = frozenset({"properties", "$defs"})
_SCHEMA_LISTS = frozenset({"anyOf", "oneOf", "prefixItems"})
_SCHEMA_SINGLE = frozenset({"items", "additionalProperties", "propertyNames"})


def rewrite(schema: JsonValue, rename: Callable[[str], str]) -> JsonValue:
    """Return ``schema`` with every ``$ref`` replaced by ``rename`` of it and no ``$defs``.

    Only the keywords that hold schemas are followed: a ``const``, an ``enum`` or an annotation is
    data, whatever members it has.
    """
    if not isinstance(schema, dict):
        return schema
    rewritten: JsonObject = {}
    for keyword, value in schema.items():
        if keyword == "$ref" and isinstance(value, str):
            rewritten[keyword] = rename(value)
        elif keyword in _SCHEMA_MAPS and isinstance(value, dict):
            if keyword == "properties":
                rewritten[keyword] = {name: rewrite(item, rename) for name, item in value.items()}
        elif keyword in _SCHEMA_LISTS and isinstance(value, list):
            rewritten[keyword] = [rewrite(item, rename) for item in value]
        elif keyword in _SCHEMA_SINGLE:
            rewritten[keyword] = rewrite(value, rename)
        elif keyword not in ("$id", "$schema"):
            rewritten[keyword] = value
    return rewritten


def references(schema: JsonValue, at: str = "") -> Iterator[tuple[str, str]]:
    """Yield the pointer and value of every ``$ref`` of the schema ``schema`` at ``at``.

    Those of its ``$defs`` are among them. Only the keywords that hold schemas are followed.
    """
    if not isinstance(schema, dict):
        return
    reference = schema.get("$ref")
    if isinstance(reference, str):
        yield child(at, "$ref"), reference
    for keyword, value in schema.items():
        if keyword in _SCHEMA_MAPS and isinstance(value, dict):
            for name, member in value.items():
                yield from references(member, child(child(at, keyword), name))
        elif keyword in _SCHEMA_LISTS and isinstance(value, list):
            for index, item in enumerate(value):
                yield from references(item, child(child(at, keyword), index))
        elif keyword in _SCHEMA_SINGLE:
            yield from references(value, child(at, keyword))


class Composer:
    """Embeds schemas of several documents in one, renaming their definitions (see the module)."""

    def __init__(self) -> None:
        """Start a document without definitions."""
        self.definitions: JsonObject = {}
        self._prefixes: dict[int, str] = {}
        self._documents: list[JsonValue] = []

    def embed(self, position: Type) -> JsonValue:
        """Return the schema at ``position`` as it is written inside the composed document."""
        document = position.document
        key = id(document)
        if key not in self._prefixes:
            prefix = f"t{len(self._prefixes)}."
            self._prefixes[key] = prefix
            # The document is kept, so that its identity is not given to another while composing.
            self._documents.append(document)  # pragma: no mutate - only keeps it alive
            definitions = document.get("$defs") if isinstance(document, dict) else None
            for name, definition in (definitions if isinstance(definitions, dict) else {}).items():
                self.definitions[prefix + name] = self._renamed(definition, prefix)
        return self._renamed(position.schema, self._prefixes[key])

    @staticmethod
    def _renamed(schema: JsonValue, prefix: str) -> JsonValue:
        return rewrite(schema, lambda ref: DEFINITIONS + prefix + ref.removeprefix(DEFINITIONS))

    def document(self, schema: JsonValue) -> Type:
        """Return ``schema``, built of embedded schemas, as a type with their definitions."""
        if self.definitions and isinstance(schema, dict):
            return Type({**schema, "$defs": dict(self.definitions)})
        return Type(schema)


def compose(build: Callable[[Composer], JsonValue]) -> Type:
    """Return the type that ``build`` writes with the schemas it embeds in one ``Composer``."""
    composer = Composer()
    return composer.document(build(composer))


def _join(base: str, relative: str) -> str:
    """Return the path of ``relative``, written in the file ``base``, from the same root."""
    segments = base.split("/")[:-1]
    for segment in relative.split("/"):
        if segment == "..":
            segments.pop()
        else:
            segments.append(segment)
    return "/".join(segments)


def spec_type(schemas: SchemaSet, path: str, pointer: str = "") -> Type:
    """Return the schema at ``pointer`` of the specification's file ``path`` as one document.

    Every schema that a reference of it reaches, in that file or another, is a definition.
    """
    files: Mapping[str, JsonValue] = schemas.schemas
    names: dict[tuple[str, str], str] = {}
    definitions: JsonObject = {}

    def convert(file: str, at: str) -> JsonValue:
        def rename(reference: str) -> str:
            target, _, fragment = reference.partition("#")
            key = (_join(file, target) if target else file, fragment)
            if key not in names:
                names[key] = f"s{len(names)}"
                definitions[names[key]] = convert(*key)
            return DEFINITIONS + names[key]

        return rewrite(Type(files[file], at).schema, rename)

    root = convert(path, pointer)
    return Type({**root, "$defs": definitions} if definitions and isinstance(root, dict) else root)
