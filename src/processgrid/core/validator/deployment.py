"""The environment the manifests are checked for, and what runs there.

The context **E** names an ``Environment`` manifest of the world (``checked``); the rules that need
it are checked against every accepted environment of that name. A trigger, an environment and a
policy apply to the deployment of their own package ("Exports and resolution of references"), so
the triggers, processes, suites and policies that an environment concerns are those of its own
package (``of_package``).

**What runs in an environment** (``running``):

- the version of each process and agent that a channel of the environment points to
  (``pointed``), with what it calls;
- the source skill of each ``condition`` trigger of its package;
- each suite that a gate of a policy of its package that applies to the environment lists, when a
  channel of the environment points to its target, so that a candidate can be promoted there.

**Principals** (``principals``): those the environment lists in ``principals``; without that list,
those that its host provides, which the context **E** gives.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import child
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Manifest, Resolved
from processgrid.core.validator.values import member, spec_of
from processgrid.core.validator.versions import Version

CHANNEL_KINDS = (("processes", "Process"), ("agents", "Agent"))
"""The members of ``channels`` and the kind each points to."""


def checked(context: Context) -> tuple[Manifest, ...]:
    """Return the environments the manifests are checked for: those named by the context **E**."""
    environment = context.environment
    if environment is None:
        return ()
    return tuple(
        m
        for m in context.manifests
        if m.kind == "Environment" and environment.names(m.name, m.root)
    )


def of_package(context: Context, environment: Manifest, kind: str) -> Iterator[Manifest]:
    """Yield the manifests of ``kind`` of the package of ``environment``, by source."""
    for manifest in context.manifests:
        if manifest.kind == kind and manifest.root == environment.root:
            yield manifest


@dataclass(frozen=True, slots=True)
class Pointer:
    """A channel pointer: where it is, the name and kind it points to, and the version there.

    ``target`` is ``None`` when the name does not resolve or has no such version.
    """

    pointer: str
    kind: str
    name: str
    channel: str
    target: Manifest | None


def channel_versions(at: str, pointed: JsonValue) -> list[tuple[str, JsonValue]]:
    """Return each version a channel at ``at`` points to, with the pointer to where it is written.

    A channel points to one version, written alone, or to a rollout: the version (``version``),
    the version of its canary (``canary/version``) and its shadow version (``shadow``), each a
    pointer of its own, in that order; a member the rollout leaves out gives none.
    """
    if not isinstance(pointed, dict):
        return [(at, pointed)]
    found: list[tuple[str, JsonValue]] = []
    if "version" in pointed:
        found.append((child(at, "version"), pointed["version"]))
    canary = pointed.get("canary")
    if isinstance(canary, dict) and "version" in canary:
        found.append((child(child(at, "canary"), "version"), canary["version"]))
    if "shadow" in pointed:
        found.append((child(at, "shadow"), pointed["shadow"]))
    return found


def pointers(context: Context, environment: Manifest) -> tuple[Pointer, ...]:
    """Return every channel pointer of ``environment``, in document order."""
    channels = member(spec_of(environment), "channels")
    found: list[Pointer] = []
    for kind_member, kind in CHANNEL_KINDS:
        named = member(channels, kind_member)
        for name in named:
            at = child(child("/spec/channels", kind_member), name)
            # Each name under channels is a reference.
            resolution = next(
                context.resolve(environment, reference)
                for reference in context.references(environment)
                if reference.pointer == at
            )
            versions = resolution.manifests if isinstance(resolution, Resolved) else ()
            for channel, pointed in member(named, name).items():
                for where, text in channel_versions(child(at, channel), pointed):
                    version = Version.parse(str(text))
                    target = next(
                        (
                            m
                            for m in versions
                            if version is not None
                            and m.version is not None
                            and m.version.key() == version.key()
                        ),
                        None,
                    )
                    found.append(Pointer(where, kind, name, channel, target))
    return tuple(found)


def channels_of(context: Context, environment: Manifest, kind: str, name: str) -> list[str]:
    """Return the channels ``environment`` has for the process or agent ``name``, in order."""
    found = [p.channel for p in pointers(context, environment) if p.kind == kind and p.name == name]
    # A channel with a rollout has a pointer for each of its versions, and is one channel.
    return list(dict.fromkeys(found))


def _applies(policy: Manifest, environment: Manifest) -> bool:
    listed = spec_of(policy).get("environments")
    return isinstance(listed, list) and environment.name in listed


def policies(context: Context, environment: Manifest) -> Iterator[Manifest]:
    """Yield the policies of the package of ``environment`` that apply to it."""
    for policy in of_package(context, environment, "Policy"):
        if _applies(policy, environment):
            yield policy


def _gate_suites(context: Context, policy: Manifest) -> Iterator[Manifest]:
    for reference in context.references(policy):
        if reference.pointer.startswith("/spec/gates/"):
            suite = context.target(policy, reference.pointer)
            if suite is not None:
                yield suite


def suites(context: Context, environment: Manifest) -> list[Manifest]:
    """Return the suites that run in ``environment`` (see the module), each once, in order."""
    pointed = {(p.kind, p.name) for p in pointers(context, environment)}
    found: dict[str, Manifest] = {}
    for policy in policies(context, environment):
        for suite in _gate_suites(context, policy):
            target = context.target(suite, "/spec/target/uses")
            if target is not None and (target.kind, target.name) in pointed:
                found.setdefault(suite.source, suite)
    return list(found.values())


def condition_sources(context: Context, environment: Manifest) -> Iterator[tuple[Manifest, str]]:
    """Yield the source skill of each ``condition`` trigger of the package, with its trigger."""
    for trigger in of_package(context, environment, "Trigger"):
        skill = context.target(trigger, "/spec/source/uses")
        if skill is not None:
            yield skill, trigger.name


def principals(context: Context, environment: Manifest) -> frozenset[str]:
    """Return the principals that exist in ``environment`` (see the module)."""
    listed = spec_of(environment).get("principals")
    if isinstance(listed, list):
        return frozenset(str(principal) for principal in listed)
    given = context.environment
    return frozenset() if given is None else given.principals
