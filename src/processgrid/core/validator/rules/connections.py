"""The rules of "Connections and secrets": ``PGV037`` to ``PGV049``.

A connection type is the built-in ``model-provider`` or one that a package available to the
manifest declares (``processgrid.core.validator.extensions``). The configuration and the secrets of
a connection are checked only against a type that resolves. The bindings and the secrets of an
environment need the context **E** and are checked for the environment it names
(``processgrid.core.validator.deployment``), against what runs there and the connections it binds.

``PGV042`` needs the context **N**: the providers of models that the engine recognises are those of
``Engine.providers`` (``processgrid.core.validator.world``). The core recognises none of its own: an
engine reaches a provider through an adapter that the runtime embedding the core is given, so that
runtime says which providers it reaches, and without **N** the rule is not checked.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, child
from processgrid.core.validator.calls import Need, needs_of, own_needs
from processgrid.core.validator.context import Context
from processgrid.core.validator.deployment import (
    checked,
    condition_sources,
    of_package,
    pointers,
    suites,
)
from processgrid.core.validator.extensions import (
    MODEL_PROVIDER,
    MODEL_PROVIDER_CONFIGURATION,
    MODEL_PROVIDER_SECRETS,
    Declaration,
    available,
    is_closed_record,
    type_root,
    validate,
)
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.values import items, member, spec_of, text


@dataclass(frozen=True, slots=True)
class ConnectionType:
    """A connection type that resolves: its name, its secrets and, unless built in, its declaration.

    ``secrets`` maps the name of each secret to whether it is required.
    """

    name: str
    secrets: dict[str, bool]
    declaration: Declaration | None


def _declared_secrets(declaration: Declaration) -> dict[str, bool]:
    secrets = member(declaration.value, "secrets")
    return {name: member(secrets, name).get("required") is True for name in secrets}


def _resolve_type(context: Context, manifest: Manifest, name: str) -> ConnectionType | None:
    """Return the connection type ``name`` as ``manifest`` sees it; ``None`` when it does not."""
    if name == MODEL_PROVIDER:
        return ConnectionType(name, dict(MODEL_PROVIDER_SECRETS), None)
    declared = available(context, manifest, "connectionTypes") or {}
    declaration = declared.get(name)
    if declaration is None:
        return None
    return ConnectionType(name, _declared_secrets(declaration), declaration)


def _type_positions(manifest: Manifest) -> Iterator[tuple[str, str]]:
    spec = spec_of(manifest)
    if manifest.kind == "Connection":
        yield "/spec/type", str(spec.get("type"))
    elif manifest.kind == "Skill":
        for local, kind in member(spec, "connections").items():
            yield child("/spec/connections", local), str(kind)


@rule("PGV037")
def type_undeclared(context: Context) -> Iterator[Finding]:
    """Report a connection type that is neither built in nor declared by an available package."""
    for manifest in context.manifests:
        declared = available(context, manifest, "connectionTypes")
        if declared is None:
            continue
        candidates = ", ".join([MODEL_PROVIDER, *sorted(declared)])
        for pointer, name in _type_positions(manifest):
            if name != MODEL_PROVIDER and name not in declared:
                yield Finding(
                    source=manifest.source,
                    pointer=pointer,
                    message=f"The connection type '{name}' is not declared by an available"
                    " package.",
                    fix=f"Depend on the package that declares '{name}', or use a declared type:"
                    f" {candidates}.",
                )


def _connections(context: Context) -> Iterator[tuple[Manifest, JsonObject, ConnectionType]]:
    """Yield every connection whose type resolves, with its ``spec`` and its type."""
    for manifest in context.manifests:
        if manifest.kind == "Connection":
            spec = spec_of(manifest)
            kind = _resolve_type(context, manifest, str(spec.get("type")))
            if kind is not None:
                yield manifest, spec, kind


def _configuration_problems(
    context: Context, kind: ConnectionType, value: JsonValue
) -> tuple[Diagnostic, ...] | None:
    declaration = kind.declaration
    if declaration is None:
        return context.schemas.validate(value, MODEL_PROVIDER_CONFIGURATION)
    pointer = child(declaration.pointer, "configuration")
    return validate(context, declaration.holder, pointer, value)


def schema_fix(problems: tuple[Diagnostic, ...], what: str) -> str:
    """Return the fix of the first of ``problems``, or one that names the schema ``what``."""
    fixes = [problem.fix.description for problem in problems if problem.fix is not None]
    return fixes[0] if fixes else f"Write the configuration as the schema of {what} requires."


def configuration_findings(
    manifest: Manifest,
    problems: tuple[Diagnostic, ...],
    *,
    at: str,
    left_out: str | None,
    what: str,
) -> Iterator[Finding]:
    """Yield the findings of the violations of a configuration at ``at``.

    A configuration that is left out is ``{}``, and its violations are reported at ``left_out``;
    otherwise each violation is reported where it is in the configuration.
    """
    for problem in problems:
        yield Finding(
            source=manifest.source,
            pointer=at + problem.pointer if left_out is None else left_out,
            message=f"The configuration is not valid for {what}: {problem.message}.",
            fix=schema_fix((problem,), what),
        )


@rule("PGV038")
def configuration_invalid(context: Context) -> Iterator[Finding]:
    """Report a configuration that is not valid against the schema of its connection type."""
    for manifest, spec, kind in _connections(context):
        left_out = "configuration" not in spec
        value = {} if left_out else spec["configuration"]
        problems = _configuration_problems(context, kind, value)
        if problems is None:
            continue
        yield from configuration_findings(
            manifest,
            problems,
            at="/spec/configuration",
            left_out="/spec" if left_out else None,
            what=f"'{kind.name}'",
        )


@rule("PGV039")
def secret_undeclared(context: Context) -> Iterator[Finding]:
    """Report a secret of a connection that its type does not declare."""
    for manifest, spec, kind in _connections(context):
        candidates = ", ".join(sorted(kind.secrets)) or "none"
        for name in member(spec, "secrets"):
            if name not in kind.secrets:
                yield Finding(
                    source=manifest.source,
                    pointer=child("/spec/secrets", name),
                    message=f"The type '{kind.name}' declares no secret '{name}'.",
                    fix=f"Use a secret the type declares: {candidates}.",
                )


@rule("PGV040")
def secret_missing(context: Context) -> Iterator[Finding]:
    """Report a secret that the type of a connection requires and that the connection lacks."""
    for manifest, spec, kind in _connections(context):
        given = member(spec, "secrets")
        pointer = "/spec/secrets" if "secrets" in spec else "/spec"
        for name, required in kind.secrets.items():
            if required and name not in given:
                yield Finding(
                    source=manifest.source,
                    pointer=pointer,
                    message=f"The secret '{name}' that '{kind.name}' requires is not given.",
                    fix=f"Add '{name}' to secrets as a secret reference.",
                )


def _bound(context: Context, environment: Manifest) -> Iterator[Manifest]:
    """Yield each connection that ``environment`` binds, once, in the order of the bindings."""
    seen: set[str] = set()
    for local in member(spec_of(environment), "connections"):
        at = child(child("/spec/connections", local), "connection")
        connection = context.target(environment, at)
        if connection is not None and connection.source not in seen:
            seen.add(connection.source)
            yield connection


def _secret_references(
    context: Context, environment: Manifest
) -> Iterator[tuple[Manifest, str, str]]:
    """Yield each secret reference used in ``environment``: its manifest, pointer and name."""
    for connection in _bound(context, environment):
        secrets = member(spec_of(connection), "secrets")
        for name in secrets:
            at = child(child("/spec/secrets", name), "secret")
            yield connection, at, str(member(secrets, name).get("secret"))
    for trigger in of_package(context, environment, "Trigger"):
        secret = member(member(spec_of(trigger), "signature"), "secret").get("secret")
        if isinstance(secret, str):
            yield trigger, "/spec/signature/secret/secret", secret


@rule("PGV041", needs=["environment"])
def secret_not_in_store(context: Context) -> Iterator[Finding]:
    """Report a secret used in the environment that its secret store does not hold."""
    given = context.environment
    if given is None:
        return
    held = given.secrets
    for environment in checked(context):
        store = member(spec_of(environment), "secretStore")
        prefix = store.get("prefix")
        name = store.get("store")
        for manifest, pointer, secret in _secret_references(context, environment):
            full = f"{prefix}/{secret}" if isinstance(prefix, str) else secret
            if isinstance(name, str) and full in held:
                continue
            within = f" under the prefix '{prefix}'" if isinstance(prefix, str) else ""
            where = f"the store '{name}'" if isinstance(name, str) else "no store"
            yield Finding(
                source=manifest.source,
                pointer=pointer,
                message=f"The secret '{secret}' does not exist in {where}{within} of the"
                f" environment '{environment.name}'.",
                fix="Create the secret in the store, or correct its name.",
            )


def _local_names(spec: JsonObject) -> Iterator[tuple[str, str]]:
    """Yield every local connection name that a skill's implementation uses, with its pointer."""
    implementation = member(spec, "implementation")
    kind = implementation.get("kind")
    if kind == "prompt":
        name = member(implementation, "model").get("connection")
        yield "/spec/implementation/model/connection", str(name)
    elif kind == "remote":
        name = member(implementation, "endpoint").get("connection")
        if isinstance(name, str):
            yield "/spec/implementation/endpoint/connection", name
    elif kind == "composite":
        for index, element in enumerate(items(implementation, "steps")):
            at = child(f"/spec/implementation/steps/{index}", "connections")
            for key, name in member(element, "connections").items():
                yield child(at, key), str(name)


