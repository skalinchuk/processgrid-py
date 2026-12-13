"""The syntax tree of an expression of the restricted CEL profile.

Every node carries its ``span``: the code points of the text it was parsed from, counted from the
start of the string that holds the expression (the manifest string, ``${`` included, or the
expression given on its own). Spans do not take part in the equality of nodes, so that a tree
printed by ``unparse`` and parsed again is equal to the tree it was printed from.

Macros are not expanded: ``has(e.f)`` and ``e.all(x, p)`` are calls, recognised by the checker.
Parentheses are not nodes.
"""

from dataclasses import dataclass, field
from typing import Literal as Kind

from processgrid.core.diagnostics import Span

type LiteralKind = Kind["int", "double", "string", "bool", "null"]
"""The kind of a literal."""

type LiteralValue = int | float | str | bool | None
"""The value of a literal: an ``int`` literal may be 2**63, the magnitude of the smallest int."""

_NO_SPAN = Span(0, 0)


@dataclass(frozen=True, slots=True)
class Ident:
    """A name: a scope, an iteration variable, or the namespace ``math`` of a call."""

    name: str
    span: Span = field(default=_NO_SPAN, compare=False)


@dataclass(frozen=True, slots=True)
class Literal:
    """A literal of one of the five kinds; ``kind`` tells ``1`` from ``1.0`` and from ``true``."""

    kind: LiteralKind
    value: LiteralValue
    span: Span = field(default=_NO_SPAN, compare=False)


@dataclass(frozen=True, slots=True)
class Select:
    """``operand.name``; ``name_span`` is the span of the name alone."""

    operand: "Expr"
    name: str
    span: Span = field(default=_NO_SPAN, compare=False)
    name_span: Span = field(default=_NO_SPAN, compare=False)


@dataclass(frozen=True, slots=True)
class Index:
    """``operand[index]``."""

    operand: "Expr"
    index: "Expr"
    span: Span = field(default=_NO_SPAN, compare=False)


@dataclass(frozen=True, slots=True)
class Call:
    """``name(args)``, or ``target.name(args)`` when ``target`` is not ``None``."""

    name: str
    args: "tuple[Expr, ...]"
    target: "Expr | None" = None
    span: Span = field(default=_NO_SPAN, compare=False)
    name_span: Span = field(default=_NO_SPAN, compare=False)


@dataclass(frozen=True, slots=True)
class Unary:
    """``!operand`` or ``-operand``."""

    op: Kind["!", "-"]
    operand: "Expr"
    span: Span = field(default=_NO_SPAN, compare=False)


type BinaryOp = Kind[
    "||", "&&", "==", "!=", "<", "<=", ">", ">=", "in", "+", "-", "*", "/", "%", "??"
]
"""A binary operator. ``??`` is not CEL: it is kept for the checker to report (``PGX104``)."""


@dataclass(frozen=True, slots=True)
class Binary:
    """``left op right``; ``op_span`` is the span of the operator as written."""

    op: BinaryOp
    left: "Expr"
    right: "Expr"
    span: Span = field(default=_NO_SPAN, compare=False)
    op_span: Span = field(default=_NO_SPAN, compare=False)


@dataclass(frozen=True, slots=True)
class Conditional:
    """``condition ? then : otherwise``."""

    condition: "Expr"
    then: "Expr"
    otherwise: "Expr"
    span: Span = field(default=_NO_SPAN, compare=False)


@dataclass(frozen=True, slots=True)
class ListLit:
    """``[elements]``."""

    elements: "tuple[Expr, ...]"
    span: Span = field(default=_NO_SPAN, compare=False)


@dataclass(frozen=True, slots=True)
class MapLit:
    """``{key: value, ...}``, the entries in the order written."""

    entries: "tuple[tuple[Expr, Expr], ...]"
    span: Span = field(default=_NO_SPAN, compare=False)


type Expr = (
    Ident | Literal | Select | Index | Call | Unary | Binary | Conditional | ListLit | MapLit
)
"""A node of the tree."""


def depth(expr: Expr) -> int:
    """Return the depth of ``expr``: 1 for a leaf, and 1 more than its deepest part for a node.

    The tree is walked without recursion, since a chain of binary operators may be as deep as the
    expression is long.
    """
    levels: list[int] = []
    pending: list[tuple[Expr, int]] = [(expr, 1)]
    while pending:
        node, level = pending.pop()
        levels.append(level)
        pending.extend((part, level + 1) for part in parts(node))
    return max(levels)


def parts(expr: Expr) -> "tuple[Expr, ...]":  # noqa: PLR0911 - one return for each kind of node
    """Return the direct parts of ``expr``, in the order they are written."""
    match expr:
        case Ident() | Literal():
            return ()
        case Select(operand=operand):
            return (operand,)
        case Index(operand=operand, index=index):
            return (operand, index)
        case Call(args=args, target=target):
            return args if target is None else (target, *args)
        case Unary(operand=operand):
            return (operand,)
        case Binary(left=left, right=right):
            return (left, right)
        case Conditional(condition=condition, then=then, otherwise=otherwise):
            return (condition, then, otherwise)
        case ListLit(elements=elements):
            return elements
        case MapLit(entries=entries):
            return tuple(part for entry in entries for part in entry)


_ESCAPES = {"\\": "\\\\", "'": "\\'", "\n": "\\n", "\r": "\\r", "\t": "\\t"}


def quote(text: str) -> str:
    """Return ``text`` as a CEL string literal in single quotes."""
    return "'" + "".join(_ESCAPES.get(char, char) for char in text) + "'"


def _literal(expr: Literal) -> str:
    match expr.kind:
        case "null":
            return "null"
        case "bool":
            return "true" if expr.value else "false"
        case "string":
            return quote(str(expr.value))
        case _:
            return repr(expr.value)


def unparse(expr: Expr) -> str:  # noqa: PLR0911 - one return for each kind of node
    """Return a text that parses to ``expr``; every compound part is put in parentheses."""
    match expr:
        case Ident(name=name):
            return name
        case Literal():
            return _literal(expr)
        case Select(operand=operand, name=name):
            return f"({unparse(operand)}).{name}"
        case Index(operand=operand, index=index):
            return f"({unparse(operand)})[{unparse(index)}]"
        case Call(name=name, args=args, target=target):
            arguments = ", ".join(unparse(arg) for arg in args)
            if target is None:
                return f"{name}({arguments})"
            return f"({unparse(target)}).{name}({arguments})"
        case Unary(op="-", operand=Literal(kind="int", value=value)):
            return f"-{value}"
        case Unary(op=op, operand=operand):
            return f"{op}({unparse(operand)})"
        case Binary(op=op, left=left, right=right):
            return f"({unparse(left)}) {op} ({unparse(right)})"
        case Conditional(condition=condition, then=then, otherwise=otherwise):
            return f"({unparse(condition)}) ? ({unparse(then)}) : ({unparse(otherwise)})"
        case ListLit(elements=elements):
            return "[" + ", ".join(unparse(element) for element in elements) + "]"
        case MapLit(entries=entries):
            pairs = (f"{unparse(key)}: {unparse(value)}" for key, value in entries)
            return "{" + ", ".join(pairs) + "}"
