"""Coverage gate: line and branch coverage, each against its own minimum.

Usage: ``coverage_gate.py COVERAGE.json`` with the report written by ``pytest --cov-report=json``.

The report measures the core, the command line, the runtime, the adapters, the ports, authoring and
the two engines (``PARTS``). Each is gated by itself, from the counts of its own files, so that one
never makes up for another; a measured file of none of them fails the check.
The two figures are gated separately, never as coverage.py's combined score: fully covered
branches must not make up for uncovered lines, nor the other way round. The minimums are
``coverage-min-lines`` and ``coverage-min-branches`` in ``[tool.quality-gates]`` of
``pyproject.toml``, in percent, the same for every part. The check fails when the report measured
no line of one of the parts.
"""

import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
KEYS = ("num_statements", "covered_lines", "num_branches", "covered_branches")
PARTS = {
    "core": "src/processgrid/core/",
    "command line": "src/processgrid/cli/",
    "runtime": "src/processgrid/runtime/",
    "adapters": "src/processgrid/adapters/",
    "ports": "src/processgrid/ports/",
    "authoring": "src/processgrid/authoring/",
    "engine": "src/processgrid/engine.py",
    "blocking engine": "src/processgrid/sync.py",
}
"""The parts of the package that are gated, and the directory or the module of each."""


def minimums(root: Path = ROOT) -> tuple[float, float]:
    """Return the lowest allowed line and branch coverage, in percent."""
    with (root / "pyproject.toml").open("rb") as stream:
        gates = tomllib.load(stream)["tool"]["quality-gates"]
    return float(gates["coverage-min-lines"]), float(gates["coverage-min-branches"])


def percent(covered: int, total: int) -> float:
    """Return ``covered`` over ``total`` in percent; nothing to cover is fully covered."""
    return 100.0 * covered / total if total else 100.0


def totals_of(files: dict[str, dict[str, dict[str, int]]], directory: str) -> dict[str, int]:
    """Return the sums of the counts of the ``files`` of a report that lie in ``directory``."""
    summaries = [file["summary"] for name, file in files.items() if name.startswith(directory)]
    return {key: sum(int(summary[key]) for summary in summaries) for key in KEYS}


def gate(
    part: str, totals: dict[str, int], min_lines: float, min_branches: float
) -> tuple[bool, str]:
    """Apply both minimums to the ``totals`` of ``part``; return the verdict line."""
    lines, covered_lines = totals["num_statements"], totals["covered_lines"]
    branches, covered_branches = totals["num_branches"], totals["covered_branches"]
    if lines == 0:
        return False, f"coverage: FAIL: no line of the {part} was measured"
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
            f"coverage: FAIL: Required test coverage of the {part} not reached: {', '.join(short)}"
            f" ({summary})"
        )
    return True, f"coverage: PASS: {part}: {summary}"


def main(argv: list[str]) -> int:
    """Read the report, apply the minimums to each part and print the verdicts."""
    if len(argv) != 1:
        print(__doc__)
        return 2
    report = json.loads(Path(argv[0]).read_text(encoding="utf-8"))
    files = {name.replace("\\", "/"): file for name, file in report["files"].items()}
    verdicts = [
        gate(part, totals_of(files, directory), *minimums()) for part, directory in PARTS.items()
    ]
    strays = sorted(name for name in files if not name.startswith(tuple(PARTS.values())))
    if strays:
        verdicts.append((False, f"coverage: FAIL: measured but not gated: {', '.join(strays)}"))
    for _, line in verdicts:
        print(line)
    return 0 if all(passed for passed, _ in verdicts) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
