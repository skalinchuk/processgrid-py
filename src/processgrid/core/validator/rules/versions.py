"""The rules of versions in "Versions, packages and the lockfile": ``PGV058`` to ``PGV064``.

``PGV058`` needs only the manifests. The others compare the manifests being applied with the
versions of a registry, **R** (``processgrid.core.validator.registered``), and the channels of the
environment checked for, **E**, with the states of the versions they point to.

The digest of a registered version is the digest of its manifest data: a registry gives no files.
A manifest being applied that refers to files is therefore not compared by digest (``PGV059``).

The conditions of the transitions to ``validated`` and ``verified``, and whether a version
satisfies the gates of a policy, rest on gate results that a registry does not give; they are not
checked. The condition of a release is compatibility (``PGV062``); the condition of a retirement
is that no channel of an environment among the manifests points to the version.
"""

from collections.abc import Iterator

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.canonical import NotCanonical, canonical
from processgrid.core.diagnostics import child
from processgrid.core.digests import manifest_digest
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.types import Type
from processgrid.core.schema.validation import check_types, validate_manifest
from processgrid.core.schema.verdict import Assignable
from processgrid.core.validator.bundling import bundled
from processgrid.core.validator.content import digest_of, referred_paths, schema_files
from processgrid.core.validator.context import Context
from processgrid.core.validator.deployment import channel_versions
from processgrid.core.validator.registered import Registered, after, before, find
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.versions import Version, parse_range

VERSION = "/metadata/version"
"""Where every rule of a version is reported."""

TRANSITIONS: dict[str, frozenset[str]] = {
    "draft": frozenset({"validated", "retired"}),
    "validated": frozenset({"verified", "retired"}),
    "verified": frozenset({"released", "retired"}),
    "released": frozenset({"deprecated"}),
    "deprecated": frozenset({"released", "retired"}),
    "retired": frozenset(),
}
"""The states each state may move to ("Lifecycle")."""

RELEASED = frozenset({"released", "deprecated", "retired"})
"""The states of a version that has been released."""

EMPTY_INPUT: JsonObject = {"type": "object", "additionalProperties": False}
"""The input type of a skill or an agent whose ``input`` is left out."""

CHANNELS = {"Process": "processes", "Agent": "agents"}
"""The member of ``channels`` that holds the pointers of each kind."""


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


@rule("PGV058")
def number_not_exact(context: Context) -> Iterator[Finding]:
    """Report a number of a manifest that does not survive the round trip of canonical JSON."""
    for manifest in context.manifests:
        form = canonical(manifest.value, source=manifest.source)
        if isinstance(form, NotCanonical):
            yield from (Finding.of(d, manifest.source) for d in form.diagnostics)


@rule("PGV059", needs=["registry"])
def other_digest(context: Context) -> Iterator[Finding]:
    """Report a manifest applied under a registered version that has another digest."""
    for entry in before(context):
        for manifest in context.manifests:
            same = (manifest.kind, manifest.name, str(manifest.version))
            if same != (entry.kind, entry.name, str(entry.version)):
                continue
            if referred_paths(context, manifest):
                continue
            applied = digest_of(context, manifest)
            registered = manifest_digest(entry.value)
            if isinstance(registered, str) and applied is not None and applied != registered:
                yield Finding(
                    source=manifest.source,
                    pointer=VERSION,
                    message=(
                        f"{manifest.kind} '{manifest.name}' {entry.version} is already applied"
                        f" with the digest {registered}; this one has {applied}."
                    ),
                    fix="Give the changed manifest a new version.",
                )


@rule("PGV060", needs=["registry"])
def build_metadata_only(context: Context) -> Iterator[Finding]:
    """Report a version that differs from a registered one only in build metadata."""
    for entry in before(context):
        for manifest in context.manifests:
            version = manifest.version
            if (
                (manifest.kind, manifest.name) == (entry.kind, entry.name)
                and version is not None
                and version.key() == entry.version.key()
                and str(version) != str(entry.version)
            ):
                yield Finding(
                    source=manifest.source,
                    pointer=VERSION,
                    message=f"{version} differs from {entry.version} only in build metadata.",
                    fix="Increase the version.",
                )


def _comparable(context: Context, data: JsonValue) -> bool:
    """Whether the manifest ``data`` is valid under its schema and its types are profile types."""
    schemas = context.schemas
    return not validate_manifest(data, schemas=schemas) and not check_types(data, schemas=schemas)


def _type(data: JsonValue, member: str) -> Type | None:
    """Return the type ``member`` of the manifest ``data``; ``None`` where it is not compared.

    A type left out is the closed empty object for an input and absent otherwise. A type that still
    refers to a schema file is not compared: a registry gives no files of an earlier version.
    """
    spec = _object(_object(data).get("spec"))
    if member not in spec:
        return Type(EMPTY_INPUT) if member == "input" else None
    return _used(data, child("/spec", member))


