"""The rules of the lockfile in "Versions, packages and the lockfile": ``PGV073`` to ``PGV075``.

The lockfile ``processgrid.lock`` lies at the root of a package, beside its descriptor, among the
files of the packages, **P**. It is read by the same rules as a manifest, and must be valid under
its schema: what reading finds is reported with the codes of reading (``PGV001`` to ``PGV003``), and
what the schema finds with its ``PGS`` codes, reduced as for a manifest, both at the lockfile. The
``PGS`` diagnostics are passed on by a function of ``PGV073``, the rule of a lockfile that does not
record its package, as a rule passes on a code of another area.

A lockfile that cannot be read is checked by none of the rules ``PGV073`` to ``PGV075``, and one
that its schema rejects only by ``PGV074``: an entry recorded twice is reported by that rule alone,
beside what the schema finds in the entries and never as their not being unique.

The dependency graph of a package is the package and the packages selected for its dependencies,
and theirs, as the resolver selects one version of each for the graph: the version the lockfile
records, while it is available and satisfies the ranges, so that a lockfile that records an older
version than the highest matches. When a dependency of the graph cannot be selected (``PGV068``)
the graph is not known, and what the lockfile lists is not compared with it.

Of each package of the graph the lockfile must record the selected version and, in the
``dependencies`` of its entry, the selected version of each of its direct dependencies and of no
other package; those of an entry of another version are not compared, because what that version
depends on is not known. The references the lockfile must record are the references
``name@range`` of the manifests of every package of the graph that resolve to a manifest of
another package.
"""

from collections.abc import Iterator
from dataclasses import dataclass, replace

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import child
from processgrid.core.validator.content import digest_of, package_digest_of
from processgrid.core.validator.context import Context
from processgrid.core.validator.lockfiles import ReadLockfile, lockfile_of
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest, Package, Resolved
from processgrid.core.validator.rules.packages import described
from processgrid.core.validator.versions import Version, parse_range

FIX = "Write the lockfile again."


@dataclass(frozen=True, slots=True)
class Lockfile:
    """The lockfile of a package: its name among the files, its data, and the package."""

    source: str
    data: JsonObject
    package: Package
    descriptor: Manifest


# A lockfile is checked only when its schema accepts it: every value read through these is of the
# type asked for, and the other way out is never taken.


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}  # pragma: no mutate - see above


def _list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []  # pragma: no mutate - see above


def _present(context: Context) -> Iterator[tuple[str, Package, Manifest, ReadLockfile]]:
    """Yield the lockfile of every package that has one, with what reading it found."""
    for package, descriptor in described(context):
        read = context.lockfiles.get(package.root)
        if read is not None:
            yield lockfile_of(package.root), package, descriptor, read


def lockfiles(context: Context) -> Iterator[Lockfile]:
    """Yield the lockfile of every package that has one, read and valid under its schema."""
    for source, package, descriptor, read in _present(context):
        if read.value is not None:
            yield Lockfile(source, read.value, package, descriptor)


def _reading(context: Context, code: str) -> Iterator[Finding]:
    for source, _, _, read in _present(context):
        yield from (Finding.of(d, source) for d in read.reading if d.code == code)


@rule("PGV001", needs=["files"])
def lockfile_not_one_document(context: Context) -> Iterator[Finding]:
    """Report that a lockfile is not exactly one YAML document that can be parsed."""
    return _reading(context, "PGV001")


@rule("PGV002", needs=["files"])
def lockfile_duplicate_key(context: Context) -> Iterator[Finding]:
    """Report that a mapping of a lockfile has a duplicate key."""
    return _reading(context, "PGV002")


@rule("PGV003", needs=["files"])
def lockfile_not_json_data(context: Context) -> Iterator[Finding]:
    """Report that the data of a lockfile is not JSON data."""
    return _reading(context, "PGV003")


@rule("PGV073", needs=["files"])
def lockfile_invalid(context: Context) -> Iterator[Finding]:
    """Pass on the ``PGS`` diagnostics of a lockfile that its schema rejects."""
    for source, _, _, read in _present(context):
        yield from (replace(Finding.of(d, source), code=d.code) for d in read.schema)


def graph(context: Context, package: Package) -> list[Package] | None:
    """Return the packages of the dependency graph of ``package``, itself first.

    ``None`` when a dependency of the graph cannot be selected.
    """
    found = [package]
    # The list grows while it is walked: each package is visited once, in the order found.
    for each in found:
        for name, _ in each.dependencies:
            selected = context.resolver.graphs[package.root].selected.get(name)
            if selected is None:
                return None
            if selected not in found:
                found.append(selected)
    return found


