"""The rules of "Expressions and scope": ``PGV025`` to ``PGV028``, and the codes of the profile.

Every expression of a manifest is checked by the expression profile in the variables that
``scope`` gives at its place (``processgrid.core.validator.scope``), and a mistake is reported
with the code of the profile (``PGX``). An expression at a place without a scope, an unreachable
step, is not checked; nor is one that reads a variable whose type may not be used.

Where reading ``steps.<id>`` fails because the step is not certain to have ended as the
expression reads it, the rules of this section name the cause instead of ``PGX202``: ``PGV025``
for a step not certain to have completed, ``PGV026`` for a failure not known at the place.
"""

import re
from collections.abc import Iterator

from processgrid.core.cel import Checked, Rejected
from processgrid.core.cel.ast import Expr, Ident, Index, Select, parts
from processgrid.core.cel.lexer import KEYWORDS, RESERVED
from processgrid.core.diagnostics import Diagnostic, Fix, Replacement, Span, child
from processgrid.core.validator.checked import (
    STEPS,
    Variables,
    check_string,
    expressions,
    literal,
    strings,
)
from processgrid.core.validator.context import Context
from processgrid.core.validator.graphs import Step, as_list, as_object
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.scope import ITEM, Place, places, process_scope

UNKNOWN_FIELD = "PGX202"
"""The code of the profile that ``PGV025`` and ``PGV026`` are reported instead of."""

SCOPES = frozenset({"input", "state", "steps", "trigger", "math"})
"""The names that the item of a ``map`` cannot take."""

_IDENTIFIER = re.compile(r"[_a-zA-Z][_a-zA-Z0-9]*")


def checked_strings(
    context: Context, manifest: Manifest, place: Place
) -> Iterator[tuple[str, str, Checked | Rejected | None]]:
    """Yield the pointer, text and check of every string of ``place``."""
    for pointer, text, form in strings(place.value, place.pointer, place.form):
        yield pointer, text, check_string(context, manifest, pointer, text, form, place.variables)


def _nodes(text: str) -> dict[int, tuple[Expr, Expr | None]]:
    """Return every node of the expressions of ``text`` by its identity, with its parent."""
    found: dict[int, tuple[Expr, Expr | None]] = {}
    # Only the forms member and expression read differently from a manifest string.
    roots = expressions(text, "manifest-string")  # pragma: no mutate
    pending: list[tuple[Expr, Expr | None]] = [(e, None) for e in roots]
    while pending:
        node, parent = pending.pop()
        found[id(node)] = (node, parent)
        pending += [(part, node) for part in parts(node)]
    return found


def _selected(node: Expr) -> str | None:
    """Return the step ``node`` selects from ``steps``, ``steps.<id>`` or ``steps['<id>']``."""
    if isinstance(node, Select) and node.operand == Ident(STEPS):
        return node.name
    if isinstance(node, Index) and node.operand == Ident(STEPS):
        return literal(node.index)
    return None


def _span(node: Select | Index) -> Span:
    return node.name_span if isinstance(node, Select) else node.index.span


def _instead(
    diagnostic: Diagnostic, text: str, variables: Variables
) -> tuple[str, Span, str] | None:
    """Return the code, span and step of the rule reported instead of ``diagnostic``, if one."""
    for node, parent in _nodes(text).values():
        if not isinstance(node, Select | Index) or _span(node) != diagnostic.span:
            continue
        step = _selected(node)
        if step is not None and step in variables.steps:
            reads_error = isinstance(parent, Select) and parent.name == "error"
            if reads_error and parent is not None and step in variables.handlers:
                return "PGV026", parent.span, step
            return "PGV025", node.span, step
        inner = _selected(node.operand)
        if isinstance(node, Select) and inner is not None and node.name in ("output", "error"):
            code = "PGV026" if node.name == "error" else "PGV025"
            return code, node.span if code == "PGV026" else node.operand.span, inner
    return None


def _handler(variables: Variables, step: str) -> str:
    target = variables.handlers.get(step, "")  # pragma: no mutate - None is as false as ""
    return (
        f"Read the failure in '{target}', the step the onError of '{step}' routes to."
        if target
        else (f"Read the failure of '{step}' only where every path arrives through its onError.")
    )


def _findings(context: Context) -> list[tuple[str, Finding]]:
    """Return every finding of the expressions of every manifest, with its code."""

    def compute() -> list[tuple[str, Finding]]:
        found: list[tuple[str, Finding]] = []
        for manifest in context.manifests:
            for place in places(context, manifest):
                for pointer, text, outcome in checked_strings(context, manifest, place):
                    if isinstance(outcome, Rejected):
                        found += _rejected(manifest, pointer, text, outcome, place.variables)
        return found

    return context.memo((_findings,), compute)  # pragma: no mutate - one value for one validation


