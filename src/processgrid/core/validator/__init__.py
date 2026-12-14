"""Static validation: every rule of the specification's static catalogue.

``validate`` checks a ``World``, the inputs of static validation as values, and returns its
diagnostics. The rules are functions registered with ``rule`` in the modules of
``processgrid.core.validator.rules``, each given the one ``Context`` of the validation; see
``processgrid.core.validator.registry`` for how a rule is written and found.
"""

from processgrid.core.validator.context import Context
from processgrid.core.validator.engine import accept, validate
from processgrid.core.validator.registry import Catalogue, Finding, Rule, discover, rule
from processgrid.core.validator.world import (
    Document,
    Engine,
    Environment,
    Link,
    RegisteredVersion,
    Registry,
    Transition,
    World,
)

__all__ = [
    "Catalogue",
    "Context",
    "Document",
    "Engine",
    "Environment",
    "Finding",
    "Link",
    "RegisteredVersion",
    "Registry",
    "Rule",
    "Transition",
    "World",
    "accept",
    "discover",
    "rule",
    "validate",
]
