"""Tests of ``result.py``: ``python3 -m unittest discover -s conformance``.

``testdata/result.schema.json`` is a copy of the specification's result schema, so that
the validator is tested against the schema it has to apply. The check itself always
reads the schema from the verified specification archive, never this copy.
"""

from __future__ import annotations

import contextlib
import copy
import io
import json
import shutil
import tempfile
import unittest
from pathlib import Path

import result

HERE = Path(__file__).resolve().parent
SCHEMA = json.loads((HERE / "testdata" / "result.schema.json").read_text("utf-8"))
SUITE = ("empty-flow", "one-step")
VALID: dict[str, object] = {
    "formatVersion": 1,
    "engine": {"name": "processgrid", "version": "0.1.0"},
    "specVersion": "0.1.0",
    "cases": [{"id": case, "outcome": "pass"} for case in SUITE],
    "totals": {"cases": 2, "pass": 2, "fail": 0, "skip": 0, "error": 0},
}


def changed(path: str, value: object) -> dict[str, object]:
    """Return a copy of the valid result with the value at a dotted path replaced."""
    data = copy.deepcopy(VALID)
    node: object = data
    *parents, last = path.split(".")
    for part in parents:
        node = node[int(part)] if isinstance(node, list) else node[part]  # type: ignore[index]
    if isinstance(node, list):
        node[int(last)] = value
    else:
        node[last] = value  # type: ignore[index]
    return data


class ValidatorOnTheResultSchema(unittest.TestCase):
    """The validator applies every constraint of the result schema."""

    def errors(self, data: object) -> list[str]:
        """Validate ``data`` against the result schema."""
        return result.Validator(SCHEMA).errors(data, SCHEMA)

    def test_a_valid_result_has_no_error(self) -> None:
        self.assertEqual(self.errors(VALID), [])
        failed = changed(
            "cases.0", {"id": "empty-flow", "outcome": "fail", "actual": 1}
        )
        self.assertEqual(self.errors(failed), [])

    def test_each_kind_of_violation_is_found(self) -> None:
        cases = {
            "engine.version": 17,
            "engine.name": "",
            "formatVersion": 2,
            "specVersion": "01.0.0",
            "totals.pass": -1,
            "totals.cases": 1.5,
            "cases.0": {"id": "empty-flow", "outcome": "fail"},
            "cases.1": {"id": "Bad_Id", "outcome": "pass"},
        }
        for path, value in cases.items():
            with self.subTest(path=path):
                self.assertNotEqual(self.errors(changed(path, value)), [])

    def test_a_dollar_does_not_match_before_a_final_newline(self) -> None:
        self.assertNotEqual(self.errors(changed("specVersion", "0.1.0\n")), [])

    def test_extra_and_missing_properties_are_found(self) -> None:
        extra = {**VALID, "notes": "x"}
        self.assertNotEqual(self.errors(extra), [])
        missing = {k: v for k, v in VALID.items() if k != "totals"}
        self.assertNotEqual(self.errors(missing), [])

    def test_json_numbers_and_booleans_are_told_apart(self) -> None:
        self.assertEqual(self.errors(changed("totals.cases", 2.0)), [])
        self.assertNotEqual(self.errors(changed("totals.cases", True)), [])
        self.assertNotEqual(self.errors(changed("formatVersion", True)), [])

    def test_one_of_needs_exactly_one_match(self) -> None:
        schema = {"oneOf": [{"type": "integer"}, {"type": "number"}]}
        validator = result.Validator(schema)
        self.assertNotEqual(validator.errors(1, schema), [])
        self.assertEqual(validator.errors(1.5, schema), [])

    def test_an_unknown_keyword_cannot_be_applied(self) -> None:
        schema = {**SCHEMA, "unevaluatedProperties": False}
        with self.assertRaises(result.SchemaError):
            result.Validator(schema).errors(VALID, schema)


