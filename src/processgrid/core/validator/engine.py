"""Static validation of a world: reading and schema validity first, then every registered rule.

``validate`` applies "How the rules are applied" of the specification:

1. Every document is read (``Document.read``). A document that cannot be read takes part in no
   other rule; its diagnostics are reported by the rules of reading (``PGV001`` to ``PGV003``).
2. Every document that reads is validated against the schema of its kind, and its ``PGS``
   diagnostics are reported here. A manifest the schema rejects takes part in no other rule, and a
   reference to it is neither resolved nor reported.
3. The manifests that remain are handed to every registered rule whose contexts the world gives,
   in one ``Context``, which resolves references once for all of them. A package that several
   packages depend on is checked in the dependency graph of each of them: where those graphs
   select other versions for it, the rules run once more in another view (``Context.views``), and
   what they find in either is reported once.

The diagnostics are returned in a deterministic order: by source, pointer and code.
"""

from collections.abc import Iterable
from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import Diagnostic
from processgrid.core.documents import Parsed
from processgrid.core.schema.validation import SchemaSet, validate_manifest
from processgrid.core.validator.context import Accepted, Context
from processgrid.core.validator.positions import VERSIONED_KINDS
from processgrid.core.validator.registry import Need, Rule, discover
from processgrid.core.validator.resolve import Manifest, Rejected
from processgrid.core.validator.versions import Version
from processgrid.core.validator.world import World


@dataclass(frozen=True, slots=True)
class _Read:
    """A document that was read."""

    name: str
    value: JsonValue


def _text(value: JsonValue, *members: str) -> str | None:
    """Return the string at ``members`` of ``value``; ``None`` when there is none."""
    for member in members:
        value = value.get(member) if isinstance(value, dict) else None
    return value if isinstance(value, str) else None


def given(world: World) -> frozenset[Need]:
    """Return the contexts beyond the manifests that ``world`` gives."""
    present: dict[Need, object | None] = {
        "files": world.files,
        "environment": world.environment,
        "registry": world.registry,
        "now": world.now,
        "engine": world.engine,
    }
    return frozenset(need for need, value in present.items() if value is not None)


def accept(world: World, schemas: SchemaSet) -> tuple[Context, list[Diagnostic]]:
    """Read and validate every document of ``world`` against its schema.

    Return the context of the manifests that remain, and the ``PGS`` diagnostics of the others.
    """
    unreadable: dict[str, tuple[Diagnostic, ...]] = {}
    read: list[_Read] = []
    for document in world.documents:
        reading = document.read()
        if isinstance(reading, Parsed):
            read.append(_Read(document.name, reading.value))
        else:
            unreadable[document.name] = reading.diagnostics
    roots = world.package_roots(
        [item.name for item in read if _text(item.value, "kind") == "Package"] + list(unreadable)
    )
    found: list[Diagnostic] = []
    manifests: list[Manifest] = []
    rejected: list[Rejected] = []
    for item in read:
        root = world.package_of(item.name, roots)
        kind = _text(item.value, "kind")
        name = _text(item.value, "metadata", "name")
        problems = validate_manifest(item.value, schemas=schemas, source=item.name)
        text = _text(item.value, "metadata", "version")
        written = Version.parse(text) if text is not None else None
        # A manifest its schema accepts is an object with a kind and a name.
        if problems or not isinstance(item.value, dict):
            found += problems
            rejected.append(Rejected(item.name, kind, name, root, written))
            continue
        version = written if kind in VERSIONED_KINDS else None
        manifests.append(Manifest(item.name, item.value, str(kind), str(name), version, root))
    context = Context(world, schemas, Accepted(manifests, rejected, unreadable, roots))
    return context, found


def _order(diagnostic: Diagnostic) -> tuple[str, str, str, str, str]:
    # Two views may find the same and suggest another correction.
    fix = diagnostic.fix.description if diagnostic.fix is not None else ""
    return (
        str(diagnostic.source),
        diagnostic.pointer,
        diagnostic.code,
        diagnostic.message,
        fix,
    )


def validate(
    world: World, schemas: SchemaSet, rules: Iterable[Rule] | None = None
) -> list[Diagnostic]:
    """Return every diagnostic of ``world``, by source, pointer and code.

    ``schemas`` are the specification's schemas; ``rules`` the rules to check, by default every
    rule ``discover`` finds. A rule that needs a context the world does not give is not checked.
    """
    context, found = accept(world, schemas)
    present = given(world)
    chosen = [r for r in (discover() if rules is None else rules) if r.needs <= present]
    for view in context.views():
        # A package seen alike in two views is found wrong alike: that is reported once.
        earlier = list(found)
        for registered in chosen:
            found += [
                diagnostic
                for finding in registered.check(view)
                if view.checks(finding.source)
                and (diagnostic := registered.diagnostic(finding)) not in earlier
            ]
    # Every diagnostic of a document has the document's name as its source.
    return sorted(found, key=_order)
