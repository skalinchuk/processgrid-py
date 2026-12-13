"""The expression language: parser, type checker and evaluator of the restricted CEL profile.

``check`` reads a string that holds an expression (on its own, or as a manifest string) and checks
it against the types of its variables.
"""

from processgrid.core.cel.checker import Checked, Rejected, check
from processgrid.core.cel.templates import Form

__all__ = ["Checked", "Form", "Rejected", "check"]
