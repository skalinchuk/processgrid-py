"""The expression language: parser, type checker and evaluator of the restricted CEL profile.

``check`` reads a string that holds an expression (on its own, or as a manifest string) and checks
it against the types of its variables; ``evaluate`` runs what ``check`` accepted with the values
of the variables.
"""

from processgrid.core.cel.checker import Checked, Rejected, check
from processgrid.core.cel.evaluator import CelValue, Failed, Value, evaluate
from processgrid.core.cel.templates import Form

__all__ = ["CelValue", "Checked", "Failed", "Form", "Rejected", "Value", "check", "evaluate"]