def _name(package: Package) -> str:
    # Every package of a graph has an accepted descriptor: the resolver selects only those.
    descriptor = package.descriptor
    return descriptor.name if descriptor is not None else ""  # pragma: no mutate - see above


def _version(package: Package) -> Version | None:
    descriptor = package.descriptor
    return descriptor.version if descriptor is not None else None  # pragma: no mutate - see above


@dataclass(frozen=True, slots=True)
class Expected:
    """A reference the lockfile must record: the manifest it resolves to, and its package."""

    package: str
    manifest: Manifest


def expected(context: Context, packages: list[Package]) -> dict[tuple[str, str, str], Expected]:
    """Return the references of ``packages``, a graph, that resolve into another package.

    They are resolved in the graph of the first, whose lockfile records them, also where the
    context sees one of the others in another graph.

    Each is keyed by the identity of an entry of ``references``: ``from``, ``kind`` and
    ``reference``.
    """
    found: dict[tuple[str, str, str], Expected] = {}
    resolver = context.resolver.within(context.resolver.graphs[packages[0].root])
    for package in packages:
        for manifest in context.manifests:
            if manifest.root != package.root:
                continue
            for reference in context.references(manifest):
                resolution = resolver.resolve(manifest, reference)
                if not reference.ranged or not isinstance(resolution, Resolved):
                    continue
                target = resolution.manifest
                owner = context.package_of(target)
                if owner is None or owner is package:
                    continue
                key = (_name(package), target.kind, reference.text)
                found[key] = Expected(_name(owner), target)
    return found


def _identity(entry: JsonValue) -> tuple[str, str, str] | None:
    """Return what identifies an entry of ``references``; ``None`` when it does not write it."""
    if not isinstance(entry, dict):
        return None
    package, kind, reference = entry.get("from"), entry.get("kind"), entry.get("reference")
    if isinstance(package, str) and isinstance(kind, str) and isinstance(reference, str):
        return (package, kind, reference)
    return None


def _same(text: JsonValue, version: Version | None) -> bool:
    parsed = Version.parse(str(text))
    return parsed is not None and version is not None and parsed.key() == version.key()


def _finding(lockfile: Lockfile, pointer: str, reason: str) -> Finding:
    return Finding(
        source=lockfile.source,
        pointer=pointer,
        message=f"The lockfile does not match the package: {reason}.",
        fix=FIX,
    )


def _dependencies(
    lockfile: Lockfile, entry: JsonObject, package: Package, selected: dict[str, Package]
) -> Iterator[Finding]:
    """Compare the ``dependencies`` of the entry of ``package`` with those of its descriptor."""
    name = _name(package)
    direct = {dependency for dependency, _ in package.dependencies}
    recorded = _object(entry.get("dependencies") or {})
    holder = child("/packages", name)
    at = child(holder, "dependencies")
    for dependency in sorted(direct - set(recorded)):
        yield _finding(
            lockfile,
            # The member may be left out: then the entry is what lacks the dependency.
            at if "dependencies" in entry else holder,
            f"it does not record the dependency of '{name}' on '{dependency}'",
        )
    for dependency, text in recorded.items():
        if dependency not in direct:
            reason = f"'{name}' does not depend on '{dependency}' directly"
        elif not _same(text, _version(selected[dependency])):
            reason = f"the version of '{dependency}' selected is {_version(selected[dependency])}"
        else:
            continue
        yield _finding(lockfile, child(at, dependency), reason)


def _packages(lockfile: Lockfile, packages: list[Package]) -> Iterator[Finding]:
    listed = _object(lockfile.data["packages"])
    selected = {_name(package): package for package in packages}
    names = {_name(package) for package in packages[1:]}
    ranges = [(name, text) for package in packages for name, text in package.dependencies]
    for name in sorted(names - set(listed)):
        yield _finding(lockfile, "/packages", f"it does not list the package '{name}'")
    for name, data in listed.items():
        at = child("/packages", name)
        if name not in names:
            yield _finding(lockfile, at, f"'{name}' is not in the dependency graph")
            continue
        entry = _object(data)
        # A recorded version that is available and satisfies the ranges is the one selected.
        if _same(entry.get("version"), _version(selected[name])):
            yield from _dependencies(lockfile, entry, selected[name], selected)
            continue
        version = Version.parse(str(entry.get("version")))
        admitted = all(
            version is not None
            and (interval := parse_range(text)) is not None
            and interval.admits(version)
            for other, text in ranges
            if other == name
        )
        reason = (
            f"no version {version} of '{name}' is available"
            if admitted
            else f"the version of '{name}' does not satisfy every range on it"
        )
        yield _finding(lockfile, child(at, "version"), reason)


