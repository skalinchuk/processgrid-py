"""The benchmark gate compares each attempt with its own calibration."""

import json
import math
from pathlib import Path

import pytest

from benchmark_gate import CALIBRATION, IMPORT_HINT, NO_BASELINE, REQUIRE, compare, main

NAME = "test_cel_evaluation"


def result(directory: Path, attempt: int, calibration: float, workload: float) -> str:
    """Write the result file of one attempt and return its path."""
    path = directory / f"benchmark-{attempt}.json"
    report = {
        "benchmarks": [
            {"name": CALIBRATION, "stats": {"min": calibration}},
            {"name": NAME, "stats": {"min": workload}},
        ]
    }
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)


@pytest.fixture
def baseline(tmp_path: Path) -> Path:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"benchmarks": {NAME: 1.915}}), encoding="utf-8")
    return path


def test_a_healthy_retry_passes_after_a_slow_first_attempt(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Attempt 1 is 14.9 % slower; attempts 2 and 3 are at 1.9, within 5 %. Mixing the best
    # calibration of one attempt with the best workload of another would give 2.2 and fail.
    files = [
        result(tmp_path, 1, 1.0, 2.2),
        result(tmp_path, 2, 2.0, 3.8),
        result(tmp_path, 3, 2.0, 3.8),
    ]
    assert main(files, baseline) == 0
    assert (
        capsys.readouterr()
        .out.strip()
        .endswith(
            "benchmark: PASS: 1 benchmark(s) measured, 1 within 5% of the baseline,"
            " 0 with no baseline yet"
        )
    )


def test_a_slowdown_in_every_attempt_fails(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    files = [
        result(tmp_path, 1, 1.0, 2.2),
        result(tmp_path, 2, 2.0, 4.4),
        result(tmp_path, 3, 2.0, 4.2),
    ]
    assert main(files, baseline) == 1
    assert (
        capsys.readouterr()
        .out.strip()
        .endswith(f"benchmark: FAIL: {NAME}: +9.7% exceeds 5% in every attempt")
    )


def test_one_attempt_within_the_threshold_passes(tmp_path: Path, baseline: Path) -> None:
    assert main([result(tmp_path, 1, 1.0, 2.0)], baseline) == 0
    assert main([result(tmp_path, 1, 1.0, 2.02)], baseline) == 1


def test_an_attempt_without_calibration_fails(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "benchmark-1.json"
    path.write_text(
        json.dumps({"benchmarks": [{"name": NAME, "stats": {"min": 1.0}}]}), encoding="utf-8"
    )
    assert main([str(path)], baseline) == 1
    assert f"no usable {CALIBRATION} result" in capsys.readouterr().out


RUN = "12345678901"


def test_import_records_the_lowest_ratio_of_each_attempt_and_the_run(tmp_path: Path) -> None:
    target = tmp_path / "baseline.json"
    files = [result(tmp_path, 1, 1.0, 2.2), result(tmp_path, 2, 2.0, 3.8)]
    assert main(["--import", RUN, *files], target) == 0
    document = json.loads(target.read_text(encoding="utf-8"))
    assert document["benchmarks"] == {NAME: 1.9}
    assert document["source"] == {
        "nightly-run": RUN,
        "files": ["benchmark-1.json", "benchmark-2.json"],
    }


def test_import_measures_nothing_and_prints_what_it_imported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "baseline.json"
    assert main(["--import", RUN, result(tmp_path, 1, 1.0, 2.0)], target) == 0
    assert capsys.readouterr().out.strip() == (
        f"benchmark: baseline imported from nightly run {RUN}: 1 file(s), 1 benchmark(s)"
    )


def test_import_fails_when_the_baseline_cannot_be_written(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "missing" / "baseline.json"
    assert main(["--import", RUN, result(tmp_path, 1, 1.0, 2.0)], target) == 1
    assert "benchmark: FAIL: cannot write the baseline" in capsys.readouterr().out
    assert not target.exists()


def test_import_fails_without_a_benchmark(tmp_path: Path) -> None:
    path = tmp_path / "benchmark-1.json"
    path.write_text(
        json.dumps({"benchmarks": [{"name": CALIBRATION, "stats": {"min": 1.0}}]}),
        encoding="utf-8",
    )
    target = tmp_path / "baseline.json"
    assert main(["--import", RUN, str(path)], target) == 1
    assert not target.exists()


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        (["--import"], "a nightly run id expected"),
        (["--import", "benchmark-1.json"], "a nightly run id expected"),
        (["--import", "-3", "benchmark-1.json"], "a nightly run id expected"),
        (["--import", RUN], "no result file given"),
        (["--import", RUN, "absent.json"], "absent.json"),
        (["--import", RUN, "empty.json"], "empty.json is not a benchmark result"),
        (["--import", RUN, "list.json"], "list.json is not a benchmark result"),
        (["--update", "benchmark-1.json"], "unknown option --update"),
    ],
)
def test_import_rejects_an_incomplete_request(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    reason: str,
) -> None:
    monkeypatch.chdir(tmp_path)
    result(tmp_path, 1, 1.0, 2.0)
    (tmp_path / "empty.json").write_text("", encoding="utf-8")
    (tmp_path / "list.json").write_text("[]", encoding="utf-8")
    target = tmp_path / "baseline.json"
    assert main(arguments, target) == 1
    out = capsys.readouterr().out.strip()
    assert out.startswith("benchmark: FAIL:")
    assert reason in out
    assert not target.exists()


def calibration_only(directory: Path) -> str:
    """Write the result file of an attempt that measured only the calibration."""
    path = directory / "benchmark-calibration.json"
    path.write_text(
        json.dumps({"benchmarks": [{"name": CALIBRATION, "stats": {"min": 1.0}}]}),
        encoding="utf-8",
    )
    return str(path)


@pytest.mark.parametrize(
    "document", [{"statistic": "min"}, [], {"benchmarks": []}, {"benchmarks": {NAME: "fast"}}]
)
def test_a_baseline_that_is_not_an_object_of_benchmarks_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], document: object
) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert main([result(tmp_path, 1, 1.0, 2.0)], path) == 1
    out = capsys.readouterr().out.strip()
    assert out.startswith(f"benchmark: FAIL: the baseline {path} is not an object of benchmarks")