def _rejected(
    manifest: Manifest, pointer: str, text: str, outcome: Rejected, variables: Variables
) -> Iterator[tuple[str, Finding]]:
    for diagnostic in outcome.diagnostics:
        if diagnostic.code != UNKNOWN_FIELD:
            yield diagnostic.code, Finding.of(diagnostic, manifest.source)
            continue
        instead = _instead(diagnostic, text, variables)
        if instead is None:
            yield diagnostic.code, Finding.of(diagnostic, manifest.source)
            continue
        code, span, step = instead
        if code == "PGV025":
            message = (
                f"The step '{step}' is not certain to have completed here: not every path to"
                f" this place leaves '{step}' with its output."
            )
            fix = (
                f"Read '{step}' only after every path to this step passes through it,"
                " or move the expression."
            )
        else:
            message = (
                f"The failure of '{step}' is not known here; it is read only in the step its"
                " onError routes to."
            )
            fix = _handler(variables, step)
        yield (
            code,
            Finding(source=manifest.source, pointer=pointer, message=message, fix=fix, span=span),
        )


@rule("PGV025")
def not_certain_to_have_completed(context: Context) -> Iterator[Finding]:
    """Report an expression that reads a step not certain to have completed at its place."""
    return (finding for code, finding in _findings(context) if code == "PGV025")


@rule("PGV025")
def not_well_typed(context: Context) -> Iterator[Finding]:
    """Report an expression that the expression profile rejects, with the profile's code.

    Registered with ``PGV025``, the rule reported in place of the profile's ``PGX202`` where it
    names the cause; every finding names its code of the area X.
    """
    for code, finding in _findings(context):
        if not code.startswith("PGV"):
            yield Finding(
                source=finding.source,
                pointer=finding.pointer,
                message=finding.message,
                fix=finding.fix,
                span=finding.span,
                expected=finding.expected,
                actual=finding.actual,
                code=code,
            )


@rule("PGV026")
def failure_not_known(context: Context) -> Iterator[Finding]:
    """Report an expression that reads the failure of a step where it is not known."""
    return (finding for code, finding in _findings(context) if code == "PGV026")


def _process_steps(context: Context) -> Iterator[tuple[Manifest, Step]]:
    for manifest in context.manifests:
        if manifest.kind == "Process":
            for step in process_scope(context, manifest).process.steps:
                yield manifest, step


@rule("PGV027")
def identifier_is_keyword(context: Context) -> Iterator[Finding]:
    """Report a step or element whose identifier is a keyword of the expression language."""
    found: list[tuple[Manifest, str, str]] = [
        (manifest, step.pointer, step.id) for manifest, step in _process_steps(context)
    ]
    for manifest in context.manifests:
        implementation = as_object(as_object(manifest.value.get("spec")).get("implementation"))
        if manifest.kind == "Skill" and implementation.get("kind") == "composite":
            for index, element in enumerate(as_list(implementation.get("steps"))):
                identifier = str(as_object(element).get("id"))
                found.append((manifest, f"/spec/implementation/steps/{index}", identifier))
    for manifest, pointer, identifier in found:
        if identifier in KEYWORDS:
            yield Finding(
                source=manifest.source,
                pointer=pointer,
                message=(
                    f"'{identifier}' is a keyword of the expression language and cannot be read"
                    f" as steps.{identifier}."
                ),
                fix=f"Rename the step, such as '{identifier}Step'.",
            )


def item_problem(name: str, enclosing: list[str]) -> str | None:
    """Return why ``name`` cannot name the item of a map inside maps named ``enclosing``."""
    if not _IDENTIFIER.fullmatch(name):
        return "it is not an identifier of the expression language"
    if name in KEYWORDS or name in RESERVED:
        return "it is a keyword or a reserved word of the expression language"
    if name in SCOPES:
        return f"'{name}' is a scope of the expression language"
    if name in enclosing:
        return "it is the name of the item of an enclosing map"
    return None


@rule("PGV028")
def item_name_unusable(context: Context) -> Iterator[Finding]:
    """Report a name in ``as`` that cannot name the item of a map."""
    for manifest, step in _process_steps(context):
        name = step.value.get("as")
        if step.kind != "map" or not isinstance(name, str):
            continue
        enclosing: list[str] = []
        holder = step.graph.holder
        while holder is not None:
            if holder.kind == "map":
                enclosing.append(str(holder.value.get("as", ITEM)))
            holder = holder.graph.holder
        problem = item_problem(name, enclosing)
        if problem is not None:
            suggestion = f"{name}Item"
            while suggestion in enclosing:
                suggestion += "Item"
            at = child(step.pointer, "as")
            yield Finding(
                source=manifest.source,
                pointer=at,
                message=f"'{name}' cannot name the item: {problem}.",
                fix=Fix(
                    f"Choose another name, such as '{suggestion}'.", Replacement(at, suggestion)
                ),
            )
