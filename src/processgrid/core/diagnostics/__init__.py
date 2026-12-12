"""Diagnostics: stable codes, severities and locations, as the specification defines them."""

from processgrid.core.diagnostics.diagnostic import (
    ABSENT,
    SEVERITIES,
    Absent,
    Diagnostic,
    Fix,
    Replacement,
    Severity,
    Span,
    error,
)
from processgrid.core.diagnostics.pointer import child, escape, is_pointer, join, split, unescape

__all__ = [
    "ABSENT",
    "SEVERITIES",
    "Absent",
    "Diagnostic",
    "Fix",
    "Replacement",
    "Severity",
    "Span",
    "child",
    "error",
    "escape",
    "is_pointer",
    "join",
    "split",
    "unescape",
]
