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
    passed, line = gate("core", totals(17, 15, 4, 4), 90, 90)
    assert not passed
    assert line.startswith("coverage: FAIL: Required test coverage of the core not reached:")
    assert "lines 88.2 % < 90 %" in line


def test_covered_lines_do_not_make_up_for_uncovered_branches() -> None:
    passed, line = gate("core", totals(100, 100, 10, 8), 90, 90)
    assert not passed
    assert "branches 80.0 % < 90 %" in line


def test_the_minimums_themselves_pass() -> None:
    passed, line = gate("core", totals(20, 18, 10, 9), 90, 90)
    assert passed
    assert line.startswith("coverage: PASS: core: lines 90.0 % (18/20)")


def test_code_without_branches_is_judged_by_its_lines() -> None:
    assert gate("core", totals(10, 10, 0, 0), 90, 90)[0]


def test_a_report_without_lines_fails() -> None:
    assert gate("core", totals(0, 0, 0, 0), 90, 90) == (
        False,
        "coverage: FAIL: no line of the core was measured",
    )


CORE = "src/processgrid/core/a.py"
CLI = "src/processgrid/cli/main.py"
PARTS_NAMED = ["runtime", "adapters", "ports", "authoring", "engine", "blocking engine"]


OTHERS = {
    "runtime": "src/processgrid/runtime/deployment.py",
    "adapters": "src/processgrid/adapters/memory/store.py",
    "ports": "src/processgrid/ports/models.py",
    "authoring": "src/processgrid/authoring/decorator.py",
    "engine": "src/processgrid/engine.py",
    "sync": "src/processgrid/sync.py",
}
"""A file of each part beside the core and the command line, fully covered unless given."""


def judge(tmp_path: Path, **files: dict[str, int]) -> int:
    """Return the exit code for a report of ``files``: ``core``, ``cli``, ``other`` and ``OTHERS``.

    A part of ``OTHERS`` that is not given is fully covered.
    """
    names = {"core": CORE, "cli": CLI, "other": "src/processgrid/_spec/b.py", **OTHERS}
    full = totals(10, 10, 2, 2)
    given = {**dict.fromkeys(OTHERS, full), **files}
    report = tmp_path / "coverage.json"
    summaries = {names[key]: {"summary": counts} for key, counts in given.items()}
    report.write_text(json.dumps({"files": summaries}), encoding="utf-8")
    return main([str(report)])


@pytest.mark.parametrize(("covered", "code"), [(15, 1), (17, 0)])
def test_main_reads_the_report_written_by_pytest_cov(
    tmp_path: Path, covered: int, code: int
) -> None:
    assert judge(tmp_path, core=totals(17, covered, 4, 4), cli=totals(5, 5, 2, 2)) == code


def test_one_part_does_not_make_up_for_the_other(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    # Together 999 of 1,100 lines are covered (90.8 %); the core has 89.9 %.
    assert judge(tmp_path, core=totals(1000, 899, 0, 0), cli=totals(100, 100, 0, 0)) == 1
    printed = capsys.readouterr().out
    assert "coverage of the core not reached: lines 89.9 % < 90 %" in printed
    assert "coverage: PASS: command line: lines 100.0 % (100/100)" in printed
    assert judge(tmp_path, core=totals(1000, 1000, 0, 0), cli=totals(100, 89, 0, 0)) == 1
    assert "coverage of the command line not reached: lines 89.0 %" in capsys.readouterr().out


def test_branches_of_one_part_do_not_make_up_for_the_other(tmp_path: Path) -> None:
    assert judge(tmp_path, core=totals(10, 10, 100, 89), cli=totals(10, 10, 100, 100)) == 1


def test_a_part_that_was_not_measured_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert judge(tmp_path, core=totals(10, 10, 0, 0)) == 1
    assert "no line of the command line was measured" in capsys.readouterr().out


def test_a_measured_file_of_no_part_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    full = totals(10, 10, 0, 0)
    assert judge(tmp_path, core=full, cli=full, other=full) == 1
    assert "measured but not gated: src/processgrid/_spec/b.py" in capsys.readouterr().out


@pytest.mark.parametrize(("part", "name"), [*zip(OTHERS, PARTS_NAMED, strict=True)])
def test_every_part_is_gated_on_its_own(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], part: str, name: str
) -> None:
    full = totals(10, 10, 0, 0)
    assert judge(tmp_path, core=full, cli=full) == 0
    assert f"coverage: PASS: {name}: lines 100.0 %" in capsys.readouterr().out
    assert judge(tmp_path, core=full, cli=full, **{part: totals(100, 89, 0, 0)}) == 1
    assert f"coverage of the {name} not reached: lines 89.0 %" in capsys.readouterr().out