def test_a_benchmark_without_a_baseline_is_reported_and_passes(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"benchmarks": {}}), encoding="utf-8")
    assert main([result(tmp_path, 1, 1.0, 2.0)], path) == 0
    out = capsys.readouterr().out.splitlines()
    assert out == [
        f"  {NAME}: 2.0000, no baseline yet",
        f"benchmark: the baseline names no benchmark, so nothing is compared; {IMPORT_HINT}",
        "benchmark: PASS: 1 benchmark(s) measured, 0 within 5% of the baseline,"
        " 1 with no baseline yet",
    ]


def two_benchmarks(directory: Path, workload: float = 2.0) -> str:
    """Write the result file of an attempt that measured two benchmarks besides the calibration."""
    path = directory / "benchmark-two.json"
    report = {
        "benchmarks": [
            {"name": CALIBRATION, "stats": {"min": 1.0}},
            {"name": NAME, "stats": {"min": workload}},
            {"name": "test_new", "stats": {"min": 3.0}},
        ]
    }
    path.write_text(json.dumps(report), encoding="utf-8")
    return str(path)


def test_a_benchmark_without_a_baseline_beside_one_with_is_counted_and_passes(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([two_benchmarks(tmp_path)], baseline) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1:] == [
        "  test_new: 3.0000, no baseline yet",
        "benchmark: 1 benchmark(s) with no baseline yet are not compared",
        "benchmark: PASS: 2 benchmark(s) measured, 1 within 5% of the baseline,"
        " 1 with no baseline yet",
    ]


