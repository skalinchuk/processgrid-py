"""The answer of assignability (the specification's ``profiles/assignability.md``).

``assignable(source, target)`` answers ``Assignable``, ``NotAssignable`` (reported as ``PGV021``
by an edge, or used by the expression checker), or ``OverLimit`` when it could not complete the
decision within its resources (reported as ``PGV022``). An interrupted decision never answers
``Assignable``.

The limits the specification fixes are part of the algorithm, not resources: a repetition in a
pattern counted above 200, a comparison nested more than 256 levels deep and the other
conservative cases answer ``NotAssignable`` with a reason that begins "not decided", as every
engine answers them. Only the engine's own budgets (the states of the automata of patterns, the
size of the program that matches a pattern, the size of exact numbers, the interpreter's stack)
give ``OverLimit``.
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
    """The decision ran out of the engine's own budgets: neither answer is given.

    The limits of the specification's algorithm never give this: see the module's documentation.
    """

    reason: str


type Verdict = Assignable | NotAssignable | OverLimit
"""What ``assignable`` answers."""
