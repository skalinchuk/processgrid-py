"""`scripts/verify.sh benchmark` measures and compares; a baseline is only ever imported.

The baseline comes from the results of a hosted nightly run, never from a local measurement:
``scripts/verify.sh benchmark --import-baseline <run-id> <result.json>...``.
"""

import json
import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "benchmarks" / "baseline.json"
RUN = "12345678901"


def benchmark(*arguments: str, attempts: str = "1") -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["scripts/verify.sh", "benchmark", *arguments],
        cwd=ROOT,
        env={**os.environ, "BENCHMARK_ATTEMPTS": attempts},
        capture_output=True,
        text=True,
        check=False,
    )


def nightly_result(directory: Path) -> str:
    """Write the result file of one attempt, as the nightly run uploads it."""
    path = directory / "benchmark-1.json"
    report = {
        "benchmarks": [
            {"name": "test_calibration", "stats": {"min": 1.0}},
            {"name": "test_cel_evaluation", "stats": {"min": 1.9}},
        ]
    }
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)


@pytest.mark.parametrize("attempts", ["0", "-1", "two"])
def test_a_run_without_a_valid_attempt_count_fails(attempts: str) -> None:
    before = BASELINE.read_bytes()
    run = benchmark(attempts=attempts)
    assert run.returncode == 1
    lines = run.stdout.strip().splitlines()
    assert lines[0] == f"BENCHMARK_ATTEMPTS='{attempts}': a positive whole number expected"
    assert lines[-1] == "benchmark: FAIL"
    assert BASELINE.read_bytes() == before


def test_an_import_writes_the_baseline_from_the_results_alone() -> None:
    # The results may be downloaded into reports/, where a measurement writes its own: the
    # import measures nothing, so it neither needs an attempt count nor clears reports/.
    reports = ROOT / "reports"
    reports.mkdir(exist_ok=True)
    downloaded = reports / "benchmark-import-test"
    downloaded.mkdir(exist_ok=True)
    before = BASELINE.read_bytes()
    try:
        run = benchmark("--import-baseline", RUN, nightly_result(downloaded), attempts="none")
        document = json.loads(BASELINE.read_text(encoding="utf-8"))
        kept = (downloaded / "benchmark-1.json").is_file()
    finally:
        BASELINE.write_bytes(before)
        (downloaded / "benchmark-1.json").unlink(missing_ok=True)
        downloaded.rmdir()
    assert run.returncode == 0, run.stdout
    lines = run.stdout.strip().splitlines()
    assert lines == [
        f"benchmark: baseline imported from nightly run {RUN}: 1 file(s), 1 benchmark(s)",
        "benchmark: PASS",
    ]
    assert document["benchmarks"] == {"test_cel_evaluation": 1.9}
    assert document["source"]["nightly-run"] == RUN
    assert kept


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        (["--import-baseline"], "a nightly run id expected"),
        (["--import-baseline", RUN], "no result file given"),
        (["--update-baseline"], "unknown argument '--update-baseline'"),
    ],
)
def test_an_incomplete_import_fails(arguments: list[str], reason: str) -> None:
    before = BASELINE.read_bytes()
    run = benchmark(*arguments)
    assert run.returncode == 1
    lines = run.stdout.strip().splitlines()
    assert reason in lines[-2]
    assert lines[-1] == "benchmark: FAIL"
    assert BASELINE.read_bytes() == before


@pytest.mark.skipif(os.geteuid() == 0, reason="the superuser can write a read-only file")
def test_an_import_that_cannot_write_the_baseline_fails(tmp_path: Path) -> None:
    before = BASELINE.read_bytes()
    mode = BASELINE.stat().st_mode
    BASELINE.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        run = benchmark("--import-baseline", RUN, nightly_result(tmp_path))
    finally:
        BASELINE.chmod(mode)
    assert run.returncode == 1
    lines = run.stdout.strip().splitlines()
    assert lines[-2].startswith("benchmark: FAIL: cannot write the baseline")
    assert lines[-1] == "benchmark: FAIL"
    assert BASELINE.read_bytes() == before