def _references(context: Context, lockfile: Lockfile, packages: list[Package]) -> Iterator[Finding]:
    wanted = expected(context, packages)
    entries = _list(lockfile.data["references"])
    recorded = {_identity(entry) for entry in entries}
    for key in sorted(set(wanted) - recorded):
        yield _finding(
            lockfile, "/references", f"it does not record the reference '{key[2]}' of '{key[0]}'"
        )
    for index, entry in enumerate(entries):
        at = child("/references", index)
        identity = _identity(entry)
        data = _object(entry)
        if identity is None or (found := wanted.get(identity)) is None:
            yield _finding(lockfile, at, "no manifest of the graph makes this reference")
        elif data.get("package") != found.package:
            yield _finding(
                lockfile, child(at, "package"), f"the reference resolves into '{found.package}'"
            )
        elif not _same(data.get("version"), found.manifest.version):
            yield _finding(
                lockfile,
                child(at, "version"),
                f"the reference resolves to the version {found.manifest.version}",
            )


@rule("PGV073", needs=["files"])
def lockfile_mismatch(context: Context) -> Iterator[Finding]:
    """Report a lockfile that does not record the package and its graph as they resolve."""
    for lockfile in lockfiles(context):
        name = lockfile.descriptor.name
        if lockfile.data["package"] != name:
            yield _finding(lockfile, "/package", f"it names another package than '{name}'")
        packages = graph(context, lockfile.package)
        if packages is not None:
            yield from _packages(lockfile, packages)
            yield from _references(context, lockfile, packages)


@rule("PGV074", needs=["files"])
def reference_recorded_twice(context: Context) -> Iterator[Finding]:
    """Report an entry of ``references`` whose ``from``, ``kind`` and ``reference`` came before.

    An entry is compared by these three alone, so also in a lockfile that its schema rejects; one
    that does not write them has nothing to repeat.
    """
    for source, _, _, read in _present(context):
        seen: set[tuple[str, str, str]] = set()
        for index, entry in enumerate(read.references):
            identity = _identity(entry)
            if identity is None:
                continue
            if identity in seen:
                yield Finding(
                    source=source,
                    pointer=child("/references", index),
                    message=f"The reference '{identity[2]}' of '{identity[0]}' is recorded twice.",
                    fix="Remove one of the entries.",
                )
            seen.add(identity)


def _wrong(
    pointer: str, lockfile: Lockfile, name: str, actual: str | None, digest: JsonValue
) -> Iterator[Finding]:
    if actual is None or actual == digest:
        return
    yield Finding(
        source=lockfile.source,
        pointer=pointer,
        message=f"The content of '{name}' has the digest {actual}, not {digest}.",
        fix="Restore the content, or write the lockfile again.",
    )


@rule("PGV075", needs=["files"])
def digest_mismatch(context: Context) -> Iterator[Finding]:
    """Report a digest of the lockfile that is not the digest of the content it names."""
    for lockfile in lockfiles(context):
        for name, entry in _object(lockfile.data["packages"]).items():
            data = _object(entry)
            for package, descriptor in described(context):
                if descriptor.name == name and _same(data.get("version"), descriptor.version):
                    actual = package_digest_of(context, package)
                    at = child(child("/packages", name), "digest")
                    yield from _wrong(at, lockfile, name, actual, data.get("digest"))
        for index, entry in enumerate(_list(lockfile.data["references"])):
            data = _object(entry)
            owner = context.resolver.graphs[lockfile.package.root].selected.get(
                str(data.get("package"))
            )
            reference = str(data.get("reference")).split("@", 1)[0]
            for manifest in context.manifests:
                if (
                    owner is not None
                    and manifest.root == owner.root
                    and (manifest.kind, manifest.name) == (data.get("kind"), reference)
                    and _same(data.get("version"), manifest.version)
                ):
                    at = child(child("/references", index), "digest")
                    actual = digest_of(context, manifest)
                    yield from _wrong(at, lockfile, reference, actual, data.get("digest"))
