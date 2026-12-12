"""The answer of assignability (the specification's ``profiles/assignability.md``).

``assignable(source, target)`` answers ``Assignable``, ``NotAssignable`` (reported as ``PGV021``
by an edge, or used by the expression checker), or ``OverLimit`` when it could not complete the
decision within its resources (reported as ``PGV022``). An interrupted decision never answers
``Assignable``.
"""

from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics.diagnostic import ABSENT, Absent


@dataclass(frozen=True, slots=True)
class Assignable:
    """Every instance of the source is valid against the target, by the algorithm."""


@dataclass(frozen=True, slots=True)
class NotAssignable:
    """The algorithm answers "not assignable".

    ``source_pointer`` and ``target_pointer`` are where inclusion fails, each in its own
    document; ``reason`` is one sentence, beginning "not decided" for a conservative case;
    ``counterexample`` is a value the source accepts and the target rejects, when the failing
    step has one, and ``ABSENT`` otherwise.
    """

    source_pointer: str
    target_pointer: str
    reason: str
    counterexample: JsonValue | Absent = ABSENT


@dataclass(frozen=True, slots=True)
class OverLimit:
    """The decision was not completed within the resource limits: neither answer is given."""

    reason: str


type Verdict = Assignable | NotAssignable | OverLimit
"""What ``assignable`` answers."""