def _used(data: JsonValue, pointer: str) -> Type | None:
    """Return the type at ``pointer``, a document of its own; ``None`` if it refers to a file."""
    schema = Type(data, pointer).schema
    return None if any(schema_files(schema)) else Type(schema)


def _assignable(source: Type | None, target: Type | None) -> bool:
    if source is None or target is None:
        return True
    return isinstance(assignable(source, target), Assignable)


def _errors(data: JsonValue) -> JsonObject:
    return _object(_object(_object(data).get("spec")).get("errors"))


def _breaking_errors(old: JsonValue, new: JsonValue) -> str | None:
    before_errors = _errors(old)
    for name in _errors(new):
        if name not in before_errors:
            return f"it can fail with the new error type '{name}'"
        payload = child(child("/spec/errors", name), "payload")
        if not _assignable(_payload(new, payload), _payload(old, payload)):
            return f"the payload of the error type '{name}' is not assignable to the previous one"
    return None


def _payload(data: JsonValue, pointer: str) -> Type | None:
    present = "payload" in _object(Type(data, pointer.rsplit("/", 1)[0]).schema)
    return _used(data, pointer) if present else None


def breaking(old: JsonValue, new: JsonValue) -> str | None:
    """Return why the change from the manifest ``old`` to ``new`` is breaking; ``None`` if not.

    Both are manifests of one kind, valid under its schema, whose types are profile types.
    """
    if not _assignable(_type(old, "input"), _type(new, "input")):
        return "the previous input type is not assignable to the new one"
    if not _assignable(_type(new, "output"), _type(old, "output")):
        return "the new output type is not assignable to the previous one"
    if _object(new).get("kind") == "Skill":
        effects = _object(_object(new).get("spec")).get("effects")
        previous = _object(_object(old).get("spec")).get("effects")
        added = sorted(
            set(map(str, effects if isinstance(effects, list) else []))
            - set(map(str, previous if isinstance(previous, list) else []))
        )
        if added:
            return f"it has the new effects {', '.join(added)}"
    return _breaking_errors(old, new)


def previous(context: Context, kind: str, name: str, version: Version) -> Registered | None:
    """Return the previous version of ``version``: the highest released one below it, no pre."""
    found = [
        entry
        for entry in after(context)
        if (entry.kind, entry.name) == (kind, name)
        and entry.version.key() < version.key()
        and not entry.version.pre
        and entry.state in RELEASED
    ]
    return max(found, key=lambda entry: entry.version.key(), default=None)


def next_version(version: Version) -> str:
    """Return the lowest version that ``^version`` does not admit."""
    major, minor, patch = version.release
    if major:
        return f"{major + 1}.0.0"
    if minor:
        return f"0.{minor + 1}.0"
    return f"0.0.{patch + 1}"


def _incompatible(context: Context, manifest: Manifest) -> tuple[Version, str] | None:
    """Return the previous version and why a release of ``manifest`` breaks ``^previous``."""
    version = manifest.version
    if version is None or not context.type_accepted(manifest, "/spec"):
        return None
    before_version = previous(context, manifest.kind, manifest.name, version)
    if before_version is None or not _comparable(context, before_version.value):
        return None
    reason = breaking(before_version.value, bundled(context, manifest))
    released = Version(*version.release)
    caret = parse_range("^{}.{}.{}".format(*before_version.version.release))
    if reason is None or caret is None or not caret.admits(released):
        return None
    return before_version.version, reason


def requested_transition(context: Context) -> tuple[Manifest, Version, str, str] | None:
    """Return the manifest and version of the requested transition, its state and the new one."""
    registry = context.registry
    transition = registry.transition if registry is not None else None
    if transition is None:
        return None
    version = Version.parse(transition.version)
    entry = None if version is None else find(context, transition.kind, transition.name, version)
    if entry is None or entry.manifest is None:
        return None
    return entry.manifest, entry.version, entry.state, transition.to


def _pointing(context: Context, manifest: Manifest, target: Version) -> list[str]:
    """Return the names of the environments whose channels point to ``target`` of ``manifest``."""
    member = CHANNELS.get(manifest.kind)
    if member is None:
        return []
    found: list[str] = []
    for environment in context.manifests:
        if environment.kind != "Environment":
            continue
        channels = _object(_object(environment.value["spec"]).get("channels"))
        pointers = _object(_object(channels.get(member)).get(manifest.name))
        for text in pointers.values():
            version = Version.parse(str(text))
            if version is not None and version.key() == target.key():
                found.append(environment.name)
    return sorted(set(found))


