"""The package rules of "Versions, packages and the lockfile": ``PGV065``-``PGV072``, ``PGV121``.

A package is known by its descriptor (``processgrid.core.validator.resolve.Package``); a package
whose descriptor its schema rejects takes part in no rule here. Dependencies are selected by the
resolver, one version of each package for each dependency graph. A dependency that no version
satisfies is reported in the graphs of the packages that no other package depends on, once for
each entry of ``dependencies`` that names it in the descriptors of the versions selected; a
dependency that a descriptor that was not accepted may describe is not known, and not reported.
"""

from collections.abc import Iterator

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Fix, Replacement, child
from processgrid.core.schema.types import NoSchemaError, Type
from processgrid.core.validator.context import Context
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import EXPORTED_KINDS, Manifest, Package
from processgrid.core.validator.world import Link, is_descriptor_name, nearest_root, root_of

DECLARATIONS = ("effects", "triggerTypes", "connectionTypes", "adapters")
"""The members of a descriptor whose names are in the namespace of the package."""


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _spec(manifest: Manifest) -> JsonObject:
    return _object(manifest.value["spec"])


def described(context: Context) -> Iterator[tuple[Package, Manifest]]:
    """Yield every package whose descriptor its schema accepts, with that descriptor."""
    for root in sorted(context.resolver.packages):
        package = context.resolver.packages[root]
        if package.descriptor is not None:
            yield package, package.descriptor


def _misplaced(manifest: Manifest) -> Finding:
    return Finding(
        source=manifest.source,
        pointer="",
        message="A Package manifest is only the file processgrid.yaml at the root of the package.",
        fix="Move the descriptor to processgrid.yaml at the root.",
    )


@rule("PGV065", needs=["files"])
def descriptor_misplaced(context: Context) -> Iterator[Finding]:
    """Report a ``Package`` manifest that is not the file ``processgrid.yaml`` at a root."""
    for manifest in context.manifests:
        # A descriptor inside another package describes none.
        described = is_descriptor_name(manifest.source) and manifest.root == root_of(
            manifest.source
        )
        loose = manifest.source in context.world.outside
        if manifest.kind == "Package" and not described and not loose:
            yield _misplaced(manifest)


@rule("PGV065")
def package_outside(context: Context) -> Iterator[Finding]:
    """Report a ``Package`` manifest given outside every package, which needs no files to tell."""
    for manifest in context.manifests:
        if manifest.kind == "Package" and manifest.source in context.world.outside:
            yield _misplaced(manifest)


@rule("PGV066", needs=["files"])
def manifests_path_missing(context: Context) -> Iterator[Finding]:
    """Report a path in ``manifests`` that does not exist in the package."""
    names = set(context.files or {}) | context.world.names | context.world.directories
    for package, descriptor in described(context):
        listed = _spec(descriptor).get("manifests")
        for index, path in enumerate(listed if isinstance(listed, list) else []):
            full = f"{package.root}/{path}" if package.root else str(path)
            if full in names or any(name.startswith(full + "/") for name in names):
                continue
            yield Finding(
                source=descriptor.source,
                pointer=f"/spec/manifests/{index}",
                message=f"The path '{path}' does not exist in the package.",
                fix="Correct the path, or remove it.",
            )


def _graph(context: Context) -> dict[str, set[str]]:
    """Return the names each package of the world depends on, by the package's name."""
    graph: dict[str, set[str]] = {}
    for package, descriptor in described(context):
        graph.setdefault(descriptor.name, set()).update(name for name, _ in package.dependencies)
    return graph


def _reaches(graph: dict[str, set[str]], start: str, goal: str) -> bool:
    seen = [start]
    # The list grows while it is walked: each name is visited once.
    for name in seen:
        if name == goal:
            return True
        seen += [other for other in sorted(graph.get(name, ())) if other not in seen]
    return False


@rule("PGV067")
def depends_on_itself(context: Context) -> Iterator[Finding]:
    """Report every entry of ``dependencies`` that closes a cycle back to its own package."""
    graph = _graph(context)
    for package, descriptor in described(context):
        for name, _ in package.dependencies:
            if _reaches(graph, name, descriptor.name):
                cycle = descriptor.name if name == descriptor.name else f"'{name}'"
                yield Finding(
                    source=descriptor.source,
                    pointer=child("/spec/dependencies", name),
                    message=f"The package depends on itself through {cycle}.",
                    fix="Remove the dependency that closes the cycle.",
                )


@rule("PGV068", needs=["files"])
def dependency_unresolved(context: Context) -> Iterator[Finding]:
    """Report a dependency of a graph for which no version satisfies every range on it."""
    reported: set[tuple[str, str]] = set()
    for top in sorted(context.resolver.tops):
        graph = context.resolver.graphs[top]
        holders = sorted(graph.selected.values(), key=lambda package: package.root)
        for name, ranges in graph.unresolved.items():
            for package in holders:
                descriptor = package.descriptor
                at = (package.root, name)
                if descriptor is None or at in reported or name not in dict(package.dependencies):
                    continue
                reported.add(at)
                yield Finding(
                    source=descriptor.source,
                    pointer=child("/spec/dependencies", name),
                    message=f"No version of '{name}' satisfies {' and '.join(ranges)}.",
                    fix="Widen one of the ranges, or publish a version that satisfies them.",
                )


