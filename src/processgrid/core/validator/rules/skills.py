"""The rules of skills of "Further rules of skills and agents": ``PGV087`` to ``PGV120``.

They are ``PGV087`` to ``PGV093``, ``PGV119`` and ``PGV120``.

The placeholders of a prompt template are checked with the files of the packages, where a template
kept in a file is; a template file that does not exist or is not text is reported by ``PGV019`` and
``PGV020`` alone. An adapter is declared by a package available to the skill
(``processgrid.core.validator.extensions``), and a configuration is checked only against an adapter
that resolves, whose configuration schema is a profile schema.

``PGV091`` needs the context **N**: the runtimes of code that the engine supports are those of
``Engine.runtimes`` (``processgrid.core.validator.world``). The core supports none of its own: which
runtimes run is decided by the executors that the runtime embedding the core is given, so that
runtime says which it supports, and without **N** the rule is not checked.
"""

import re
from collections.abc import Iterator

from processgrid.core._json import JsonObject
from processgrid.core.diagnostics import Span, child
from processgrid.core.validator.context import Context
from processgrid.core.validator.extensions import available, validate
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Found, Manifest
from processgrid.core.validator.rules.connections import configuration_findings
from processgrid.core.validator.values import member, spec_of, text

PLACEHOLDER = re.compile(r"\{\{ *([a-z][a-zA-Z0-9]*) *\}\}")
"""A placeholder of a prompt template: ``{{``, optional spaces, a variable, spaces and ``}}``."""

MODULE_RUNTIMES = frozenset({"python", "typescript"})
"""The runtimes whose artifacts have modules; ``dotnet`` and ``java`` have none."""


def _implementation(manifest: Manifest, kind: str) -> JsonObject | None:
    """Return the implementation of the skill ``manifest`` when it is of ``kind``."""
    implementation = member(spec_of(manifest), "implementation")
    if manifest.kind != "Skill" or implementation.get("kind") != kind:
        return None
    return implementation


def _implementations(context: Context, kind: str) -> Iterator[tuple[Manifest, JsonObject]]:
    for manifest in context.manifests:
        implementation = _implementation(manifest, kind)
        if implementation is not None:
            yield manifest, implementation


@rule("PGV087")
def element_identifier_repeated(context: Context) -> Iterator[Finding]:
    """Report the identifier of an element of a composite skill used by an element before it."""
    for manifest, implementation in _implementations(context, "composite"):
        first: dict[str, str] = {}
        steps = implementation.get("steps")
        for index, element in enumerate(steps if isinstance(steps, list) else []):
            identifier = str(text(element, "id"))
            at = f"/spec/implementation/steps/{index}/id"
            if identifier in first:
                yield Finding(
                    source=manifest.source,
                    pointer=at,
                    message=f"The element identifier '{identifier}' is used again at"
                    f" {first[identifier]}.",
                    fix="Rename one of the elements.",
                )
            first.setdefault(identifier, at)


def _template(context: Context, manifest: Manifest, implementation: JsonObject) -> str | None:
    """Return the text of the template of a prompt; ``None`` when its file cannot be read.

    A prompt outside every package has none to check: the rules of templates need its files.
    """
    if context.world.files_for(manifest.source) is None:
        return None
    template = implementation.get("template")
    if isinstance(template, str):
        return template
    found = context.resolve_file(manifest, str(text(template, "file")))
    if not isinstance(found, Found) or found.content is None:
        return None
    try:
        return found.content.decode()
    except UnicodeDecodeError:
        return None


@rule("PGV088", needs=["files"])
def placeholder_unbound(context: Context) -> Iterator[Finding]:
    """Report a placeholder of a prompt template that names no variable."""
    for manifest, implementation in _implementations(context, "prompt"):
        template = _template(context, manifest, implementation)
        variables = member(implementation, "variables")
        candidates = ", ".join(sorted(variables)) or "none"
        inline = isinstance(implementation.get("template"), str)
        for match in PLACEHOLDER.finditer(template or ""):
            name = match.group(1)
            if name not in variables:
                yield Finding(
                    source=manifest.source,
                    pointer="/spec/implementation/template",
                    message=f"The placeholder '{name}' names no variable.",
                    fix=f"Add '{name}' to variables, or correct the placeholder: {candidates}.",
                    span=Span(match.start(), match.end()) if inline else None,
                )


@rule("PGV089", needs=["files"], severity="warning")
def variable_unused(context: Context) -> Iterator[Finding]:
    """Report a variable of a prompt implementation that no placeholder names."""
    for manifest, implementation in _implementations(context, "prompt"):
        template = _template(context, manifest, implementation)
        if template is None:
            continue
        named = {match.group(1) for match in PLACEHOLDER.finditer(template)}
        for name in member(implementation, "variables"):
            if name not in named:
                yield Finding(
                    source=manifest.source,
                    pointer=child("/spec/implementation/variables", name),
                    message=f"No placeholder names the variable '{name}'.",
                    fix=f"Use '{{{{ {name} }}}}' in the template, or remove the variable.",
                )


