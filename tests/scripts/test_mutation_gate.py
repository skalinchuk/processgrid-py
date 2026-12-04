"""The mutation gate counts only killed mutants as caught."""

import json
from pathlib import Path

import pytest

from mutation_gate import evaluate, main, minimum_score


def stats(**counts: int) -> dict[str, int]:
    base = {
        "killed": 0,
        "survived": 0,
        "total": 0,
        "no_tests": 0,
        "skipped": 0,
        "suspicious": 0,
        "timeout": 0,
        "check_was_interrupted_by_user": 0,
        "segfault": 0,
    }
    return {**base, **counts}


def test_the_project_requires_every_mutant_killed() -> None:
    assert minimum_score() == 100.0


def test_a_timed_out_mutant_is_not_caught() -> None:
    passed, score, line = evaluate(stats(total=1, timeout=1), 100)
    assert not passed
    assert score == 0.0
    assert line == "mutation: FAIL: score 0.0 % (0/1 mutants killed), minimum 100 %; 1 timeout"


def test_a_timeout_fails_even_below_a_lower_threshold() -> None:
    passed, _, line = evaluate(stats(total=10, killed=9, timeout=1), 50)
    assert not passed
    assert line.endswith("; 1 timeout")


def test_every_mutant_killed_passes() -> None:
    assert evaluate(stats(total=3, killed=3), 100) == (
        True,
        100.0,
        "mutation: PASS: score 100.0 % (3/3 mutants killed), minimum 100 %",
    )


def test_a_surviving_mutant_fails() -> None:
    passed, _, line = evaluate(stats(total=2, killed=1, survived=1), 100)
    assert not passed
    assert line.endswith("; 1 survived")


@pytest.mark.parametrize("counts", [stats(), stats(total=2, skipped=2)])
def test_no_tested_mutant_fails(counts: dict[str, int]) -> None:
    assert evaluate(counts, 100) == (False, 0.0, "mutation: FAIL: no mutant was tested")


@pytest.mark.parametrize("kind", ["no_tests", "suspicious", "segfault"])
def test_other_unkilled_outcomes_fail(kind: str) -> None:
    assert not evaluate(stats(total=5, killed=4, **{kind: 1}), 50)[0]


def test_main_writes_the_score_and_fails_on_a_timeout(tmp_path: Path) -> None:
    source, target = tmp_path / "stats.json", tmp_path / "score.json"
    source.write_text(json.dumps(stats(total=1, timeout=1)), encoding="utf-8")
    assert main([str(source), str(target)]) == 1
    record = json.loads(target.read_text(encoding="utf-8"))
    assert (record["score"], record["timeout"]) == (0.0, 1)
