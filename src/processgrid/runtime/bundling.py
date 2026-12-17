"""Manifests that hold every type they use, for the interpreter, which is given no files.

A type of a manifest may refer to a schema file of its package. ``bundled`` returns the data of a
manifest in which each such reference names a definition in the ``$defs`` of the type itself, so
that the type admits what it admitted and needs no file. The digest of a manifest is always that of
the manifest as it was written.
"""

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import split
from processgrid.core.documents import Parsed, read_json
from processgrid.core.schema.types import Type
from processgrid.core.validator.composition import DEFINITIONS, rewrite
from processgrid.core.validator.content import normalise
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Found, Manifest


class _Bundle:
    """The definitions that one type needs, collected while its references are rewritten."""

    def __init__(self, context: Context, manifest: Manifest) -> None:
        self._context = context
        self._manifest = manifest
        self._names: dict[tuple[str, str], str] = {}
        self._own: JsonObject = {}
        self.definitions: JsonObject = {}

    def convert(self, schema: JsonValue, file: str) -> JsonValue:
        """Return ``schema``, written in the schema file ``file`` ("" for the manifest)."""
        return rewrite(schema, lambda reference: self._rename(reference, file))

    def _rename(self, reference: str, file: str) -> str:
        path, _, fragment = reference.partition("#")
        target = normalise(f"{file.rpartition('/')[0]}/{path}") if path else file
        if not target:
            return reference
        key = (target, fragment)
        if key not in self._names:
            # The definitions of the type itself keep their names; "file0.Sample" is not one.
            taken = {*self.definitions, *self._own}
            name = f"file{len(self._names)}"
            while name in taken:
                name += "_"
            self._names[key] = name
            # The name is known before the definition is converted: a type may be recursive.
            self.definitions[name] = None
            self.definitions[name] = self.convert(Type(self._read(target), fragment).schema, target)
        return DEFINITIONS + self._names[key]

    def _read(self, path: str) -> JsonValue:
        found = self._context.resolve_file(self._manifest, path)
        # Static validation has accepted every reference of the type (PGV006, PGV019).
        assert isinstance(found, Found)  # noqa: S101 - see above
        reading = read_json(found.content or b"")
        assert isinstance(reading, Parsed)  # noqa: S101 - see above
        return reading.value

    def type(self, schema: JsonObject) -> JsonObject:
        """Return the type ``schema`` with its own definitions and those of the files."""
        own = schema.get("$defs")
        self._own = own if isinstance(own, dict) else {}
        root = self.convert(schema, "")
        # rewrite leaves an object an object.
        assert isinstance(root, dict)  # noqa: S101 - see above
        for name, definition in self._own.items():
            self.definitions[name] = self.convert(definition, "")
        return {**root, "$defs": self.definitions} if self.definitions else root


def _put(value: JsonValue, place: tuple[str, ...], new: JsonValue) -> JsonValue:
    """Return a copy of ``value`` with ``new`` at ``place``."""
    if not place:
        return new
    if isinstance(value, list):
        at = int(place[0])
        return [*value[:at], _put(value[at], place[1:], new), *value[at + 1 :]]
    # A place leads through arrays and objects only.
    assert isinstance(value, dict)  # noqa: S101 - see above
    return {**value, place[0]: _put(value[place[0]], place[1:], new)}


def bundled(context: Context, manifest: Manifest) -> JsonObject:
    """Return the data of ``manifest``, a valid one, with no type that refers to a file."""
    value: JsonValue = manifest.value
    for pointer in context.type_positions(manifest):
        schema = Type(manifest.value, pointer).schema
        if isinstance(schema, dict):
            new = _Bundle(context, manifest).type(schema)
            value = _put(value, tuple(split(pointer)), new)
    assert isinstance(value, dict)  # noqa: S101 - a manifest is an object
    return value