FORMS = {
    "python": "of names separated by '.'",
    "typescript": "of one name",
    "dotnet": "of the full name of a type, '.' and the name of a method, with '+' only between"
    " types",
    "java": "of the binary name of a class, '.' and the name of a method",
}
"""The form of ``function`` for each runtime, as a fix names it."""


def function_problem(runtime: str, function: str) -> str | None:
    """Return why ``function`` is not a function of ``runtime``; ``None`` when it has its form.

    The schema has checked that it is names separated by ``.`` or ``+``.
    """
    separators = re.findall(r"[.+]", function)
    if runtime == "typescript" and separators:
        return "a function of typescript is one name, the name of an export"
    if runtime in ("python", "java") and "+" in separators:
        return f"'+' does not separate the names of a {runtime} function"
    if runtime in ("dotnet", "java") and not separators:
        what = "type" if runtime == "dotnet" else "class"
        return f"it names a method but no {what}"
    if runtime == "dotnet" and separators[-1] != ".":
        return "the name of the method follows the name of its type after '.'"
    return None


@rule("PGV090")
def function_form(context: Context) -> Iterator[Finding]:
    """Report the ``function`` of a code implementation that does not have its runtime's form."""
    for manifest, implementation in _implementations(context, "code"):
        runtime = str(implementation.get("runtime"))
        function = str(implementation.get("function"))
        problem = function_problem(runtime, function)
        if problem is not None:
            yield Finding(
                source=manifest.source,
                pointer="/spec/implementation/function",
                message=f"'{function}' is not a function of the runtime '{runtime}': {problem}.",
                fix=f"Name a function in the form {FORMS[runtime]}.",
            )


@rule("PGV091", needs=["engine"])
def runtime_unsupported(context: Context) -> Iterator[Finding]:
    """Report a code implementation whose runtime the engine does not support."""
    engine = context.engine
    if engine is None:
        return
    supported = engine.runtimes
    for manifest, implementation in _implementations(context, "code"):
        runtime = str(implementation.get("runtime"))
        if runtime not in supported:
            yield Finding(
                source=manifest.source,
                pointer="/spec/implementation/runtime",
                message=f"This engine cannot run skills of the runtime '{runtime}'.",
                fix=f"Run the skill on an engine that supports '{runtime}', or call it remotely.",
            )


@rule("PGV119")
def code_not_one_source(context: Context) -> Iterator[Finding]:
    """Report a code implementation without exactly one of ``source`` and ``artifact``."""
    for manifest, implementation in _implementations(context, "code"):
        given = [name for name in ("source", "artifact") if name in implementation]
        if len(given) != 1:
            reason = "both source and artifact" if given else "neither source nor artifact"
            yield Finding(
                source=manifest.source,
                pointer="/spec/implementation",
                message=f"The code implementation has {reason}.",
                fix="Name the code either as files of the package in source or as an artifact"
                " with its digest.",
            )


@rule("PGV120")
def artifact_module(context: Context) -> Iterator[Finding]:
    """Report an artifact whose ``module`` does not suit its runtime."""
    for manifest, implementation in _implementations(context, "code"):
        runtime = str(implementation.get("runtime"))
        artifact = implementation.get("artifact")
        if not isinstance(artifact, dict):
            continue
        if runtime in MODULE_RUNTIMES and "module" not in artifact:
            yield Finding(
                source=manifest.source,
                pointer="/spec/implementation/artifact",
                message=f"An artifact of the runtime '{runtime}' names the module that holds the"
                " function, and this one names none.",
                fix="Add the entry module of the artifact as module.",
            )
        elif runtime not in MODULE_RUNTIMES and "module" in artifact:
            yield Finding(
                source=manifest.source,
                pointer="/spec/implementation/artifact/module",
                message=f"An artifact of the runtime '{runtime}' has no module: the function names"
                " its type.",
                fix="Remove module from the artifact.",
            )


@rule("PGV092")
def adapter_undeclared(context: Context) -> Iterator[Finding]:
    """Report the adapter of a remote implementation that no available package declares."""
    for manifest, implementation in _implementations(context, "remote"):
        declared = available(context, manifest, "adapters")
        adapter = str(implementation.get("adapter"))
        if declared is not None and adapter not in declared:
            candidates = ", ".join(sorted(declared)) or "none"
            yield Finding(
                source=manifest.source,
                pointer="/spec/implementation/adapter",
                message=f"No available package declares the adapter '{adapter}'.",
                fix=f"Depend on the package that declares '{adapter}', or use a declared adapter:"
                f" {candidates}.",
            )


@rule("PGV093")
def adapter_configuration_invalid(context: Context) -> Iterator[Finding]:
    """Report a configuration of a remote implementation that is not valid for its adapter."""
    for manifest, implementation in _implementations(context, "remote"):
        adapter = str(implementation.get("adapter"))
        declaration = (available(context, manifest, "adapters") or {}).get(adapter)
        if declaration is None:
            continue
        left_out = "configuration" not in implementation
        value = {} if left_out else implementation["configuration"]
        pointer = child(declaration.pointer, "configuration")
        problems = validate(context, declaration.holder, pointer, value)
        yield from configuration_findings(
            manifest,
            problems or (),
            at="/spec/implementation/configuration",
            left_out="/spec/implementation" if left_out else None,
            what=f"the adapter '{adapter}'",
        )
