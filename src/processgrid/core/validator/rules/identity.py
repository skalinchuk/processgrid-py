"""The rules of "Identity and reference resolution": ``PGV012`` to ``PGV020``.

Identity is checked among the manifests of one package, or among those of no package: two
packages of a graph may each hold a manifest of the same kind, name and version for their own use
("The lockfile"), and each resolves to its own. References and names are resolved by the context
(``processgrid.core.validator.resolve``); a reference that does not resolve because a manifest it
may name was rejected earlier is not reported. File references are resolved from the directory of
their manifest, inside its package, and need the files of the packages.
"""

from collections.abc import Iterator

from processgrid.core.diagnostics import Span
from processgrid.core.validator.content import with_files
from processgrid.core.validator.context import Context
from processgrid.core.validator.positions import Reference
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import (
    Ambiguous,
    Found,
    Manifest,
    OtherKind,
    Outside,
    Resolution,
    Unavailable,
)
from processgrid.core.validator.versions import parse_range

MAX_NAME = 63
"""The longest name of a manifest."""


type Identity = tuple[str | None, str, str, tuple[object, ...] | None]


def _identity(manifest: Manifest) -> Identity:
    # A manifest of another kind has no version, even where its metadata gives one. Versions that
    # differ only in build metadata are the same version ("Identity" of the versioning chapter).
    version = None if manifest.version is None else manifest.version.key()
    return (manifest.root, manifest.kind, manifest.name, version)


@rule("PGV012")
def same_identity(context: Context) -> Iterator[Finding]:
    """Report two manifests of one kind, one name and, for a versioned kind, one version."""
    groups: dict[Identity, list[Manifest]] = {}
    for manifest in context.manifests:
        groups.setdefault(_identity(manifest), []).append(manifest)
    for (_, kind, name, _), group in groups.items():
        for manifest in group if len(group) > 1 else []:
            other = next(m for m in group if m is not manifest)
            written = f" of version {other.version}" if other.version is not None else ""
            yield Finding(
                source=manifest.source,
                pointer="/metadata",
                message=f"Another {kind} named '{name}'{written} is in {other.source}.",
                fix="Rename one of them, or give it another version.",
            )


def _ranged(context: Context) -> Iterator[tuple[Manifest, Reference]]:
    for manifest in context.manifests:
        for reference in context.references(manifest):
            if reference.ranged:
                yield manifest, reference


@rule("PGV013")
def name_too_long(context: Context) -> Iterator[Finding]:
    """Report that the name in a reference is longer than 63 characters."""
    for manifest, reference in _ranged(context):
        name = reference.name
        if len(name) > MAX_NAME:
            yield Finding(
                source=manifest.source,
                pointer=reference.pointer,
                message=f"The name '{name}' is longer than {MAX_NAME} characters.",
                fix=f"Use a name of at most {MAX_NAME} characters.",
                span=Span(0, len(name)),
            )


@rule("PGV014")
def range_admits_nothing(context: Context) -> Iterator[Finding]:
    """Report that a version range admits no version."""
    for manifest, reference in _ranged(context):
        text = reference.range or ""
        interval = parse_range(text)
        if interval is not None and interval.is_empty():
            start = len(reference.name) + 1
            yield Finding(
                source=manifest.source,
                pointer=reference.pointer,
                message=f"The range '{text}' admits no version.",
                fix="Write a range whose lower bound is below its upper bound.",
                span=Span(start, start + len(text)),
            )


def _resolutions(context: Context) -> Iterator[tuple[Manifest, Reference, Resolution]]:
    for manifest in context.manifests:
        for reference in context.references(manifest):
            yield manifest, reference, context.resolve(manifest, reference)


def _kinds(reference: Reference) -> str:
    kinds = reference.kinds
    return kinds[0] if len(kinds) == 1 else ", ".join(kinds[:-1]) + " or " + kinds[-1]


@rule("PGV015")
def unresolved(context: Context) -> Iterator[Finding]:
    """Report that a reference or name resolves to no manifest that the referring manifest sees."""
    for manifest, reference, resolution in _resolutions(context):
        if not isinstance(resolution, Unavailable):
            continue
        kinds = _kinds(reference)
        within = f" in the range '{reference.range}'" if reference.ranged else ""
        versions = resolution.versions
        available = f"; the versions are {', '.join(versions)}" if versions else ""
        candidates = ", ".join(resolution.candidates) or "none is available"
        yield Finding(
            source=manifest.source,
            pointer=reference.pointer,
            message=f"No {kinds} named '{reference.name}'{within} is available{available}.",
            fix=f"Refer to an available {kinds}: {candidates}.",
        )


@rule("PGV016")
def other_kind(context: Context) -> Iterator[Finding]:
    """Report that a reference or name names only manifests of kinds its position does not allow."""
    for manifest, reference, resolution in _resolutions(context):
        if isinstance(resolution, OtherKind):
            found = " and a ".join(resolution.found)
            kinds = _kinds(reference)
            yield Finding(
                source=manifest.source,
                pointer=reference.pointer,
                message=f"'{reference.name}' is a {found}, but a {kinds} is required here.",
                fix=f"Use a step or member that takes a {found}, or refer to a {kinds}.",
            )


@rule("PGV017")
def ambiguous(context: Context) -> Iterator[Finding]:
    """Report a reference that names manifests of several kinds, or seen from several packages."""
    for manifest, reference, resolution in _resolutions(context):
        if isinstance(resolution, Ambiguous):
            candidates = "; ".join(m.describe() for m in resolution.candidates)
            yield Finding(
                source=manifest.source,
                pointer=reference.pointer,
                message=f"The reference '{reference.text}' is ambiguous: {candidates}.",
                fix="Rename one of the manifests, or depend on only one of the packages.",
            )


@rule("PGV018", needs=["files"])
def file_outside(context: Context) -> Iterator[Finding]:
    """Report that the path of a file reference leads outside the package."""
    for manifest in with_files(context):
        for reference in context.file_references(manifest):
            if isinstance(context.resolve_file(manifest, reference.path), Outside):
                yield Finding(
                    source=manifest.source,
                    pointer=reference.pointer,
                    message=f"The path '{reference.path}' leads outside the package.",
                    fix="Move the file into the package and refer to it there.",
                )


@rule("PGV019", needs=["files"])
def file_missing(context: Context) -> Iterator[Finding]:
    """Report that the file of a file reference does not exist, or is not a regular file."""
    for manifest in with_files(context):
        for reference in context.file_references(manifest):
            found = context.resolve_file(manifest, reference.path)
            if not isinstance(found, Found | Outside):
                yield Finding(
                    source=manifest.source,
                    pointer=reference.pointer,
                    message=f"The file '{reference.path}' does not exist{found.reason}.",
                    fix=f"Refer to a file that exists in the package, not '{found.path}'.",
                )


@rule("PGV020", needs=["files"])
def file_not_text(context: Context) -> Iterator[Finding]:
    """Report that a file that its member requires to be text is not UTF-8 text."""
    for manifest in with_files(context):
        for reference in context.file_references(manifest):
            found = context.resolve_file(manifest, reference.path)
            if not (reference.text and isinstance(found, Found) and found.content is not None):
                continue
            try:
                found.content.decode("utf-8")
            except UnicodeDecodeError:
                yield Finding(
                    source=manifest.source,
                    pointer=reference.pointer,
                    message=f"The file '{reference.path}' is not UTF-8 text.",
                    fix="Save the file as UTF-8.",
                )