def test_a_full_baseline_prints_no_note(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([REQUIRE, result(tmp_path, 1, 1.0, 2.0)], baseline) == 0
    out = capsys.readouterr().out.splitlines()
    assert len(out) == 2
    assert out[1].startswith("benchmark: PASS: 1 benchmark(s) measured, 1 within 5%")


def test_a_required_baseline_that_names_nothing_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"benchmarks": {}}), encoding="utf-8")
    assert main([REQUIRE, result(tmp_path, 1, 1.0, 2.0)], path) == NO_BASELINE
    out = capsys.readouterr().out.splitlines()
    assert out == [
        f"  {NAME}: 2.0000, no baseline yet",
        f"benchmark: FAIL: the baseline names no benchmark; {NAME}: no baseline yet; {IMPORT_HINT}",
    ]


def test_a_required_baseline_that_lacks_a_benchmark_fails(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([REQUIRE, two_benchmarks(tmp_path)], baseline) == NO_BASELINE
    out = capsys.readouterr().out.strip()
    assert out.endswith(f"benchmark: FAIL: test_new: no baseline yet; {IMPORT_HINT}")


def test_a_slowdown_beside_a_missing_baseline_is_reported_with_it(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([REQUIRE, two_benchmarks(tmp_path, 2.2)], baseline) == NO_BASELINE
    out = capsys.readouterr().out.strip()
    assert out.endswith(
        f"benchmark: FAIL: {NAME}: +14.9% exceeds 5% in every attempt;"
        f" test_new: no baseline yet; {IMPORT_HINT}"
    )
    # A slowdown alone, with the baseline required, is the ordinary failure.
    assert main([REQUIRE, result(tmp_path, 1, 1.0, 2.2)], baseline) == 1


@pytest.mark.parametrize(
    ("arguments", "reason"),
    [
        ([REQUIRE], "no result file given"),
        ([REQUIRE, REQUIRE], f"unknown option {REQUIRE}; see --import and {REQUIRE}"),
        ([REQUIRE, "--import"], f"unknown option --import; see --import and {REQUIRE}"),
    ],
)
def test_a_required_baseline_needs_results(
    tmp_path: Path,
    baseline: Path,
    capsys: pytest.CaptureFixture[str],
    arguments: list[str],
    reason: str,
) -> None:
    assert main(arguments, baseline) == 1
    assert capsys.readouterr().out.strip() == f"benchmark: FAIL: {reason}"


def test_a_benchmark_of_the_baseline_that_is_gone_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"benchmarks": {NAME: 2.0, "test_gone": 1.0}}), encoding="utf-8")
    assert main([result(tmp_path, 1, 1.0, 2.0)], path) == 1
    out = capsys.readouterr().out.strip()
    assert out.endswith(
        "benchmark: FAIL: test_gone: in the baseline but not measured in every attempt"
        " (remove it from the baseline with the change that removes it)"
    )


def test_a_baseline_that_cannot_be_read_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "baseline.json"
    path.write_text("{", encoding="utf-8")
    assert main([result(tmp_path, 1, 1.0, 2.0)], path) == 1
    assert "is not an object of benchmarks" in capsys.readouterr().out


def test_an_empty_baseline_and_a_calibration_only_attempt_fail(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"benchmarks": {}}), encoding="utf-8")
    assert main([calibration_only(tmp_path)], path) == 1
    assert "benchmark: FAIL:" in capsys.readouterr().out


def test_a_calibration_only_attempt_fails_the_comparison(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    attempt = calibration_only(tmp_path)
    assert main([attempt], baseline) == 1
    out = capsys.readouterr().out.strip()
    assert out.endswith(
        f"benchmark: FAIL: no benchmark besides the calibration was measured in {attempt}"
    )


# --- only positive finite numbers are measurements ----------------------------------------------

NOT_MEASUREMENTS = [-1.0, 0.0, -0.0, math.nan, math.inf, -math.inf]


def test_the_strict_gate_rejects_a_negative_time(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"benchmarks": {NAME: 1}}), encoding="utf-8")
    assert main([REQUIRE, result(tmp_path, 1, 1, -1)], path) == 1
    out = capsys.readouterr().out.strip()
    assert out == (
        f"benchmark: FAIL: {NAME} in {tmp_path / 'benchmark-1.json'}:"
        " the time -1.0 is not a positive finite number"
    )


