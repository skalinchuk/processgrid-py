"""Benchmark gate: fail when a benchmark is slower than its baseline by more than the threshold.

Usage:

* ``benchmark_gate.py RESULT.json [RESULT.json ...]`` compares the JSON files written by
  ``pytest --benchmark-json``, one file per attempt, with the baseline;
* ``benchmark_gate.py --import RUN_ID RESULT.json [RESULT.json ...]`` replaces the baseline with
  the results of the hosted nightly run ``RUN_ID`` (the files of its ``benchmark-results``
  artefact, downloaded), and records the run as the baseline's source. It measures nothing.

The statistic is robust to a shared, noisy machine:

* within one attempt (one result file), each benchmark's time is the minimum over its rounds
  (noise only ever adds time, so the minimum is the closest to the true cost), divided by the
  time of the ``calibration`` benchmark of the same attempt, so the baseline compares like with
  like on a faster or slower machine;
* a benchmark fails only when its ratio exceeds the baseline by more than the threshold in every
  attempt given: one attempt within the threshold is enough. Times of different attempts are never
  combined into one ratio.

The baseline is ``benchmarks/baseline.json``; the threshold is ``benchmark-max-regression`` in
``[tool.quality-gates]`` of ``pyproject.toml``. An import writes the lowest ratio of each
benchmark over the files as the new baseline. A baseline is never measured on a local machine:
the nightly run measures on the machine the gate compares against.

A benchmark and the baseline need not name the same benchmarks:

* a benchmark that the baseline does not name yet is measured and reported as "no baseline yet",
  and does not fail: its baseline comes with the next import from a nightly run;
* a benchmark that the baseline names and that was not measured in every attempt fails, until it
  is measured again or removed from the baseline with the change that removes it.

The baseline may name no benchmark at all (before the first import); every attempt must still
measure at least one benchmark besides the calibration.
"""

import json
import re
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BASELINE = ROOT / "benchmarks" / "baseline.json"
CALIBRATION = "test_calibration"
RUN_ID = re.compile(r"^[1-9][0-9]*$")


class BenchmarkGateError(Exception):
    """The results or the baseline cannot be used."""


def threshold() -> float:
    """Return the largest allowed relative slowdown, such as 0.05 for 5 %."""
    with (ROOT / "pyproject.toml").open("rb") as stream:
        gates = tomllib.load(stream)["tool"]["quality-gates"]
    return float(gates["benchmark-max-regression"])


def attempt_ratios(path: Path) -> dict[str, float]:
    """Return each benchmark's time relative to the calibration of the same attempt."""
    text = path.read_text(encoding="utf-8")
    try:
        report = json.loads(text)
        times = {str(entry["name"]): float(entry["stats"]["min"]) for entry in report["benchmarks"]}
    except (KeyError, TypeError, ValueError) as error:
        raise BenchmarkGateError(f"{path} is not a benchmark result: {error!r}") from error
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
    """Return the ratio of each benchmark in the baseline at ``path``, which may name none.

    Fails when the file is not an object whose ``benchmarks`` is an object of numbers.
    """
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        recorded = {str(name): float(value) for name, value in document["benchmarks"].items()}
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        raise BenchmarkGateError(
            f"the baseline {path} is not an object of benchmarks: {error!r}"
        ) from error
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
            failures.append(
                f"{name}: in the baseline but not measured in every attempt"
                " (remove it from the baseline with the change that removes it)"
            )
            continue
        shown = ", ".join(f"{ratios[name]:.4f}" for ratios in attempts)
        if name not in baseline:
            lines.append(f"  {name}: {shown}, no baseline yet")
            continue
        changes = [ratios[name] / baseline[name] - 1 for ratios in attempts]
        change = min(changes)
        verdict = "slower" if change > limit else "ok"
        lines.append(f"  {name}: {shown} vs {baseline[name]:.4f} (best {change:+.1%}) {verdict}")
        if change > limit:
            failures.append(f"{name}: {change:+.1%} exceeds {limit:.0%} in every attempt")
    return lines, failures


def import_baseline(path: Path, run: str, files: list[Path]) -> str:
    """Write the results of the nightly run ``run`` as the baseline at ``path``.

    Return the verdict line. Fails, writing nothing, on a run id that is not one, on no file, on
    a file that cannot be read or is not a benchmark result, and on a file that holds only the
    calibration.
    """
    if not RUN_ID.match(run):
        raise BenchmarkGateError(
            f"a nightly run id expected (the number of the workflow run), not {run!r}"
        )
    if not files:
        raise BenchmarkGateError(f"no result file given for nightly run {run}")
    measured = best_ratios([attempt_ratios(file) for file in files])
    document = {
        "statistic": "min / min(calibration)",
        "source": {"nightly-run": run, "files": [file.name for file in files]},
        "refresh": "scripts/verify.sh benchmark --import-baseline <run-id> <result.json>...",
        "benchmarks": measured,
    }
    try:
        path.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
    except OSError as error:
        raise BenchmarkGateError(f"cannot write the baseline {path}: {error.strerror}") from error
    return (
        f"benchmark: baseline imported from nightly run {run}: {len(files)} file(s), "
        f"{len(measured)} benchmark(s)"
    )


def main(argv: list[str], baseline_path: Path = BASELINE) -> int:
    """Compare the results with the baseline, or import a new baseline."""
    if not argv:
        print(__doc__)
        return 2
    try:
        if argv[0] == "--import":
            run = argv[1] if len(argv) > 1 else ""
            print(import_baseline(baseline_path, run, [Path(arg) for arg in argv[2:]]))
            return 0
        if argv[0].startswith("-"):
            raise BenchmarkGateError(f"unknown option {argv[0]}; see --import")
        attempts = [attempt_ratios(Path(arg)) for arg in argv]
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
    measured = best_ratios(attempts)
    new = sorted(measured.keys() - baseline.keys())
    print(
        f"benchmark: PASS: {len(measured)} benchmark(s) measured, {len(measured) - len(new)}"
        f" within {limit:.0%} of the baseline, {len(new)} with no baseline yet"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