@rule("PGV042", needs=["engine"])
def provider_unknown(context: Context) -> Iterator[Finding]:
    """Report the provider of a ``model-provider`` connection that the engine does not recognise.

    A provider that is not a string is not checked here: the configuration then breaks its schema,
    which ``PGV038`` reports.
    """
    engine = context.engine
    if engine is None:
        return
    known = engine.providers
    for manifest in context.manifests:
        spec = spec_of(manifest)
        if manifest.kind != "Connection" or spec.get("type") != MODEL_PROVIDER:
            continue
        provider = text(member(spec, "configuration"), "provider")
        if provider is not None and provider not in known:
            yield Finding(
                source=manifest.source,
                pointer="/spec/configuration/provider",
                message=f"The provider '{provider}' is not known to this engine.",
                fix=f"Use a provider the engine knows: {', '.join(sorted(known)) or 'none'}.",
            )


@rule("PGV043")
def local_name_unknown(context: Context) -> Iterator[Finding]:
    """Report a local connection name of an implementation that is not a connection of its skill."""
    for manifest in context.manifests:
        if manifest.kind != "Skill":
            continue
        spec = spec_of(manifest)
        own = member(spec, "connections")
        candidates = ", ".join(sorted(own)) or "none"
        for pointer, name in _local_names(spec):
            if name not in own:
                yield Finding(
                    source=manifest.source,
                    pointer=pointer,
                    message=f"'{name}' is not a connection of this skill.",
                    fix=f"Add '{name}' to connections, or use one of: {candidates}.",
                )


