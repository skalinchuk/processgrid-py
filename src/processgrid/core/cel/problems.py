"""A mistake found in an expression, before it is placed in a manifest as a diagnostic.

The parser, the checker and the evaluator report what they find as a ``Problem``: the code of the
profile, the span in the string that holds the expression, the message and, when one can be
named, the fix. ``diagnostic`` places it at the pointer of that string.
"""

from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import ABSENT, Absent, Diagnostic, Fix, Replacement, Span


@dataclass(frozen=True, slots=True)
class Problem:
    """One mistake; ``replacement`` is the whole corrected string, if the correction is certain."""

    code: str
    span: Span
    message: str
    expected: JsonValue | Absent = ABSENT
    actual: JsonValue | Absent = ABSENT
    fix: str | None = None
    replacement: str | None = None

    def diagnostic(self, pointer: str, source: str | None) -> Diagnostic:
        """Return the diagnostic of this problem in the string at ``pointer`` of ``source``."""
        fix = None
        if self.fix is not None:
            replacement = None
            if self.replacement is not None:
                replacement = Replacement(pointer, self.replacement)
            fix = Fix(self.fix, replacement)
        return Diagnostic(
            code=self.code,
            severity="error",
            pointer=pointer,
            message=self.message,
            source=source,
            span=self.span,
            expected=self.expected,
            actual=self.actual,
            fix=fix,
        )


class SyntaxProblem(Exception):  # noqa: N818 - a finding about the input, not a failure of the engine
    """A syntax error that ends parsing, carrying its ``problem``."""

    def __init__(self, problem: Problem) -> None:
        """Keep ``problem``."""
        super().__init__(problem.message)
        self.problem = problem


def syntax(  # noqa: PLR0913 - the fields of a diagnostic
    code: str,
    span: Span,
    message: str,
    *,
    expected: JsonValue | Absent = ABSENT,
    actual: JsonValue | Absent = ABSENT,
    fix: str | None = None,
) -> SyntaxProblem:
    """Return the exception of a syntax error."""
    return SyntaxProblem(Problem(code, span, message, expected, actual, fix))


def edit(text: str, span: Span, replacement: str) -> str:
    """Return ``text`` with the code points of ``span`` replaced by ``replacement``."""
    return text[: span.start] + replacement + text[span.end :]
