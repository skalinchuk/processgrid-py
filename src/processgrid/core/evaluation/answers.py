"""The answer of a metric's skill for one record and its score (``H-EVAL-4``, ``H-EVAL-5``).

A call of the skill either returned an output or failed with a typed error. An output scores when
it is valid against the output type of the skill and its ``score`` is a number from 0 to 1: the
score is that number, exactly, and the whole output is kept, further members included. Anything
else scores 0 and keeps a failure: the typed error of the failed call, or an error of the type
``output-invalid`` when the output is not valid or its ``score`` lies outside 0 to 1. Nothing is
repaired: a text that spells a number is not a number, and a score above 1 is not brought down.

Whether an output is valid against the output type is decided by the caller, who holds the type,
and handed in as a predicate.
"""

from collections.abc import Callable
from dataclasses import dataclass
from fractions import Fraction

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation.exact import exact, is_number, score_text

OUTPUT_INVALID = "output-invalid"
"""The type of the error kept for an output that is not valid or whose score is outside 0 to 1."""


@dataclass(frozen=True, slots=True)
class Returned:
    """The call of the skill completed with ``output``."""

    output: JsonValue


@dataclass(frozen=True, slots=True)
class CallFailed:
    """The call of the skill failed with the typed ``error``."""

    error: JsonObject


type Answer = Returned | CallFailed


@dataclass(frozen=True, slots=True)
class Answered:
    """A valid output: its exact ``score`` and the whole ``output``."""

    score: Fraction
    output: JsonValue


@dataclass(frozen=True, slots=True)
class MetricFailed:
    """A failed metric: the score 0, and the ``error`` kept in place of the output."""

    error: JsonObject

    @property
    def score(self) -> Fraction:
        """A failed metric scores 0."""
        return Fraction(0)


type CaseScore = Answered | MetricFailed


def read_answer(answer: Answer, valid: Callable[[JsonValue], bool]) -> CaseScore:
    """Return the score of a record for a metric from the answer of its skill.

    ``valid`` tells whether an output is valid against the output type of the skill.
    """
    if isinstance(answer, CallFailed):
        return MetricFailed(answer.error)
    output = answer.output
    score = output.get("score") if isinstance(output, dict) else None
    if is_number(score) and 0 <= exact(score) <= 1 and valid(output):
        return Answered(exact(score), output)
    return MetricFailed({"type": OUTPUT_INVALID})


def case_score_json(found: CaseScore) -> JsonObject:
    """Return the score of a record for a metric as a score record writes it."""
    if isinstance(found, Answered):
        return {"outcome": "answered", "score": score_text(found.score), "output": found.output}
    return {"outcome": "failed", "score": "0", "error": found.error}
