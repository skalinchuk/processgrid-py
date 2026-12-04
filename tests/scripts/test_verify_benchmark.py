"""A baseline refresh by `scripts/verify.sh benchmark` passes only when it writes the baseline."""

import os
import stat
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
BASELINE = ROOT / "benchmarks" / "baseline.json"


def refresh(attempts: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["scripts/verify.sh", "benchmark", "--update-baseline"],
        cwd=ROOT,
        env={**os.environ, "BENCHMARK_ATTEMPTS": attempts},
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize("attempts", ["0", "-1", "two"])
def test_a_refresh_without_a_valid_attempt_count_fails(attempts: str) -> None:
    before = BASELINE.read_bytes()
    run = refresh(attempts)
    assert run.returncode == 1
    lines = run.stdout.strip().splitlines()
    assert lines[0] == f"BENCHMARK_ATTEMPTS='{attempts}': a positive whole number expected"
    assert lines[-1] == "benchmark: FAIL"
    assert BASELINE.read_bytes() == before


@pytest.mark.skipif(os.geteuid() == 0, reason="the superuser can write a read-only file")
def test_a_refresh_that_cannot_write_the_baseline_fails() -> None:
    before = BASELINE.read_bytes()
    mode = BASELINE.stat().st_mode
    BASELINE.chmod(mode & ~(stat.S_IWUSR | stat.S_IWGRP | stat.S_IWOTH))
    try:
        run = refresh("1")
    finally:
        BASELINE.chmod(mode)
    assert run.returncode == 1
    lines = run.stdout.strip().splitlines()
    assert lines[-2].startswith("benchmark: FAIL: cannot write the baseline")
    assert lines[-1] == "benchmark: FAIL"
    assert BASELINE.read_bytes() == before
