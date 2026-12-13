"""The counterexamples of "not assignable" answers, checked by the engine's schema validation.

A counterexample is a value that the source accepts and the target rejects, each at the position
the answer names. ``check_witnesses`` decides pairs and validates each counterexample it gets
against the two positions, by the whole schemas and with the validator of manifests, not with the
comparison's own validator of scalars.
"""

from urllib.parse import quote

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Absent
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.types import Type
from processgrid.core.schema.validation import SchemaSet
from processgrid.core.schema.verdict import NotAssignable

_BASE = "https://example.test/"


def _side(name: str, side: str, schema: JsonValue, pointer: str) -> dict[str, JsonValue]:
    """Return the files of one side: its document, and a schema that refers to the position."""
    document = f"witness/{name}/{side}.schema.json"
    position = f"witness/{name}/{side}-at.schema.json"
    root: JsonObject = schema if isinstance(schema, dict) else {"allOf": [schema]}
    fragment = quote(pointer, safe="/~$")
    written: JsonObject = {**root, "$id": _BASE + document}
    referring: JsonObject = {"$id": _BASE + position, "$ref": f"{side}.schema.json#{fragment}"}
    return {document: written, position: referring}


def check_witnesses(pairs: dict[str, tuple[JsonValue, JsonValue]]) -> int:
    """Decide each named pair and check every counterexample given; return how many there were.

    The names must be usable in a path. A counterexample that the source position rejects, or that
    the target position accepts, fails an assertion that names the pair.
    """
    files: dict[str, JsonValue] = {path: _spec.read(path) for path in _spec.files()}
    found: list[tuple[str, JsonValue]] = []
    for name, (source, target) in pairs.items():
        verdict = assignable(Type(source), Type(target))
        if not isinstance(verdict, NotAssignable) or isinstance(verdict.counterexample, Absent):
            continue
        files |= _side(name, "source", source, verdict.source_pointer)
        files |= _side(name, "target", target, verdict.target_pointer)
        found.append((name, verdict.counterexample))
    if not found:
        return 0
    schemas = SchemaSet(files)
    for name, value in found:
        at_source = f"witness/{name}/source-at.schema.json"
        at_target = f"witness/{name}/target-at.schema.json"
        assert schemas.validate(value, at_source) == (), (name, value, "the source rejects it")
        assert schemas.validate(value, at_target) != (), (name, value, "the target accepts it")
    return len(found)