@rule("PGV061", needs=["registry"])
def transition_not_allowed(context: Context) -> Iterator[Finding]:
    """Report a change of state that is not an allowed transition, or whose condition fails."""
    found = requested_transition(context)
    if found is None:
        return
    manifest, entry_version, state, to = found
    reason = ""
    condition = f"Move the version only to {', '.join(sorted(TRANSITIONS.get(state, ())))}."
    if to not in TRANSITIONS.get(state, frozenset()):
        if not TRANSITIONS.get(state):
            condition = f"A version that is {state} changes its state no more."
    elif to == "released":
        incompatible = _incompatible(context, manifest)
        if incompatible is None:
            return
        earlier, why = incompatible
        reason = f": the change from {earlier} is breaking ({why})"
        condition = f"Release the change as {next_version(earlier)}."
    elif to == "retired":
        environments = _pointing(context, manifest, entry_version)
        if not environments:
            return
        reason = f": a channel of {', '.join(environments)} points to it"
        condition = "Point the channels to another version first."
    else:
        return
    yield Finding(
        source=manifest.source,
        pointer=VERSION,
        message=f"The transition from {state} to {to} is not allowed{reason}.",
        fix=condition,
    )


@rule("PGV062", needs=["registry"])
def breaking_within_caret(context: Context) -> Iterator[Finding]:
    """Report a release whose breaking change from its previous version satisfies ``^P``."""
    found = requested_transition(context)
    if found is None or found[3] != "released":
        return
    manifest = found[0]
    incompatible = _incompatible(context, manifest)
    if incompatible is None:
        return
    earlier, why = incompatible
    yield Finding(
        source=manifest.source,
        pointer=VERSION,
        message=(
            f"The change from {earlier} is breaking ({why}), but {manifest.version} satisfies"
            f" ^{earlier}."
        ),
        fix=f"Release the change as {next_version(earlier)}.",
    )


def _allows_unreleased(context: Context, environment: Manifest) -> bool:
    """Whether a policy that applies to ``environment`` allows unreleased versions."""
    for policy in context.manifests:
        spec = _object(policy.value["spec"])
        names = spec.get("environments")
        if (
            policy.kind == "Policy"
            and policy.root == environment.root
            and isinstance(names, list)
            and environment.name in names
            and spec.get("allowUnreleased") is True
        ):
            return True
    return False


def pointers_of_environment(
    context: Context,
) -> Iterator[tuple[Manifest, str, str, str, str, str]]:
    """Yield every channel pointer of the environment checked for, **E**.

    Each is the environment manifest, the pointer, the kind and name of the target, the name of
    the channel, and the version as written. A channel with a rollout has a pointer for each of
    its versions: the version, the version of its canary and its shadow version.
    """
    given = context.environment
    if given is None:
        return
    for environment in context.manifests:
        if environment.kind != "Environment" or not given.names(environment.name, environment.root):
            continue
        channels = _object(_object(environment.value["spec"]).get("channels"))
        for kind, member in CHANNELS.items():
            for name, pointers in _object(channels.get(member)).items():
                for channel, pointed in _object(pointers).items():
                    at = child(child(child("/spec/channels", member), name), channel)
                    for pointer, text in channel_versions(at, pointed):
                        yield environment, pointer, kind, name, channel, str(text)


def state_of(context: Context, kind: str, name: str, text: str) -> str | None:
    """Return the state of the version ``text`` of ``kind`` and ``name``; ``None`` if none."""
    version = Version.parse(text)
    entry = None if version is None else find(context, kind, name, version)
    return None if entry is None else entry.state


@rule("PGV063", needs=["environment", "registry"])
def channel_not_allowed(context: Context) -> Iterator[Finding]:
    """Report a channel that points to a version it may not point to."""
    for environment, pointer, kind, name, channel, text in pointers_of_environment(context):
        state = state_of(context, kind, name, text)
        if state in ("released", "deprecated"):
            continue
        if state == "verified" and _allows_unreleased(context, environment):
            continue
        if state is None:
            reason, condition = "it does not exist", "exists"
        else:
            reason = f"it is {state}"
            condition = "is released, or verified where the policy allows unreleased versions"
        yield Finding(
            source=environment.source,
            pointer=pointer,
            message=f"The channel '{channel}' of '{name}' cannot point to {text}: {reason}.",
            fix=f"Point the channel to a version that {condition}.",
        )


@rule("PGV064", needs=["environment", "registry"], severity="warning")
def channel_deprecated(context: Context) -> Iterator[Finding]:
    """Report a channel that points to a deprecated version."""
    for environment, pointer, kind, name, channel, text in pointers_of_environment(context):
        if state_of(context, kind, name, text) == "deprecated":
            yield Finding(
                source=environment.source,
                pointer=pointer,
                message=f"The channel '{channel}' of '{name}' points to the deprecated version"
                f" {text}.",
                fix="Point the channel to a released version.",
            )