@rule("PGV044")
def model_through_other_type(context: Context) -> Iterator[Finding]:
    """Report a prompt whose model connection is not of the type ``model-provider``.

    The connection that an environment or a composite element binds to the model connection of an
    agent is checked where it is bound, by ``PGV047`` and ``PGV046``, which report the binding.
    """
    for manifest in context.manifests:
        spec = spec_of(manifest)
        implementation = member(spec, "implementation")
        if manifest.kind != "Skill" or implementation.get("kind") != "prompt":
            continue
        name = str(member(implementation, "model").get("connection"))
        kind = member(spec, "connections").get(name)
        if kind is not None and kind != MODEL_PROVIDER:
            yield Finding(
                source=manifest.source,
                pointer="/spec/implementation/model/connection",
                message=f"The connection '{name}' is of the type '{kind}', but a model is called"
                f" through '{MODEL_PROVIDER}'.",
                fix=f"Use a connection of the type {MODEL_PROVIDER}.",
            )


def _elements(context: Context, manifest: Manifest) -> Iterator[tuple[str, JsonObject, Manifest]]:
    """Yield each element of a composite skill whose skill resolves: pointer, element, callee."""
    # Only a composite implementation has steps.
    for index, element in enumerate(items(member(spec_of(manifest), "implementation"), "steps")):
        at = f"/spec/implementation/steps/{index}"
        callee = context.target(manifest, child(at, "uses"))
        if callee is not None and isinstance(element, dict):
            yield at, element, callee


@rule("PGV045")
def element_binds_unneeded(context: Context) -> Iterator[Finding]:
    """Report a key of the connections of an element that the called skill does not need."""
    for manifest in context.manifests:
        for at, element, callee in _elements(context, manifest):
            needs = needs_of(context, callee)
            names = needs.names()
            candidates = ", ".join(names) or "none"
            for key in member(element, "connections") if needs.complete else {}:
                if key not in names:
                    yield Finding(
                        source=manifest.source,
                        pointer=child(child(at, "connections"), key),
                        message=f"The skill '{callee.name}' needs no connection '{key}'.",
                        fix=f"Use a local name of '{callee.name}': {candidates}.",
                    )


