"""Patterns that take exponential time with backtracking take linear time here.

A nested quantifier such as ``^(a+)+$`` makes a backtracking matcher try every way of splitting a
text that almost matches, which doubles with each character. A manifest or an expression reaches
the matcher of patterns through validation and through evaluation, so both are timed, against
texts of 10 000 characters.
"""

import json
import time
from collections.abc import Callable

import pytest

from processgrid import checking
from processgrid.core._json import JsonObject
from processgrid.core.schema.regex import compile_portable

LENGTH = 10_000

SLOW_WITH_BACKTRACKING = [
    ("^(a+)+$", "a" * LENGTH + "!"),
    ("^(a|a)*$", "a" * LENGTH + "!"),
    ("^(a*)*b$", "a" * LENGTH),
    ("(x+x+)+y", "x" * LENGTH),
]
"""Patterns and texts that a backtracking matcher takes exponential time on; none matches."""

BUDGET = 1.0
"""The seconds that one validation or one evaluation may take."""


def _package(pattern: str, label: str) -> JsonObject:
    """The files of a package whose agent takes a ``label`` with ``pattern``, and a case with it."""
    agent: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Agent",
        "metadata": {"name": "reviewer", "version": "1.0.0"},
        "spec": {
            "description": "Reviews a label.",
            "model": {"connection": "model"},
            "instructions": "Review the label.",
            "input": {
                "type": "object",
                "properties": {"label": {"type": "string", "pattern": pattern}},
                "required": ["label"],
                "additionalProperties": False,
            },
            "output": {"type": "string"},
            "policy": {"maxTurns": 1},
        },
    }
    skill: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Skill",
        "metadata": {"name": "exact", "version": "1.0.0"},
        "spec": {
            "description": "Scores 1.",
            "input": {
                "type": "object",
                "properties": {"case": {}, "observation": {}},
                "required": ["case", "observation"],
                "additionalProperties": True,
            },
            "output": {
                "type": "object",
                "properties": {"score": {"type": "number", "minimum": 0, "maximum": 1}},
                "required": ["score"],
                "additionalProperties": False,
            },
            "effects": [],
            "implementation": {
                "kind": "code",
                "runtime": "python",
                "function": "score",
                "source": {"file": "../src/scores.py"},
            },
        },
    }
    suite: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "EvalSuite",
        "metadata": {"name": "labels", "description": "Labels."},
        "spec": {
            "target": {"kind": "agent", "uses": "reviewer@^1"},
            "dataset": {"file": "labels.jsonl"},
            "metrics": {"exact": {"class": "deterministic", "uses": "exact@^1", "threshold": 1}},
        },
    }
    connection: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Connection",
        "metadata": {"name": "model"},
        "spec": {
            "type": "model-provider",
            "configuration": {"provider": "example", "model": "small"},
            "secrets": {"credentials": {"secret": "model/key"}},
        },
    }
    package: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Package",
        "metadata": {"name": "labels", "version": "1.0.0"},
        "spec": {"manifests": ["agents", "connections", "evals", "skills"]},
    }
    case: JsonObject = {"id": "long", "input": {"label": label}, "expected": "x"}
    # JSON is YAML: every manifest is written as JSON.
    return {
        "processgrid.yaml": json.dumps(package),
        "agents/reviewer.yaml": json.dumps(agent),
        "connections/model.yaml": json.dumps(connection),
        "skills/exact.yaml": json.dumps(skill),
        "src/scores.py": "def score(case, observation):\n    return {'score': 1}\n",
        "evals/labels.yaml": json.dumps(suite),
        "evals/labels.jsonl": json.dumps(case) + "\n",
    }


def _timed[T](run: Callable[[], T]) -> tuple[T, float]:
    started = time.perf_counter()
    result = run()
    return result, time.perf_counter() - started


@pytest.mark.parametrize(("pattern", "text"), SLOW_WITH_BACKTRACKING)
def test_validation_takes_linear_time(pattern: str, text: str) -> None:
    world: JsonObject = {"manifests": {}, "files": _package(pattern, text)}
    result, seconds = _timed(lambda: checking.validate(world))
    print(f"validate {pattern!r} against {len(text)} characters: {seconds:.3f} s")
    # The case does not match the pattern, and that is what validation finds: the only finding.
    assert result["outcome"] == "invalid"
    findings = result["diagnostics"]
    assert isinstance(findings, list)
    assert [finding["code"] for finding in findings if isinstance(finding, dict)] == ["PGV110"]
    assert seconds < BUDGET


@pytest.mark.parametrize(("pattern", "text"), SLOW_WITH_BACKTRACKING)
def test_evaluation_takes_linear_time(pattern: str, text: str) -> None:
    given: JsonObject = {
        "language": "cel",
        "expression": f"text.matches({json.dumps(pattern)})",
        "form": "expression",
        "variables": {"text": {"type": {"type": "string"}, "value": text}},
    }
    result, seconds = _timed(lambda: checking.evaluate(given))
    print(f"evaluate {pattern!r} against {len(text)} characters: {seconds:.3f} s")
    assert result == {"outcome": "value", "value": False, "type": {"type": "boolean"}}
    assert seconds < BUDGET


def test_the_package_is_valid_with_a_text_that_matches() -> None:
    # The negative of the timed cases: the same package, with a label the pattern accepts.
    world: JsonObject = {"manifests": {}, "files": _package("^(a+)+$", "a" * LENGTH)}
    result = checking.validate(world)
    assert result == {"outcome": "valid", "diagnostics": []}
    assert compile_portable("(x+x+)+y").search("x" * LENGTH + "y")