class ResultFile(unittest.TestCase):
    """``result.py`` judges a result file against an unpacked specification."""

    def setUp(self) -> None:
        """Unpack a two-case specification with its result schema."""
        self.spec = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.spec)
        for case in SUITE:
            path = self.spec / "conformance" / "cases" / "flow" / f"{case}.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"id: {case}\n", encoding="utf-8")
        shutil.copy(HERE / "testdata" / "result.schema.json", self.spec / "conformance")

    def judge(self, data: object) -> tuple[int, str]:
        """Run the check on ``data`` and return its status and output."""
        path = self.spec / "result.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = result.main([str(path), "0.1.0", str(self.spec)])
        return status, out.getvalue()

    def test_a_complete_passing_result_passes(self) -> None:
        status, out = self.judge(VALID)
        self.assertEqual(status, 0, out)

    def test_a_result_the_schema_rejects_fails(self) -> None:
        # Every id present, totals right, all passed: only the schema rejects it.
        status, out = self.judge(changed("engine.version", 17))
        self.assertEqual(status, 1, out)
        self.assertIn("schema: $.engine.version", out)

    def test_a_specification_without_the_schema_fails(self) -> None:
        (self.spec / "conformance" / "result.schema.json").unlink()
        status, out = self.judge(VALID)
        self.assertEqual(status, 1, out)
        self.assertIn("cannot read the result schema", out)

    def test_a_schema_with_a_keyword_the_check_cannot_apply_fails(self) -> None:
        schema = {**SCHEMA, "dependentRequired": {"engine": ["totals"]}}
        path = self.spec / "conformance" / "result.schema.json"
        path.write_text(json.dumps(schema), encoding="utf-8")
        status, out = self.judge(VALID)
        self.assertEqual(status, 1, out)
        self.assertIn("cannot apply the result schema", out)

    def test_missing_cases_and_failures_still_fail(self) -> None:
        one = {
            **VALID,
            "cases": [{"id": "empty-flow", "outcome": "pass"}],
            "totals": {"cases": 1, "pass": 1, "fail": 0, "skip": 0, "error": 0},
        }
        status, out = self.judge(one)
        self.assertEqual(status, 1, out)
        self.assertIn("one-step of the suite has no entry", out)


class EngineScope(unittest.TestCase):
    """``--engine`` judges a claim as an engine: an ``http`` case may be skipped."""

    def setUp(self) -> None:
        """Unpack a specification with a flow case and an http case."""
        self.spec = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.spec)
        for kind, case in (("flow", "empty-flow"), ("http", "http-get")):
            path = self.spec / "conformance" / "cases" / kind / f"{case}.yaml"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"id: {case}\n", encoding="utf-8")
        shutil.copy(HERE / "testdata" / "result.schema.json", self.spec / "conformance")

    def judge(self, outcomes: dict[str, str], *flags: str) -> tuple[int, str]:
        """Run the check on a result with ``outcomes``; return its status and output."""
        cases: list[dict[str, object]] = []
        for case, outcome in outcomes.items():
            entry: dict[str, object] = {"id": case, "outcome": outcome}
            if outcome == "skip":
                entry["reason"] = "router not available"
            if outcome == "fail":
                entry["actual"] = 1
            if outcome == "error":
                entry["message"] = "it broke"
            cases.append(entry)
        counted = {o: list(outcomes.values()).count(o) for o in result.OUTCOMES}
        data = {**VALID, "cases": cases, "totals": {"cases": len(cases), **counted}}
        path = self.spec / "result.json"
        path.write_text(json.dumps(data), encoding="utf-8")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = result.main([*flags, str(path), "0.1.0", str(self.spec)])
        return status, out.getvalue()

    def test_an_http_case_may_be_skipped_as_an_engine(self) -> None:
        status, out = self.judge({"empty-flow": "pass", "http-get": "skip"}, "--engine")
        self.assertEqual(status, 0, out)
        self.assertIn("conformance: OK (1/2 passed, 1 http skipped as an engine", out)
        status, out = self.judge({"empty-flow": "pass", "http-get": "pass"}, "--engine")
        self.assertEqual(status, 0, out)
        self.assertIn("conformance: OK (2/2 passed, 0 http skipped as an engine", out)

    def test_without_the_scope_a_skipped_http_case_fails(self) -> None:
        status, out = self.judge({"empty-flow": "pass", "http-get": "skip"})
        self.assertEqual(status, 1, out)
        self.assertIn("case http-get: skip", out)
        self.assertIn("100 % of the suite is required", out)

    def test_as_an_engine_every_other_case_must_pass(self) -> None:
        for outcome in ("skip", "fail", "error"):
            status, out = self.judge(
                {"empty-flow": outcome, "http-get": "skip"}, "--engine"
            )
            self.assertEqual(status, 1, out)
            self.assertIn(f"case empty-flow: {outcome}", out)
            self.assertIn(
                "as an engine, every case but those of the type http must pass", out
            )

    def test_as_an_engine_an_http_case_may_not_fail(self) -> None:
        for outcome in ("fail", "error"):
            status, out = self.judge(
                {"empty-flow": "pass", "http-get": outcome}, "--engine"
            )
            self.assertEqual(status, 1, out)
            self.assertIn(f"case http-get: {outcome}", out)

    def test_as_an_engine_every_case_needs_its_entry(self) -> None:
        status, out = self.judge({"empty-flow": "pass"}, "--engine")
        self.assertEqual(status, 1, out)
        self.assertIn("http-get of the suite has no entry", out)

    def test_the_scope_is_the_first_argument(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(result.main(["--engine"]), 2)
            self.assertEqual(result.main(["--engine", "a", "b"]), 2)


if __name__ == "__main__":
    unittest.main()
