"""Assignability of profile schemas (the specification's ``profiles/assignability.md``).

``assignable(source, target)`` answers whether every instance valid against the source is valid
against the target, exactly as the specification's algorithm answers: "not assignable" in its
conservative cases too, and never "assignable" for a comparison it could not complete.
"""

from processgrid.core.schema.assignability.check import compare
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import OverLimit, Verdict


def assignable(source: Type, target: Type) -> Verdict:
    """Whether the schema ``source`` is assignable to the schema ``target``.

    Answers ``Assignable``; ``NotAssignable`` with the pointers where inclusion fails, a reason
    (beginning "not decided" for a comparison that was not completed) and a counterexample where
    the failing step has one; or ``OverLimit`` when the comparison ran out of the interpreter's
    stack before it reached the limits of the algorithm.
    """
    try:
        return compare(source, target)
    except RecursionError:
        return OverLimit("the comparison needs more stack than the interpreter allows")


__all__ = ["assignable"]
