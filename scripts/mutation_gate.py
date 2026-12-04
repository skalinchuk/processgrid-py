"""Mutation gate: read the mutation testing statistics, write the score, apply the threshold.

Usage: ``mutation_gate.py STATS.json SCORE.json`` with the statistics written by
``mutmut export-cicd-stats``. The score is the killed mutants over all mutants that were not
skipped, in percent; it is written to ``SCORE.json`` for tracking. A mutant that timed out was not
caught by a test: it counts against the score and fails the check. The check fails when the score
is below ``mutation-min-score`` in ``[tool.quality-gates]`` of ``pyproject.toml``, when no mutant
was tested, or when any mutant timed out, is suspicious, crashed the tests, or is not covered by a
test.

An equivalent mutant (one no test can tell from the original) is not excused by lowering the
threshold: it is excluded at its line with ``# pragma: no mutate`` and a comment giving the reason.
"""

import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
# Outcomes that fail the check whatever the score.
FAILING = ("timeout", "no_tests", "suspicious", "segfault")


def minimum_score() -> float:
    """Return the lowest allowed score in percent."""
    with (ROOT / "pyproject.toml").open("rb") as stream:
        gates = tomllib.load(stream)["tool"]["quality-gates"]
    return float(gates["mutation-min-score"])


def evaluate(stats: dict[str, int], minimum: float) -> tuple[bool, float, str]:
    """Return whether ``stats`` pass, the score in percent, and the verdict line."""
    tested = stats["total"] - stats["skipped"]
    killed = stats["killed"]
    if tested <= 0:
        return False, 0.0, "mutation: FAIL: no mutant was tested"
    score = 100.0 * killed / tested
    summary = f"score {score:.1f} % ({killed}/{tested} mutants killed), minimum {minimum:g} %"
    problems = [
        f"{stats[kind]} {kind.replace('_', ' ')}"
        for kind in ("survived", *FAILING)
        if stats.get(kind, 0)
    ]
    if score < minimum or any(stats.get(kind, 0) for kind in FAILING):
        return False, score, f"mutation: FAIL: {summary}; {', '.join(problems)}"
    return True, score, f"mutation: PASS: {summary}"


def main(argv: list[str]) -> int:
    """Compute, write and check the mutation score."""
    if len(argv) != 2:
        print(__doc__)
        return 2
    stats = {str(k): int(v) for k, v in json.loads(Path(argv[0]).read_text("utf-8")).items()}
    minimum = minimum_score()
    passed, score, line = evaluate(stats, minimum)
    record = {"score": round(score, 2), "minimum": minimum, **stats}
    Path(argv[1]).write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    print(line)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