def _rejected(context: Context, root: str, kind: str, name: str) -> bool:
    """Whether a manifest of the package at ``root`` that may be ``kind`` ``name`` was rejected."""
    return any(
        other.root == root and other.kind in (None, kind) and other.name in (None, name)
        for other in context.resolver.rejected
    )


@rule("PGV069")
def export_missing(context: Context) -> Iterator[Finding]:
    """Report a name in ``exports`` that names no manifest of that kind in the package."""
    for package, descriptor in described(context):
        for member, names in _object(_spec(descriptor).get("exports")).items():
            kind = EXPORTED_KINDS[member]
            held = sorted(
                {m.name for m in context.manifests if m.root == package.root and m.kind == kind}
            )
            for index, name in enumerate(names if isinstance(names, list) else []):
                if name in held or _rejected(context, package.root, kind, str(name)):
                    continue
                yield Finding(
                    source=descriptor.source,
                    pointer=f"/spec/exports/{member}/{index}",
                    message=f"The package holds no {kind} named '{name}'.",
                    fix=f"Export a manifest of the package: {', '.join(held) or 'none is held'}.",
                )


@rule("PGV070")
def exported_twice(context: Context) -> Iterator[Finding]:
    """Report two dependencies of a package that export a manifest of one kind and name."""
    for package, descriptor in described(context):
        selected = [
            (name, dependency)
            for name, _ in package.dependencies
            if (dependency := context.resolver.dependency(package, name)) is not None
            and dependency is not package
        ]
        for name, dependency in selected:
            for other, other_dependency in selected:
                shared = sorted(dependency.exports & other_dependency.exports)
                if other == name or not shared:
                    continue
                kind, exported = shared[0]
                yield Finding(
                    source=descriptor.source,
                    pointer=child("/spec/dependencies", name),
                    message=f"'{name}' and '{other}' both export the {kind} '{exported}'.",
                    fix="Depend on only one of them.",
                )


@rule("PGV071")
def outside_namespace(context: Context) -> Iterator[Finding]:
    """Report a name a package declares that is not in the namespace of the package."""
    for _, descriptor in described(context):
        package = descriptor.name
        for member in DECLARATIONS:
            at = child("/spec", member)
            declared = _object(_spec(descriptor).get(member))
            for name in declared:
                if name.startswith(package + "/"):
                    continue
                proposed = f"{package}/{name.split('/', 1)[-1]}"
                # A replacement puts a value at a pointer: the declarations, with the one renamed.
                renamed = {
                    proposed if key == name else key: value for key, value in declared.items()
                }
                yield Finding(
                    source=descriptor.source,
                    pointer=child(at, name),
                    message=f"'{name}' is not in the namespace of the package '{package}'.",
                    fix=Fix(f"Name it '{proposed}'.", Replacement(at, renamed)),
                )


@rule("PGV072", needs=["files"])
def symbolic_link(context: Context) -> Iterator[Finding]:
    """Report a symbolic link among the files of a package."""
    files = context.files or {}
    roots = context.resolver.roots
    for package, descriptor in described(context):
        prefix = package.root + "/" if package.root else ""
        for name in sorted(files):
            if isinstance(files[name], Link) and nearest_root(name, roots) == package.root:
                path = name.removeprefix(prefix)
                yield Finding(
                    source=descriptor.source,
                    pointer="",
                    message=f"The package contains the symbolic link '{path}'.",
                    fix="Replace the link with the file it points to.",
                )


def closed_record(schema: JsonValue) -> bool:
    """Whether ``schema`` is a closed record: an object with ``additionalProperties: false``."""
    return (
        isinstance(schema, dict)
        and schema.get("type") == "object"
        and schema.get("additionalProperties") is False
    )


@rule("PGV121")
def adapter_configuration_open(context: Context) -> Iterator[Finding]:
    """Report an adapter whose configuration schema is not a closed record at its root.

    A configuration that refers to a schema file is not checked here: its root is in the file.
    """
    for _, descriptor in described(context):
        for adapter in _object(_spec(descriptor).get("adapters")):
            pointer = child(child("/spec/adapters", adapter), "configuration")
            if not context.type_accepted(descriptor, pointer):
                continue
            try:
                # A type is a root schema: its references are resolved within it.
                schema = Type(Type(descriptor.value, pointer).schema).follow().schema
            except NoSchemaError:
                continue
            if closed_record(schema):
                continue
            yield Finding(
                source=descriptor.source,
                pointer=pointer,
                message=f"The configuration of the adapter '{adapter}' is not a closed record.",
                fix="Write the configuration as an object with 'additionalProperties: false'.",
            )
