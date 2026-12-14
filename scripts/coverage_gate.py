"""Coverage gate: line and branch coverage, each against its own minimum.

Usage: ``coverage_gate.py COVERAGE.json`` with the report written by ``pytest --cov-report=json``.

The report measures the core and the command line. The two figures are gated separately, never
as coverage.py's combined score: fully covered branches must not make up for uncovered lines, nor
the other way round. The minimums are ``coverage-min-lines`` and ``coverage-min-branches`` in
``[tool.quality-gates]`` of ``pyproject.toml``, in percent. The check fails when the report
measured no line at all.
"""

import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEYS = ("num_statements", "covered_lines", "num_branches", "covered_branches")


def minimums(root: Path = ROOT) -> tuple[float, float]:
    """Return the lowest allowed line and branch coverage, in percent."""
    with (root / "pyproject.toml").open("rb") as stream:
        gates = tomllib.load(stream)["tool"]["quality-gates"]
    return float(gates["coverage-min-lines"]), float(gates["coverage-min-branches"])


def percent(covered: int, total: int) -> float:
    """Return ``covered`` over ``total`` in percent; nothing to cover is fully covered."""
    return 100.0 * covered / total if total else 100.0


def gate(totals: dict[str, int], min_lines: float, min_branches: float) -> tuple[bool, str]:
    """Apply both minimums to the ``totals`` of a coverage report; return the verdict line."""
    lines, covered_lines = totals["num_statements"], totals["covered_lines"]
    branches, covered_branches = totals["num_branches"], totals["covered_branches"]
    if lines == 0:
        return False, "coverage: FAIL: no line of the core was measured"
    line_score = percent(covered_lines, lines)
    branch_score = percent(covered_branches, branches)
    summary = (
        f"lines {line_score:.1f} % ({covered_lines}/{lines}), minimum {min_lines:g} %; "
        f"branches {branch_score:.1f} % ({covered_branches}/{branches}), "
        f"minimum {min_branches:g} %"
    )
    short = [
        f"{kind} {score:.1f} % < {minimum:g} %"
        for kind, score, minimum in (
            ("lines", line_score, min_lines),
            ("branches", branch_score, min_branches),
        )
        if score < minimum
    ]
    if short:
        return False, (
            f"coverage: FAIL: Required test coverage of the core not reached: {', '.join(short)}"
            f" ({summary})"
        )
    return True, f"coverage: PASS: {summary}"


def main(argv: list[str]) -> int:
    """Read the report, apply the minimums and print the verdict."""
    if len(argv) != 1:
        print(__doc__)
        return 2
    report = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    totals = {key: int(report["totals"][key]) for key in KEYS}
    passed, line = gate(totals, *minimums())
    print(line)
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