@pytest.mark.parametrize("workload", NOT_MEASUREMENTS)
@pytest.mark.parametrize("strict", [False, True])
def test_a_time_that_is_not_a_measurement_fails(
    tmp_path: Path,
    baseline: Path,
    capsys: pytest.CaptureFixture[str],
    workload: float,
    strict: bool,
) -> None:
    arguments = [REQUIRE] if strict else []
    assert main([*arguments, result(tmp_path, 1, 1.0, workload)], baseline) == 1
    out = capsys.readouterr().out.strip()
    assert out.startswith(f"benchmark: FAIL: {NAME} in ")
    assert out.endswith("is not a positive finite number")


@pytest.mark.parametrize("calibration", NOT_MEASUREMENTS)
def test_a_calibration_that_is_not_a_measurement_fails(
    tmp_path: Path, baseline: Path, capsys: pytest.CaptureFixture[str], calibration: float
) -> None:
    assert main([REQUIRE, result(tmp_path, 1, calibration, 1.0)], baseline) == 1
    assert capsys.readouterr().out.startswith(f"benchmark: FAIL: no usable {CALIBRATION} result")


@pytest.mark.parametrize(("calibration", "workload"), [(1e-300, 1e300), (1e300, 1e-300)])
def test_a_ratio_that_is_not_a_measurement_fails(
    tmp_path: Path,
    baseline: Path,
    capsys: pytest.CaptureFixture[str],
    calibration: float,
    workload: float,
) -> None:
    # Each time is a positive finite number; their ratio overflows, or underflows to zero.
    assert main([result(tmp_path, 1, calibration, workload)], baseline) == 1
    out = capsys.readouterr().out.strip()
    assert out.startswith(f"benchmark: FAIL: {NAME} in ")
    assert f"the ratio {workload} / {calibration} is not a positive finite number" in out


@pytest.mark.parametrize("workload", NOT_MEASUREMENTS)
def test_an_import_of_a_time_that_is_not_a_measurement_writes_nothing(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], workload: float
) -> None:
    target = tmp_path / "baseline.json"
    assert main(["--import", RUN, result(tmp_path, 1, 1.0, workload)], target) == 1
    assert "is not a positive finite number" in capsys.readouterr().out
    assert not target.exists()


@pytest.mark.parametrize("recorded", NOT_MEASUREMENTS)
@pytest.mark.parametrize("strict", [False, True])
def test_a_baseline_ratio_that_is_not_a_measurement_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], recorded: float, strict: bool
) -> None:
    path = tmp_path / "baseline.json"
    path.write_text(json.dumps({"benchmarks": {NAME: recorded}}), encoding="utf-8")
    arguments = [REQUIRE] if strict else []
    assert main([*arguments, result(tmp_path, 1, 1.0, 2.0)], path) == 1
    assert capsys.readouterr().out.strip() == (
        f"benchmark: FAIL: the baseline {path} has ratios that are not positive finite numbers:"
        f" {NAME}: {recorded}"
    )


@pytest.mark.parametrize("ratio", NOT_MEASUREMENTS)
@pytest.mark.parametrize("where", ["attempt", "baseline"])
def test_the_comparison_fails_on_a_ratio_that_is_not_a_measurement(
    ratio: float, where: str
) -> None:
    attempt = {NAME: ratio if where == "attempt" else 1.0}
    recorded = {NAME: ratio if where == "baseline" else 1.0}
    lines, failures, missing = compare(recorded, [attempt], 0.05, require=True)
    assert lines == []
    assert failures == [f"{NAME}: the ratios {ratio} are not positive finite numbers"]
    assert missing == []
