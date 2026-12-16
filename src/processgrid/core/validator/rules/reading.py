"""The rules of "Reading and schema validity": ``PGV001`` to ``PGV011``.

Reading (``processgrid.core.documents``) and the rules of the type profile
(``processgrid.core.schema.validation.check_types``) find these violations; each rule here reports
those of its code. A reference of a type to a schema file of the package needs the files of the
packages, and is resolved here: the file is inside the package and exists, is a JSON document and a
profile schema, and has the definition the reference names (``PGV006``).
"""

from collections.abc import Iterator

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import child
from processgrid.core.documents import Parsed, read_json
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.types import NoSchemaError, Type
from processgrid.core.schema.validation import TYPE_REFERENCE
from processgrid.core.validator.content import with_files
from processgrid.core.validator.context import Context
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Found, Manifest, Outside

_SCHEMA_MAPS = frozenset({"properties", "$defs"})
_SCHEMA_LISTS = frozenset({"anyOf", "oneOf", "prefixItems"})
_SCHEMA_SINGLE = frozenset({"items", "additionalProperties", "propertyNames"})


def _unreadable(context: Context, code: str) -> Iterator[Finding]:
    for source, diagnostics in sorted(context.unreadable.items()):
        yield from (Finding.of(d, source) for d in diagnostics if d.code == code)


def _types(context: Context, code: str) -> Iterator[Finding]:
    for manifest in context.manifests:
        problems = context.type_problems(manifest)
        yield from (Finding.of(d, manifest.source) for d in problems if d.code == code)


@rule("PGV001")
def not_one_document(context: Context) -> Iterator[Finding]:
    """Report that a file of manifests is not exactly one YAML document that can be parsed."""
    return _unreadable(context, "PGV001")


@rule("PGV002")
def duplicate_key(context: Context) -> Iterator[Finding]:
    """Report that a mapping has a duplicate key."""
    return _unreadable(context, "PGV002")


@rule("PGV003")
def not_json_data(context: Context) -> Iterator[Finding]:
    """Report that the data is not JSON data."""
    return _unreadable(context, "PGV003")


@rule("PGV004")
def pattern_not_portable(context: Context) -> Iterator[Finding]:
    """Report that a pattern of a type is not in the portable subset of regular expressions."""
    return _types(context, "PGV004")


@rule("PGV005")
def union_not_discriminated(context: Context) -> Iterator[Finding]:
    """Report a union of a type that is not disjoint, or whose objects are not discriminated."""
    return _types(context, "PGV005")


@rule("PGV006")
def reference_unresolved(context: Context) -> Iterator[Finding]:
    """Report that a reference of a type names no definition of its root."""
    return _types(context, "PGV006")


@rule("PGV007")
def recursion_not_guarded(context: Context) -> Iterator[Finding]:
    """Report that a cycle of references of a type passes through no constructor."""
    return _types(context, "PGV007")


@rule("PGV008")
def required_not_declared(context: Context) -> Iterator[Finding]:
    """Report that a name in ``required`` is not declared in ``properties``."""
    return _types(context, "PGV008")


@rule("PGV009")
def literal_of_another_type(context: Context) -> Iterator[Finding]:
    """Report that a ``const`` or ``enum`` value is not of the declared type."""
    return _types(context, "PGV009")


@rule("PGV010")
def bounds_admit_nothing(context: Context) -> Iterator[Finding]:
    """Report that the bounds of a schema admit no value."""
    return _types(context, "PGV010")


@rule("PGV011")
def items_false_without_prefix(context: Context) -> Iterator[Finding]:
    """``items: false`` stands without ``prefixItems``."""
    return _types(context, "PGV011")


def _references(schema: JsonValue, at: str) -> Iterator[tuple[str, str]]:
    """Yield the pointer and value of every ``$ref`` of the schema ``schema`` at ``at``."""
    if not isinstance(schema, dict):
        return
    reference = schema.get("$ref")
    if isinstance(reference, str):
        yield child(at, "$ref"), reference
    for keyword, value in schema.items():
        if keyword in _SCHEMA_MAPS and isinstance(value, dict):
            for name, member in value.items():
                yield from _references(member, child(child(at, keyword), name))
        elif keyword in _SCHEMA_LISTS and isinstance(value, list):
            for index, item in enumerate(value):
                yield from _references(item, child(child(at, keyword), index))
        elif keyword in _SCHEMA_SINGLE:
            yield from _references(value, child(at, keyword))


def _file_problem(  # noqa: PLR0911 - one return for each reason, and one for none
    context: Context, manifest: Manifest, reference: str
) -> str | None:
    """Return why the reference to a schema file does not resolve; ``None`` when it does."""
    path, _, fragment = reference.partition("#")
    found = context.resolve_file(manifest, path)
    if isinstance(found, Outside):
        return f"the path '{path}' leads outside the package"
    if not isinstance(found, Found):
        return f"the file '{path}' does not exist{found.reason}"
    if found.content is None:
        return f"the file '{path}' is a manifest, not a JSON document"
    reading = read_json(found.content)
    if not isinstance(reading, Parsed):
        return f"the file '{path}' is not a JSON document"
    schema = reading.value
    if context.schemas.validate(schema, TYPE_REFERENCE) or check_profile(Type(schema)):
        return f"the file '{path}' is not a schema of the type profile"
    try:
        # The meta-schema admits only a fragment that is a pointer, so the pointer is well formed.
        Type(schema, fragment).follow()
    except NoSchemaError:
        return f"the file '{path}' has no schema at '#{fragment}'"
    return None


@rule("PGV006", needs=["files"])
def file_reference_unresolved(context: Context) -> Iterator[Finding]:
    """Report that a reference of a type to a schema file of the package does not resolve."""
    for manifest in with_files(context):
        for position in context.type_positions(manifest):
            schema = Type(manifest.value, position).schema
            for pointer, reference in _references(schema, position):
                if reference.startswith("#"):
                    continue
                problem = _file_problem(context, manifest, reference)
                if problem is not None:
                    yield Finding(
                        source=manifest.source,
                        pointer=pointer,
                        message=f"The reference '{reference}' does not resolve: {problem}.",
                        fix="Name a schema file of the package that exists, and its definition.",
                    )