@rule("PGV046")
def element_connection_unbound(context: Context) -> Iterator[Finding]:
    """Report a connection of an element's skill bound to no connection of its type.

    A need mapped to a local name that the composite skill does not have is reported by
    ``PGV043`` alone.
    """
    for manifest in context.manifests:
        own = member(spec_of(manifest), "connections")
        for at, element, callee in _elements(context, manifest):
            mapping = member(element, "connections")
            seen: set[str] = set()
            for need in needs_of(context, callee).needs:
                local = str(mapping.get(need.name, need.name))
                if need.name in seen or (need.name in mapping and local not in own):
                    continue
                seen.add(need.name)
                if own.get(local) != need.type:
                    yield Finding(
                        source=manifest.source,
                        pointer=at,
                        message=f"The connection '{need.name}' of '{callee.name}' is bound to"
                        f" nothing of the type '{need.type}'.",
                        fix=f"Map '{need.name}' in the element's connections to a connection of"
                        f" the type '{need.type}'.",
                    )


def _metric_needs(context: Context, suite: Manifest) -> Iterator[Need]:
    """Yield what the metrics of ``suite`` need, but the model of a model-judged metric's skill."""
    metrics = member(spec_of(suite), "metrics")
    for metric in metrics:
        skill = context.target(suite, child(child("/spec/metrics", metric), "uses"))
        if skill is None:
            continue
        judged = member(metrics, metric).get("class") == "model-judged"
        implementation = member(spec_of(skill), "implementation")
        model = member(implementation, "model").get("connection") if judged else None
        yield from (need for need in own_needs(skill) if need.name != model)


def _environment_needs(context: Context, environment: Manifest) -> Iterator[Need]:
    """Yield every connection that a manifest running in ``environment`` needs (``deployment``)."""
    for pointer in pointers(context, environment):
        if pointer.target is not None:
            yield from needs_of(context, pointer.target).needs
    for skill, _ in condition_sources(context, environment):
        yield from needs_of(context, skill).needs
    for suite in suites(context, environment):
        judge = member(spec_of(suite), "judge").get("connection")
        if isinstance(judge, str):
            yield Need(judge, MODEL_PROVIDER, suite)
        yield from _metric_needs(context, suite)


@rule("PGV047", needs=["environment"])
def binding_missing(context: Context) -> Iterator[Finding]:
    """Report a connection needed in the environment that it binds to nothing of the right type."""
    for environment in checked(context):
        bindings = member(spec_of(environment), "connections")
        reported: set[str] = set()
        for need in _environment_needs(context, environment):
            if need.name in reported:
                continue
            at = child("/spec/connections", need.name)
            if need.name not in bindings:
                pointer, reason = "/spec/connections", "not bound in the environment"
            else:
                connection = context.target(environment, child(at, "connection"))
                kind = None if connection is None else spec_of(connection).get("type")
                if connection is None or kind == need.type:
                    continue
                pointer = at
                reason = f"bound to '{connection.name}', of the type '{kind}'"
            reported.add(need.name)
            yield Finding(
                source=environment.source,
                pointer=pointer,
                message=f"The connection '{need.name}' that '{need.manifest.name}' needs is"
                f" {reason}.",
                fix=f"Bind '{need.name}' to a connection of the type '{need.type}'.",
            )


def _declarations(manifest: Manifest) -> Iterator[tuple[str, str, JsonObject]]:
    """Yield the name, pointer and value of each connection type a descriptor declares."""
    # Only a descriptor declares connection types.
    declared = member(spec_of(manifest), "connectionTypes")
    for name in declared:
        yield name, child("/spec/connectionTypes", name), member(declared, name)


@rule("PGV048")
def configuration_open(context: Context) -> Iterator[Finding]:
    """Report a declared connection type whose configuration schema is not a closed record."""
    for manifest in context.manifests:
        for name, at, _ in _declarations(manifest):
            pointer = child(at, "configuration")
            root = type_root(context, manifest, pointer)
            if root is not None and not is_closed_record(root.schema):
                yield Finding(
                    source=manifest.source,
                    pointer=pointer,
                    message=f"The configuration of '{name}' is not a closed record.",
                    fix="Write the configuration as an object with 'additionalProperties: false'.",
                )


@rule("PGV049")
def configuration_declares_secret(context: Context) -> Iterator[Finding]:
    """Report a member of a configuration schema that has the name of a secret of its type.

    A member declared in a schema file of the package is reported at the configuration.
    """
    for manifest in context.manifests:
        for _, at, value in _declarations(manifest):
            pointer = child(at, "configuration")
            root = type_root(context, manifest, pointer)
            if root is None:
                continue
            for name in member(root.schema, "properties"):
                if name not in member(value, "secrets"):
                    continue
                yield Finding(
                    source=manifest.source,
                    pointer=pointer
                    if root.pointer is None
                    else child(child(root.pointer, "properties"), name),
                    message=f"'{name}' is a secret of the type and cannot be a member of its"
                    " configuration.",
                    fix=f"Remove '{name}' from the configuration; it is given in secrets.",
                )
