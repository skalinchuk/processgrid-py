"""The rules of "Reading and schema validity": ``PGV001`` to ``PGV011``.

Reading (``processgrid.core.documents``) and the rules of the type profile
(``processgrid.core.schema.validation.check_types``) find these violations; each rule here reports
those of its code. What a type takes from the schema files of its package is found by
``processgrid.core.validator.bundling``: the references that do not resolve (``PGV006``), and the
rules of the profile that are broken only together with a file.
"""

from collections.abc import Iterator

from processgrid.core.validator.bundling import bundle
from processgrid.core.validator.content import with_files
from processgrid.core.validator.context import Context
from processgrid.core.validator.registry import Finding, rule


def _unreadable(context: Context, code: str) -> Iterator[Finding]:
    for source, diagnostics in sorted(context.unreadable.items()):
        yield from (Finding.of(d, source) for d in diagnostics if d.code == code)


def _types(context: Context, code: str) -> Iterator[Finding]:
    for manifest in context.manifests:
        problems = [*context.type_problems(manifest)]
        # What breaks a rule of the profile only together with the schema files it refers to.
        for position in context.type_positions(manifest):
            problems += bundle(context, manifest, position).faults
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


@rule("PGV006", needs=["files"])
def file_reference_unresolved(context: Context) -> Iterator[Finding]:
    """Report that a reference of a type to a schema file of the package does not resolve."""
    for manifest in with_files(context):
        for position in context.type_positions(manifest):
            for found in bundle(context, manifest, position).problems:
                yield Finding(
                    source=manifest.source,
                    pointer=found.pointer,
                    message=f"The reference '{found.reference}' does not resolve: {found.reason}.",
                    fix="Name a schema file of the package that exists, and its definition.",
                )
