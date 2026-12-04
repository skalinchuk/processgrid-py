"""Benchmark gate: fail when a benchmark is slower than its baseline by more than the threshold.

Usage: ``benchmark_gate.py [--update] RESULT.json [RESULT.json ...]`` with the JSON files written
by ``pytest --benchmark-json``, one file per attempt.

The statistic is robust to a shared, noisy machine:

* within one attempt (one result file), each benchmark's time is the minimum over its rounds
  (noise only ever adds time, so the minimum is the closest to the true cost), divided by the
  time of the ``calibration`` benchmark of the same attempt, so the baseline compares like with
  like on a faster or slower machine;
* a benchmark fails only when its ratio exceeds the baseline by more than the threshold in every
  attempt given: one attempt within the threshold is enough. Times of different attempts are never
  combined into one ratio.

The baseline is ``benchmarks/baseline.json``; the threshold is ``benchmark-max-regression`` in
``[tool.quality-gates]`` of ``pyproject.toml``. ``--update`` writes the lowest ratio of each
benchmark over the attempts as the new baseline instead of comparing.
"""

import json
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "benchmarks" / "baseline.json"
CALIBRATION = "test_calibration"


class BenchmarkGateError(Exception):
    """The results or the baseline cannot be used."""


def threshold() -> float:
    """Return the largest allowed relative slowdown, such as 0.05 for 5 %."""
    with (ROOT / "pyproject.toml").open("rb") as stream:
        gates = tomllib.load(stream)["tool"]["quality-gates"]
    return float(gates["benchmark-max-regression"])


def attempt_ratios(path: Path) -> dict[str, float]:
    """Return each benchmark's time relative to the calibration of the same attempt."""
    report = json.loads(path.read_text(encoding="utf-8"))
    times = {str(entry["name"]): float(entry["stats"]["min"]) for entry in report["benchmarks"]}
    reference = times.pop(CALIBRATION, None)
    if reference is None or reference <= 0:
        raise BenchmarkGateError(f"no usable {CALIBRATION} result in {path}")
    if not times:
        raise BenchmarkGateError(f"no benchmark besides the calibration was measured in {path}")
    return {name: value / reference for name, value in sorted(times.items())}


def best_ratios(attempts: list[dict[str, float]]) -> dict[str, float]:
    """Return the lowest ratio of each benchmark over the attempts."""
    best: dict[str, float] = {}
    for ratios in attempts:
        for name, ratio in ratios.items():
            best[name] = min(ratio, best.get(name, ratio))
    return dict(sorted(best.items()))


def load_baseline(path: Path) -> dict[str, float]:
    """Return the ratio of each benchmark in the baseline at ``path``; fail when it has none."""
    document = json.loads(path.read_text(encoding="utf-8"))
    try:
        recorded = {str(name): float(value) for name, value in document["benchmarks"].items()}
    except (AttributeError, KeyError, TypeError, ValueError):
        recorded = {}
    if not recorded:
        raise BenchmarkGateError(f"the baseline {path} holds no benchmark")
    return recorded


def compare(
    baseline: dict[str, float], attempts: list[dict[str, float]], limit: float
) -> tuple[list[str], list[str]]:
    """Compare every attempt with the baseline; return the report lines and the failures."""
    best = best_ratios(attempts)
    lines: list[str] = []
    failures: list[str] = []
    for name in sorted(baseline.keys() | best.keys()):
        if name not in best or any(name not in ratios for ratios in attempts):
            failures.append(f"{name}: in the baseline but not measured in every attempt")
            continue
        if name not in baseline:
            failures.append(f"{name}: measured but not in the baseline (refresh the baseline)")
            continue
        changes = [ratios[name] / baseline[name] - 1 for ratios in attempts]
        change = min(changes)
        shown = ", ".join(f"{ratios[name]:.4f}" for ratios in attempts)
        verdict = "slower" if change > limit else "ok"
        lines.append(f"  {name}: {shown} vs {baseline[name]:.4f} (best {change:+.1%}) {verdict}")
        if change > limit:
            failures.append(f"{name}: {change:+.1%} exceeds {limit:.0%} in every attempt")
    return lines, failures


def update(path: Path, attempts: list[dict[str, float]]) -> str:
    """Write the lowest ratios as the baseline at ``path``; return the verdict line."""
    measured = best_ratios(attempts)
    if not measured:
        raise BenchmarkGateError("no benchmark besides the calibration was measured")
    document = {
        "statistic": "min / min(calibration)",
        "refresh": "scripts/verify.sh benchmark --update-baseline",
        "benchmarks": measured,
    }
    try:
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        raise BenchmarkGateError(f"cannot write the baseline {path}: {error.strerror}") from error
    return f"benchmark: baseline updated with {len(measured)} benchmark(s)"


def main(argv: list[str], baseline_path: Path = BASELINE) -> int:
    """Compare the results with the baseline, or replace the baseline."""
    refresh = "--update" in argv
    paths = [Path(arg) for arg in argv if arg != "--update"]
    if not paths:
        print(__doc__)
        return 2
    try:
        attempts = [attempt_ratios(path) for path in paths]
        if refresh:
            print(update(baseline_path, attempts))
            return 0
        baseline = load_baseline(baseline_path)
    except (BenchmarkGateError, OSError) as error:
        print(f"benchmark: FAIL: {error}")
        return 1
    limit = threshold()
    lines, failures = compare(baseline, attempts, limit)
    print("\n".join(lines))
    if failures:
        print(f"benchmark: FAIL: {'; '.join(failures)}")
        return 1
    print(f"benchmark: PASS: {len(baseline)} benchmark(s) within {limit:.0%} of the baseline")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
