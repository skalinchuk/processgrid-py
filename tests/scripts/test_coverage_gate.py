"""The coverage gate holds lines and branches to their own minimums."""

import json
from pathlib import Path

import pytest

from coverage_gate import gate, main, minimums


def totals(lines: int, covered_lines: int, branches: int, covered_branches: int) -> dict[str, int]:
    return {
        "num_statements": lines,
        "covered_lines": covered_lines,
        "num_branches": branches,
        "covered_branches": covered_branches,
    }


def test_the_project_requires_90_percent_of_lines_and_of_branches() -> None:
    assert minimums() == (90.0, 90.0)


def test_covered_branches_do_not_make_up_for_uncovered_lines() -> None:
    # 15 of 17 lines (88.2 %) and 4 of 4 branches: coverage.py's combined score is 90.5 %.
    passed, line = gate(totals(17, 15, 4, 4), 90, 90)
    assert not passed
    assert line.startswith("coverage: FAIL: Required test coverage of the core not reached:")
    assert "lines 88.2 % < 90 %" in line


def test_covered_lines_do_not_make_up_for_uncovered_branches() -> None:
    passed, line = gate(totals(100, 100, 10, 8), 90, 90)
    assert not passed
    assert "branches 80.0 % < 90 %" in line


def test_the_minimums_themselves_pass() -> None:
    passed, line = gate(totals(20, 18, 10, 9), 90, 90)
    assert passed
    assert line.startswith("coverage: PASS: lines 90.0 % (18/20)")


def test_code_without_branches_is_judged_by_its_lines() -> None:
    assert gate(totals(10, 10, 0, 0), 90, 90)[0]


def test_a_report_without_lines_fails() -> None:
    assert gate(totals(0, 0, 0, 0), 90, 90) == (
        False,
        "coverage: FAIL: no line of the core was measured",
    )


@pytest.mark.parametrize(("covered", "code"), [(15, 1), (17, 0)])
def test_main_reads_the_report_written_by_pytest_cov(
    tmp_path: Path, covered: int, code: int
) -> None:
    report = tmp_path / "coverage.json"
    report.write_text(
        json.dumps({"totals": {**totals(17, covered, 4, 4), "percent_covered": 90.48}}),
        encoding="utf-8",
    )
    assert main([str(report)]) == code
