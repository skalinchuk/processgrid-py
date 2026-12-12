"""The diagnostic: one machine-readable finding about a document.

The fields are those of the specification's ``diagnostic.schema.json``. A diagnostic that breaks
the rules of that schema is a defect of the engine, not a fault of the document, and is refused
with ``ValueError`` when it is made.
"""

import enum
import re
from dataclasses import dataclass
from typing import Literal

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics.pointer import is_pointer

type Severity = Literal["error", "warning", "info"]
"""How serious a finding is: ``error`` makes the document invalid."""

SEVERITIES: tuple[Severity, ...] = ("error", "warning", "info")

_CODE = re.compile(r"PG[A-Z][0-9]{3}")


class Absent(enum.Enum):
    """The marker of an optional JSON member that is left out, as distinct from ``null``."""

    ABSENT = "absent"


ABSENT = Absent.ABSENT


def _check_pointer(pointer: str) -> None:
    if not is_pointer(pointer):
        raise ValueError(f"not a JSON pointer: {pointer!r}")


def _check_text(name: str, text: str) -> None:
    if not text:
        raise ValueError(f"{name} must not be empty")


@dataclass(frozen=True, slots=True)
class Span:
    """A part of the string at a pointer: code points from ``start`` up to but excluding ``end``."""

    start: int
    end: int

    def __post_init__(self) -> None:
        """Refuse a negative start or an end before the start."""
        if self.start < 0 or self.end < self.start:
            raise ValueError(f"a span runs forward from zero, got {self.start}..{self.end}")

    def to_json(self) -> JsonObject:
        """Return the span as JSON data."""
        return {"start": self.start, "end": self.end}


@dataclass(frozen=True, slots=True)
class Replacement:
    """A correction a program can apply: put ``value`` at ``pointer``."""

    pointer: str
    value: JsonValue

    def __post_init__(self) -> None:
        """Refuse a pointer that is not well formed."""
        _check_pointer(self.pointer)

    def to_json(self) -> JsonObject:
        """Return the replacement as JSON data."""
        return {"pointer": self.pointer, "value": self.value}


@dataclass(frozen=True, slots=True)
class Fix:
    """A suggested correction: a sentence for a person and, optionally, a replacement."""

    description: str
    replacement: Replacement | None = None

    def __post_init__(self) -> None:
        """Refuse an empty description."""
        _check_text("the description of a fix", self.description)

    def to_json(self) -> JsonObject:
        """Return the fix as JSON data."""
        data: JsonObject = {"description": self.description}
        if self.replacement is not None:
            data["replacement"] = self.replacement.to_json()
        return data


@dataclass(frozen=True, slots=True, kw_only=True)
class Diagnostic:
    """One finding: which rule was broken (``code``), how seriously, and where.

    ``pointer`` points into the document named by ``source``; ``span`` names a part of the string
    found there. ``expected`` and ``actual`` are JSON data, left out when ``ABSENT``.
    """

    code: str
    severity: Severity
    pointer: str
    message: str
    source: str | None = None
    span: Span | None = None
    expected: JsonValue | Absent = ABSENT
    actual: JsonValue | Absent = ABSENT
    fix: Fix | None = None

    def __post_init__(self) -> None:
        """Refuse a field that the schema of a diagnostic does not allow."""
        if _CODE.fullmatch(self.code) is None:
            raise ValueError(
                f"a code is PG, an upper-case letter and three digits, got {self.code!r}"
            )
        if self.severity not in SEVERITIES:
            raise ValueError(f"unknown severity {self.severity!r}")
        _check_pointer(self.pointer)
        _check_text("the message of a diagnostic", self.message)
        if self.source is not None:
            _check_text("the source of a diagnostic", self.source)

    def to_json(self) -> JsonObject:
        """Return the diagnostic as JSON data, in the form of the specification's schema."""
        data: JsonObject = {
            "code": self.code,
            "severity": self.severity,
            "pointer": self.pointer,
        }
        if self.source is not None:
            data["source"] = self.source
        if self.span is not None:
            data["span"] = self.span.to_json()
        data["message"] = self.message
        if self.expected is not ABSENT:
            data["expected"] = self.expected
        if self.actual is not ABSENT:
            data["actual"] = self.actual
        if self.fix is not None:
            data["fix"] = self.fix.to_json()
        return data


def error(code: str, pointer: str, message: str, *, source: str | None = None) -> Diagnostic:
    """Return a diagnostic of severity ``error`` with only the fields every diagnostic has."""
    return Diagnostic(code=code, severity="error", pointer=pointer, message=message, source=source)
