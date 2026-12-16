"""The content that a digest covers, found in the world of a validation.

The digest of a manifest covers its data and every file it refers to ("The digest rule"): every
file reference, every schema file that a type refers to, and every schema file such a file refers
to in turn, each keyed by its path relative to the directory of the manifest. The digest of a
package covers its descriptor and every file of the package. This module finds those files among
the files of the packages, **P**, and computes the digests with ``processgrid.core.digests``.

A digest is ``None`` where it cannot be computed from what the world gives: a number of the data
does not survive canonical JSON (``PGV058``), a file it covers is not given or cannot be found, or a
file is a manifest that was given already read, whose bytes are not known.
"""

from collections.abc import Iterator, Mapping

from processgrid.core._json import JsonValue
from processgrid.core.digests import manifest_digest, package_digest
from processgrid.core.documents import Parsed, read_json
from processgrid.core.schema.types import Type
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Found, Manifest, Package, resolve_file
from processgrid.core.validator.world import nearest_root

_SCHEMA_MAPS = frozenset({"properties", "$defs"})
_SCHEMA_LISTS = frozenset({"anyOf", "oneOf", "prefixItems"})
_SCHEMA_SINGLE = frozenset({"items", "additionalProperties", "propertyNames"})


def schema_files(schema: JsonValue) -> Iterator[str]:
    """Yield the path of every schema file that ``schema`` refers to, without its fragment."""
    if not isinstance(schema, dict):
        return
    reference = schema.get("$ref")
    if isinstance(reference, str) and not reference.startswith("#"):
        yield reference.partition("#")[0]
    for keyword, value in schema.items():
        if keyword in _SCHEMA_MAPS and isinstance(value, dict):
            for member in value.values():
                yield from schema_files(member)
        elif keyword in _SCHEMA_LISTS and isinstance(value, list):
            for item in value:
                yield from schema_files(item)
        elif keyword in _SCHEMA_SINGLE:
            yield from schema_files(value)


def normalise(path: str) -> str:
    """Return ``path`` with its ``.`` segments and every ``name/..`` taken out, lexically.

    A ``..`` that has nothing before it to take out stays, so that the path may still climb.
    """
    segments: list[str] = []
    for segment in path.split("/"):
        if segment in ("", "."):
            continue
        if segment == ".." and segments and segments[-1] != "..":
            segments.pop()
        else:
            segments.append(segment)
    return "/".join(segments)


def _join(directory: str, path: str) -> str:
    # ``normalise`` drops the empty segment of a file at the top.
    return normalise(f"{directory}/{path}")


def _written(context: Context, manifest: Manifest) -> list[tuple[str, bool]]:
    """Return the paths ``manifest`` writes, each with whether it names a schema file."""
    paths = [(reference.path, False) for reference in context.file_references(manifest)]
    for position in context.type_positions(manifest):
        paths += [(path, True) for path in schema_files(Type(manifest.value, position).schema)]
    return paths


def with_files(context: Context) -> Iterator[Manifest]:
    """Yield every manifest whose files are given: none that lies outside every package."""
    for manifest in context.manifests:
        if context.world.files_for(manifest.source) is not None:
            yield manifest


def referred_paths(context: Context, manifest: Manifest) -> tuple[str, ...]:
    """Return the paths that ``manifest`` itself writes: its file references and schema files."""
    return tuple(path for path, _ in _written(context, manifest))


def referred_files(context: Context, manifest: Manifest) -> Mapping[str, bytes] | None:
    """Return the bytes of every file ``manifest`` refers to, by its key in the digest document.

    A schema file is read for the schema files it refers to in turn. ``None`` when a file cannot
    be found among the files of the packages, or when the files are not given and it refers to
    any.
    """
    found: dict[str, bytes] = {}
    pending = [(normalise(path), schema) for path, schema in _written(context, manifest)]
    files = context.world.files_for(manifest.source)
    if files is None:
        return None if pending else found
    while pending:
        key, schema = pending.pop()
        if key in found:
            continue
        resolved = resolve_file(files, context.world.names, manifest.directory, manifest.root, key)
        if not isinstance(resolved, Found) or resolved.content is None:
            return None
        found[key] = resolved.content
        reading = read_json(resolved.content) if schema else None
        if isinstance(reading, Parsed):
            directory = key.rpartition("/")[0]
            pending += [(_join(directory, path), True) for path in schema_files(reading.value)]
    return found


def _digest_of(context: Context, manifest: Manifest) -> str | None:
    files = referred_files(context, manifest)
    if files is None:
        return None
    digest = manifest_digest(manifest.value, files)
    return digest if isinstance(digest, str) else None


def digest_of(context: Context, manifest: Manifest) -> str | None:
    """Return the digest of ``manifest`` with the files it refers to; ``None`` if not known."""
    return context.memo((_digest_of, manifest.source), lambda: _digest_of(context, manifest))


def _package_digest_of(context: Context, package: Package) -> str | None:
    descriptor = package.descriptor
    files = context.files
    if descriptor is None or files is None:
        return None
    roots = context.resolver.roots
    # A name at the top has no leading slash to take off.
    prefix = f"{package.root}/"
    contents: dict[str, bytes] = {}
    for name, content in files.items():
        if isinstance(content, bytes) and nearest_root(name, roots) == package.root:
            contents[name.removeprefix(prefix)] = content
    known = set(files) | {descriptor.source}
    unknown = [
        name
        for name in context.world.names - known
        if context.world.package_of(name, roots) == package.root
    ]
    if unknown:
        return None
    digest = package_digest(descriptor.value, contents)
    return digest if isinstance(digest, str) else None


def package_digest_of(context: Context, package: Package) -> str | None:
    """Return the digest of ``package`` from its descriptor and files; ``None`` if not known.

    It is not known without the files of the packages, without an accepted descriptor, or when a
    manifest of the package other than its descriptor was given already read.
    """
    return context.memo(
        (_package_digest_of, package.root), lambda: _package_digest_of(context, package)
    )
