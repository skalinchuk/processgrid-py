"""Expressions embedded in manifest strings: whole values, templates and literals.

A manifest string is a whole value (``"${ input.order }"``), a template
(``"Loan renewed for ${ input.memberId }"``) or a literal without ``${``. ``read`` divides it as the
profile's Embedding section defines, parses each embedded expression and applies the limits of
length and depth to each. With the form ``expression`` the string is one expression, without
``${`` and ``}``.
"""

import re
from dataclasses import dataclass
from typing import Literal

from processgrid.core.cel.ast import Expr
from processgrid.core.cel.parser import MAX_LENGTH, parse
from processgrid.core.cel.problems import Problem, SyntaxProblem
from processgrid.core.diagnostics import Span

type Form = Literal["expression", "manifest-string", "member"]
"""How a string holds its expression: on its own, as a manifest string, or as a member's value."""

_WHITESPACE = "\t\n\r "
_SCAN = re.compile(
    r"(?<![_a-zA-Z0-9])[rR](?:'[^'\r\n]*'?|\"[^\"\r\n]*\"?)"
    r"|'(?:\\.|[^\\'\r\n])*'?|\"(?:\\.|[^\\\"\r\n])*\"?|[{}]",
    re.DOTALL,
)
"""What decides where an embedded expression ends: string literals, raw or not, and braces."""
_MARKER = re.compile(r"\$\$\{|\$\{")


@dataclass(frozen=True, slots=True)
class Whole:
    """One expression that is the whole value: its value is the value of the string."""

    expr: Expr


@dataclass(frozen=True, slots=True)
class Template:
    """Text with embedded expressions: each part is text, or an expression to convert to text."""

    parts: tuple[str | Expr, ...]


@dataclass(frozen=True, slots=True)
class Text:
    """A literal string: no expression."""

    value: str


type Shape = Whole | Template | Text
"""What a string holds."""


@dataclass(frozen=True, slots=True)
class Reading:
    """The shape of a string, unless a syntax error ended parsing, and every syntax problem."""

    shape: Shape | None
    problems: tuple[Problem, ...]


def _closing_brace(text: str, start: int) -> int | None:
    """Return the index of the ``}`` that ends the expression beginning at ``start``, if any.

    It is the first ``}`` outside a string literal that does not close a ``{`` opened inside the
    expression. A string literal ends at its quote or at a line break, where it is unterminated.
    """
    braces = 0
    for found in _SCAN.finditer(text, start):
        if found.group() == "{":
            braces += 1
        elif found.group() == "}":
            if braces == 0:
                return found.start()
            braces -= 1
    return None


def _expression(
    text: str, start: int, end: int, problems: list[Problem], *, standalone: bool = False
) -> Expr | None:
    """Parse the expression ``text[start:end]``, recording its problems; ``None`` on an error.

    The length limit counts every code point of an expression on its own, its surrounding
    whitespace included; of an embedded one, only what lies between that whitespace.
    """
    inner = text[start:end]
    first, last = start, end
    start += len(inner) - len(inner.lstrip(_WHITESPACE))
    end -= len(inner) - len(inner.rstrip(_WHITESPACE))
    if not standalone:
        first, last = start, end
    length = last - first
    if length > MAX_LENGTH:
        problems.append(
            Problem(
                "PGX005",
                Span(first, last),
                f"The expression is {length} code points long; at most {MAX_LENGTH} are allowed.",
                expected=MAX_LENGTH,
                actual=length,
            )
        )
        return None
    try:
        parsed = parse(text, start, end)
    except SyntaxProblem as error:
        problems.append(error.problem)
        return None
    problems.extend(parsed.mistakes)
    return parsed.expr


def _unclosed(start: int, end: int) -> Problem:
    return Problem(
        "PGX007",
        Span(start, end),
        "'${' has no closing '}'.",
        fix="Close the expression with '}', or write '$${' for the text '${'.",
    )


def _empty(start: int, end: int) -> Problem:
    return Problem("PGX007", Span(start, end), "'${ }' holds no expression.")


def _divide(text: str, problems: list[Problem]) -> list[str | Expr] | None:
    """Divide a manifest string into text and expressions; ``None`` when one of them failed."""
    parts: list[str | Expr] = []
    text_part: list[str] = []
    failed: list[int] = []
    cursor = 0
    for marker in _MARKER.finditer(text):
        if marker.start() < cursor:
            continue
        text_part.append(text[cursor : marker.start()])
        cursor = marker.end()
        if marker.group() == "$${":
            text_part.append("${")
            continue
        closing = _closing_brace(text, cursor)
        if closing is None:
            problems.append(_unclosed(marker.start(), len(text)))
            return None
        expr = None
        if text[cursor:closing].strip(_WHITESPACE) == "":
            problems.append(_empty(marker.start(), closing + 1))
        else:
            expr = _expression(text, cursor, closing, problems)
        if expr is None:
            failed.append(marker.start())  # pragma: no mutate - only whether one failed is read
        else:
            before = "".join(text_part)
            parts.extend([before, expr] if before else [expr])
            text_part = []
        cursor = closing + 1
    text_part.append(text[cursor:])
    rest = "".join(text_part)
    if rest:
        parts.append(rest)
    return None if failed else parts


def read(text: str, form: Form) -> Reading:
    """Divide ``text`` by its ``form`` and parse its expressions."""
    problems: list[Problem] = []
    if form == "expression":
        expr = _expression(text, 0, len(text), problems, standalone=True)
        return Reading(None if expr is None else Whole(expr), tuple(problems))
    parts = _divide(text, problems)
    if parts is None:
        return Reading(None, tuple(problems))
    expressions = [part for part in parts if not isinstance(part, str)]
    if not expressions:
        return Reading(Text(text.replace("$${", "${")), ())
    if len(parts) == 1 and text.startswith("${") and text.endswith("}"):
        return Reading(Whole(expressions[0]), tuple(problems))
    return Reading(Template(tuple(parts)), tuple(problems))
