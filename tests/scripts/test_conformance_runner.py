"""The conformance runner and its progress gate, on a specification laid out as a release.

The schemas are the ones vendored from the pinned release (``src/processgrid/_spec/``); the cases
and self-tests are written here, in the shapes of the specification's case format.
"""

import json
import shutil
import subprocess
from collections.abc import Callable
from decimal import Decimal
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

import conformance_compare as compare_module
import conformance_progress as gate
import conformance_runner as runner
import conformance_schema as schemas
from processgrid.core.documents import JsonObject, JsonValue

VENDORED = Path(__file__).resolve().parents[2] / "src" / "processgrid" / "_spec"

ENVIRONMENT: JsonObject = {
    "apiVersion": "processgrid/v1alpha1",
    "kind": "Environment",
    "metadata": {"name": "bench"},
    "spec": {},
}


def make_agent(output: JsonValue) -> JsonObject:
    """Return an agent manifest valid under its schema, with ``output`` as its output type."""
    return {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Agent",
        "metadata": {"name": "label-reader", "version": "0.1.0"},
        "spec": {
            "description": "Reads a label.",
            "model": {"connection": "reader-model"},
            "instructions": "Read the label.",
            "output": output,
            "policy": {"maxTurns": 1},
        },
    }


AGENT = make_agent({"type": "object", "additionalProperties": False})


def make_spec(root: Path) -> Path:
    """Return a directory laid out as an unpacked release, with no case yet."""
    spec = root / "spec"
    shutil.copytree(VENDORED, spec, ignore=shutil.ignore_patterns("*.py", "MANIFEST.json"))
    (spec / "conformance" / "cases").mkdir()
    (spec / "conformance" / "selftest").mkdir()
    return spec


def write_case(spec: Path, case: JsonObject, folder: str = "cases") -> Path:
    """Write ``case`` at ``<folder>/<type>/<id>.yaml`` (JSON text is YAML text) and return it."""
    path = spec / "conformance" / folder / str(case["type"]) / f"{case['id']}.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(runner.dump_json(case), encoding="utf-8")
    return path


def case(
    case_id: str, given: JsonObject, expect: JsonObject, rules: list[JsonValue] | None = None
) -> JsonObject:
    """Return a case in the envelope of the case format; its type is the prefix of its id."""
    data: JsonObject = {
        "formatVersion": 1,
        "id": case_id,
        "type": case_id.split("-", 1)[0],
        "title": "A case written by a test",
        "description": "Exercises the conformance runner.",
        "given": given,
        "expect": expect,
    }
    if rules is not None:
        data["rules"] = rules
    return data


def reading_case(case_id: str, text: str, expect: JsonObject) -> JsonObject:
    """Return a validation case that gives one file of manifests as text and cites PGV001."""
    return case(
        case_id,
        {"manifests": {"environments/bench.yaml": ENVIRONMENT}, "files": {"bad.yaml": text}},
        expect,
        rules=["PGV001"],
    )


TWO_DOCUMENTS = "a: 1\n---\nb: 2\n"

VALID_ALONE = "validation-valid-alone"


def write_valid_alone(spec: Path) -> None:
    """Write the case that states that the manifest of ``reading_case`` alone is valid."""
    write_case(
        spec,
        case(
            VALID_ALONE,
            {"manifests": {"environments/bench.yaml": ENVIRONMENT}},
            {"outcome": "valid"},
        ),
    )


EXPECT_PENDING: JsonObject = {
    "outcome": "invalid",
    "diagnostics": [{"code": "PGV053", "pointer": "/spec", "severity": "error"}],
}
"""An expectation that only a rule that is not implemented yet could meet."""

EXPECT_PGV001: JsonObject = {
    "outcome": "invalid",
    "diagnostics": [{"code": "PGV001", "pointer": "", "source": "bad.yaml", "severity": "error"}],
}


def selftests() -> list[JsonObject]:
    """Return self-tests of every case type, in the shapes the case format describes."""
    return [
        case(
            "validation-selftest-expects-diagnostics",
            {
                "manifests": {
                    "selftest/first.yaml": {"selftestItems": [{"fictional": 1}]},
                    "selftest/second.yaml": ["a document does not have to be an object"],
                }
            },
            {
                "outcome": "invalid",
                "diagnostics": [
                    {
                        "code": "PGZ001",
                        "pointer": "/selftestItems/0/fictional",
                        "source": "selftest/first.yaml",
                        "severity": "error",
                    },
                    {"code": "PGZ002", "pointer": "", "source": "selftest/second.yaml"},
                ],
                "additionalDiagnostics": "allowed",
            },
        ),
        case(
            "validation-selftest-expects-expected-member",
            {"manifests": {"selftest/only.yaml": {"selftestShape": {"hue": "blue"}}}},
            {
                "outcome": "invalid",
                "diagnostics": [
                    {
                        "code": "PGZ003",
                        "pointer": "/selftestShape",
                        "severity": "error",
                        "expected": "colour: one of blue, red",
                    }
                ],
            },
        ),
        case(
            "validation-selftest-expects-validity",
            {"manifests": {"selftest/only.yaml": {"selftestDocument": True}}},
            {"outcome": "valid"},
        ),
        case(
            "expression-selftest-expects-value",
            {"language": "selftest-language", "expression": "<<synthetic>>"},
            {"outcome": "value", "value": {"selftest": True}, "type": {"type": "object"}},
        ),
        case(
            "expression-selftest-expects-type-error",
            {"language": "selftest-language", "expression": "<<synthetic>>"},
            {"outcome": "type-error", "code": "PGZ101"},
        ),
        case(
            "decide-selftest-ordered-exact",
            {"manifests": {"selftest/only.yaml": {}}, "history": []},
            {
                "commands": [{"type": "selftest.do", "position": 2}, {"type": "selftest.finish"}],
                "order": "ordered",
            },
        ),
        case(
            "decide-selftest-unordered-subset",
            {"manifests": {"selftest/only.yaml": {}}, "history": []},
            {
                "commands": [{"type": "selftest.do"}, {"type": "selftest.finish"}],
                "order": "unordered",
                "match": "subset",
            },
        ),
    ]


# --- helpers of the tests --------------------------------------------------------------------


@pytest.fixture
def spec(tmp_path: Path) -> Path:
    """A release with the self-tests and no case of the suite yet."""
    spec = make_spec(tmp_path)
    for selftest in selftests():
        write_case(spec, selftest, "selftest")
    return spec


def run(spec: Path, tmp_path: Path) -> tuple[list[runner.Entry], JsonObject]:
    """Run the runner; return its entries and the result file it wrote."""
    output = tmp_path / "out" / "result.json"
    entries = runner.run(spec, output, "0.2.0")
    return entries, runner.as_object(runner.read_json_file(output), "the result")


def at(value: JsonValue, *path: str | int) -> JsonValue:
    """Return the value at ``path`` in JSON data: a member name or an index at each step."""
    for step in path:
        if isinstance(step, int):
            assert isinstance(value, list)
            value = value[step]
        else:
            assert isinstance(value, dict)
            value = value[step]
    return value


def edit_cases(result: Path, edit: Callable[[list[JsonValue]], list[JsonValue]]) -> None:
    """Replace the entries of a written result by what ``edit`` makes of them."""
    data = runner.as_object(runner.read_json_file(result), "the result")
    cases = data["cases"]
    assert isinstance(cases, list)
    data["cases"] = edit(cases)
    result.write_text(runner.dump_json(data), encoding="utf-8")


def outcomes(entries: list[runner.Entry]) -> dict[str, str]:
    return {entry.id: entry.outcome for entry in entries}


# --- the runner ------------------------------------------------------------------------------


def decide_case(case_id: str, kind: str, initial: JsonValue, **given: JsonValue) -> JsonObject:
    """Return a decide case of a run that begins with a step of ``kind``, or fails at once.

    The run fails with ``state-invalid`` when the state ``initial`` is not an integer.
    """
    process: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Process",
        "metadata": {"name": "read-label", "version": "1.0.0"},
        "spec": {
            "input": {},
            "output": {},
            "state": {"type": "integer"},
            "initialState": initial,
            "start": "only",
            "steps": {"only": {"kind": kind}},
        },
    }
    started: JsonObject = {
        "type": "run.started",
        "sequence": 1,
        "time": "2026-03-02T09:15:00Z",
        "runId": "run-1",
        "process": {
            "package": "labels",
            "name": "read-label",
            "version": "1.0.0",
            "digest": "sha256:" + "0" * 64,
        },
        "input": None,
        "pins": [],
        "environment": "bench",
        "trigger": {"name": "by-hand", "type": "manual", "context": {}},
    }
    failed: JsonObject = {"type": "fail-run", "cause": 1, "error": {"type": "state-invalid"}}
    return case(
        case_id,
        {"manifests": {"a.yaml": process}, "history": [started], **given},
        {"commands": [failed], "order": "ordered"},
    )


def test_every_case_runs_but_those_the_interpreter_cannot_decide(
    spec: Path, tmp_path: Path
) -> None:
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    write_valid_alone(spec)
    write_case(
        spec,
        case("validation-other", {"manifests": {"a.yaml": AGENT}}, {"outcome": "valid"}),
    )
    write_case(
        spec,
        case(
            "expression-one",
            {"language": "cel", "expression": "1"},
            {"outcome": "value", "value": 1, "type": {"type": "integer"}},
        ),
    )
    write_case(
        spec,
        case(
            "decide-empty",
            {"manifests": {"a.yaml": {}}, "history": []},
            {"commands": [], "order": "ordered"},
        ),
    )
    write_case(spec, decide_case("decide-kind", "nothing", 1))
    write_case(spec, decide_case("decide-one-package", "nothing", "x"))
    packages: JsonObject = {"other": ["a.yaml"], "labels": ["a.yaml"]}
    write_case(spec, decide_case("decide-packages", "nothing", "x", packages=packages))
    write_case(spec, decide_case("decide-unusable", "nothing", "${ input.sample }"))
    wrong = decide_case("decide-wrong", "nothing", "x")
    wrong["expect"] = {"commands": [], "order": "ordered"}
    write_case(spec, wrong)
    entries, data = run(spec, tmp_path)
    assert outcomes(entries) == {
        "decide-empty": "pass",
        "decide-kind": "skip",
        "decide-one-package": "pass",
        "decide-packages": "pass",
        "decide-unusable": "error",
        "decide-wrong": "fail",
        "expression-one": "pass",
        "validation-other": "pass",
        "validation-reading-two": "pass",
        VALID_ALONE: "pass",
    }
    assert data["totals"] == {"cases": 10, "pass": 7, "fail": 1, "skip": 1, "error": 1}
    assert data["specVersion"] == "0.2.0"
    cases = data["cases"]
    assert isinstance(cases, list)
    reasons = [at(c, "reason") for c in cases if at(c, "outcome") == "skip"]
    assert reasons == ["the step kind 'nothing' is not implemented yet"]
    messages = [str(at(c, "message")) for c in cases if at(c, "outcome") == "error"]
    assert ["the expression at /spec/initialState" in each for each in messages] == [True]


def test_reading_that_gives_another_diagnostic_fails_with_its_output(
    spec: Path, tmp_path: Path
) -> None:
    expect: JsonObject = {
        "outcome": "invalid",
        "diagnostics": [{"code": "PGV002", "pointer": "", "source": "bad.yaml"}],
    }
    write_case(spec, reading_case("validation-reading-other", TWO_DOCUMENTS, expect))
    write_valid_alone(spec)
    entries, data = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-other": "fail", VALID_ALONE: "pass"}
    assert at(data, "cases", 0, "actual", "diagnostics", 0, "code") == "PGV001"
    assert "not reported: PGV002" in str(at(data, "cases", 0, "message"))


@pytest.mark.parametrize(
    ("change", "outcome"),
    [
        # A link is no file of manifests: nothing reports the PGV001 the case expects.
        ({"files": {"bad.yaml": {"type": "link", "target": "x"}}}, "fail"),
        ({"files": {"bad.yaml": TWO_DOCUMENTS, "notes.txt": "a"}}, "pass"),
        ({"now": "2026-01-01T00:00:00Z"}, "pass"),
        ({"environment": {"name": "bench"}}, "pass"),
        ({"registry": {"versions": []}}, "pass"),
        ({"manifests": {"processgrid.yaml": ENVIRONMENT}}, "pass"),
        # Another valid file of manifests takes part in the validation, and is valid.
        ({"files": {"bad.yaml": TWO_DOCUMENTS, "good.yml": runner.dump_json(AGENT)}}, "pass"),
    ],
)
def test_every_validation_case_runs_whatever_it_gives(
    spec: Path, tmp_path: Path, change: JsonObject, outcome: str
) -> None:
    data = reading_case("validation-reading-x", TWO_DOCUMENTS, EXPECT_PGV001)
    given = data["given"]
    assert isinstance(given, dict)
    given.update(change)
    write_case(spec, data)
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-x": outcome}


def test_a_case_that_needs_a_pending_rule_fails_on_its_merits(spec: Path, tmp_path: Path) -> None:
    write_case(
        spec, case("validation-pending", {"manifests": {"a.yaml": ENVIRONMENT}}, EXPECT_PENDING)
    )
    entries, data = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-pending": "fail"}
    assert "not reported: PGV053" in str(at(data, "cases", 0, "message"))


def test_the_rules_a_case_cites_do_not_decide_whether_it_runs(spec: Path, tmp_path: Path) -> None:
    data = reading_case("validation-reading-x", TWO_DOCUMENTS, EXPECT_PGV001)
    data["rules"] = ["PGV001", "PGV010"]
    write_case(spec, data)
    write_valid_alone(spec)
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-x": "pass", VALID_ALONE: "pass"}


EXPECT_PGS005: JsonObject = {
    "outcome": "invalid",
    "diagnostics": [{"code": "PGS005", "pointer": "/spec/colour", "severity": "error"}],
}


def test_a_manifest_its_schema_rejects_is_validated(spec: Path, tmp_path: Path) -> None:
    wrong: JsonObject = {**ENVIRONMENT, "spec": {"colour": 1}}
    write_case(spec, case("validation-schema-a", {"manifests": {"a.yaml": wrong}}, EXPECT_PGS005))
    other: JsonObject = {**EXPECT_PGS005, "diagnostics": [{"code": "PGS005", "pointer": "/spec"}]}
    write_case(spec, case("validation-schema-b", {"manifests": {"a.yaml": wrong}}, other))
    entries, data = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-schema-a": "pass", "validation-schema-b": "fail"}
    assert at(data, "cases", 1, "actual", "diagnostics", 0, "pointer") == "/spec/colour"


def test_a_file_its_schema_rejects_beside_a_manifest_valid_alone(
    spec: Path, tmp_path: Path
) -> None:
    text = runner.dump_json({**ENVIRONMENT, "spec": {"colour": 1}})
    expect: JsonObject = {
        "outcome": "invalid",
        "diagnostics": [
            {**runner.as_object(at(EXPECT_PGS005, "diagnostics", 0), "d"), "source": "bad.yaml"}
        ],
    }
    write_case(spec, reading_case("validation-reading-schema", text, expect))
    write_valid_alone(spec)
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-schema": "pass", VALID_ALONE: "pass"}


def test_the_type_positions_of_every_manifest_are_checked(spec: Path, tmp_path: Path) -> None:
    """The profile check reports the type, so the case fails with the diagnostic in its output."""
    agent = make_agent({"type": "string", "minLength": 3, "maxLength": 2})
    data = reading_case("validation-reading-x", TWO_DOCUMENTS, EXPECT_PGV001)
    data["given"] = {"manifests": {"a.yaml": agent}, "files": {"bad.yaml": TWO_DOCUMENTS}}
    write_case(spec, data)
    entries, result = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-x": "fail"}
    reported = at(result, "cases", 0, "actual", "diagnostics")
    assert isinstance(reported, list)
    assert sorted((at(d, "code"), at(d, "pointer")) for d in reported) == [
        ("PGV001", ""),
        ("PGV010", "/spec/output"),
    ]


def test_a_file_given_as_bytes_is_read(spec: Path, tmp_path: Path) -> None:
    data = reading_case("validation-reading-bytes", TWO_DOCUMENTS, EXPECT_PGV001)
    data["given"] = {
        "manifests": {"environments/bench.yaml": ENVIRONMENT},
        "files": {"bad.yaml": {"type": "bytes", "base64": "YTogMQotLS0KYjogMgo="}},
    }
    write_case(spec, data)
    write_valid_alone(spec)
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-bytes": "pass", VALID_ALONE: "pass"}


@pytest.mark.parametrize(
    ("text", "cause"),
    [
        ("formatVersion: [", "cannot read"),
        ("- a list\n", "the case is not an object"),
        ('{"formatVersion": 2}', "the case format rejects the case"),
    ],
)
def test_a_malformed_case_file_is_an_error_entry(
    spec: Path, tmp_path: Path, text: str, cause: str
) -> None:
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    write_valid_alone(spec)
    path = spec / "conformance" / "cases" / "validation" / "validation-broken.yaml"
    path.write_text(text, encoding="utf-8")
    entries, data = run(spec, tmp_path)
    assert outcomes(entries) == {
        "validation-broken": "error",
        "validation-reading-two": "pass",
        VALID_ALONE: "pass",
    }
    broken = next(e for e in entries if e.id == "validation-broken")
    assert cause in str(broken.detail["message"])
    assert data["totals"] == {"cases": 3, "pass": 2, "fail": 0, "skip": 0, "error": 1}


def test_an_unknown_format_version_is_an_error(spec: Path, tmp_path: Path) -> None:
    data = reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001)
    data["formatVersion"] = 2
    write_case(spec, data)
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-two": "error"}
    assert "formatVersion" in str(entries[0].detail["message"])


def test_a_case_at_the_wrong_place_is_an_error(spec: Path, tmp_path: Path) -> None:
    path = write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    path.rename(path.with_name("validation-elsewhere.yaml"))
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-elsewhere": "error"}
    assert "lies at validation/validation-elsewhere.yaml" in str(entries[0].detail["message"])


def test_a_directory_that_is_no_case_type_is_an_error(spec: Path, tmp_path: Path) -> None:
    (spec / "conformance" / "cases" / "flow").mkdir()
    (spec / "conformance" / "cases" / "flow" / "flow-one.yaml").write_text("{}", "utf-8")
    entries, _ = run(spec, tmp_path)
    assert [(e.id, e.outcome, e.detail) for e in entries] == [
        ("flow-one", "error", {"message": "flow is not a case type"})
    ]


def test_a_crash_of_the_engine_is_an_error_entry(spec: Path) -> None:
    path = write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    registry = runner.schema_registry(spec)
    schema = runner.as_object(runner.read_json_file(spec / "conformance" / "case.schema.json"), "")
    validator = schemas.schema_validator(schema, registry)

    def crash(case: runner.Case) -> runner.Handled:
        raise RuntimeError(case.id)

    entry = runner.run_case(path, "validation", validator, crash)
    assert (entry.outcome, entry.detail) == (
        "error",
        {"message": "the engine failed: RuntimeError('validation-reading-two')"},
    )


def test_a_malformed_output_of_the_engine_fails_with_it(spec: Path) -> None:
    path = write_case(
        spec, case("validation-valid", {"manifests": {"a.yaml": ENVIRONMENT}}, {"outcome": "valid"})
    )
    schema = runner.as_object(runner.read_json_file(spec / "conformance" / "case.schema.json"), "")
    validator = schemas.schema_validator(schema, runner.schema_registry(spec))
    output: JsonObject = {"diagnostics": [{"code": "PGV010", "pointer": "/x", "severity": "ERROR"}]}

    def malformed(case: runner.Case) -> runner.Handled:
        del case
        return runner.Output(output)

    entry = runner.run_case(path, "validation", validator, malformed)
    assert entry.outcome == "fail"
    assert entry.detail["actual"] == output
    message = str(entry.detail["message"])
    assert message.startswith("the output is malformed: the outcome None is not")
    assert "diagnostic 0: $.severity: 'ERROR' is not one of" in message


def engine_giving(text: str) -> runner.Handler:
    """Return a handler whose output is ``text`` as a JSON parser that is not exact reads it."""

    def handler(case: runner.Case) -> runner.Handled:
        del case
        return runner.Output(json.loads(text))

    return handler


def expression_entry(spec: Path, output: str) -> runner.Entry:
    """Run an expression case that expects the number 1.5 against an engine giving ``output``."""
    path = write_case(
        spec,
        case(
            "expression-one-and-a-half",
            {"language": "cel", "expression": "1.5"},
            {"outcome": "value", "value": Decimal("1.5"), "type": {"type": "number"}},
        ),
    )
    schema = runner.as_object(runner.read_json_file(spec / "conformance" / "case.schema.json"), "")
    validator = schemas.schema_validator(schema, runner.schema_registry(spec))
    return runner.run_case(path, "expression", validator, engine_giving(output))


def test_a_float_in_the_output_is_its_exact_value(spec: Path) -> None:
    passed = expression_entry(
        spec, '{"outcome": "value", "value": 1.5, "type": {"type": "number"}}'
    )
    assert passed.outcome == "pass"
    failed = expression_entry(
        spec, '{"outcome": "value", "value": 0.1, "type": {"type": "number"}}'
    )
    assert failed.outcome == "fail"
    exact = Decimal("0.1000000000000000055511151231257827021181583404541015625")
    assert at(failed.detail, "actual", "value") == exact
    assert runner.dump_json(failed.detail["actual"]).startswith(
        '{"outcome": "value", "value": 0.1000'
    )


@pytest.mark.parametrize("number", ["NaN", "Infinity", "-Infinity"])
def test_an_output_that_is_not_json_data_is_an_error(spec: Path, number: str) -> None:
    entry = expression_entry(spec, f'{{"outcome": "value", "value": {number}, "type": {{}}}}')
    assert (entry.outcome, entry.detail) == (
        "error",
        {
            "message": f"the engine's output is not JSON data: $.value: {float(number)!r} is not a"
            " JSON number"
        },
    )


def test_diagnostics_are_checked_against_the_schema_of_the_release(
    spec: Path, tmp_path: Path
) -> None:
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    write_valid_alone(spec)
    assert outcomes(run(spec, tmp_path)[0]) == {
        "validation-reading-two": "pass",
        VALID_ALONE: "pass",
    }
    # A release whose diagnostic schema requires a span, which reading does not give.
    path = spec / "schemas" / "common" / "diagnostic.schema.json"
    schema = runner.as_object(runner.read_json_file(path), "")
    schema["required"] = ["code", "severity", "pointer", "message", "span"]
    path.write_text(runner.dump_json(schema), encoding="utf-8")
    with pytest.raises(runner.RunnerError, match="'span' is a required property"):
        run(spec, tmp_path)


def test_an_empty_suite_fails(spec: Path, tmp_path: Path) -> None:
    with pytest.raises(runner.RunnerError, match="the suite has no case"):
        run(spec, tmp_path)


def test_a_missing_suite_fails(spec: Path, tmp_path: Path) -> None:
    shutil.rmtree(spec / "conformance" / "cases")
    with pytest.raises(runner.RunnerError, match="there is no directory"):
        run(spec, tmp_path)


def test_a_missing_schema_fails(spec: Path, tmp_path: Path) -> None:
    (spec / "conformance" / "result.schema.json").unlink()
    with pytest.raises(runner.RunnerError, match=r"cannot read result\.schema\.json"):
        run(spec, tmp_path)


def test_a_result_the_schema_rejects_is_not_written(spec: Path, tmp_path: Path) -> None:
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    output = tmp_path / "result.json"
    with pytest.raises(runner.RunnerError, match=r"\$\.specVersion"):
        runner.run(spec, output, "1.2.3-01")
    assert not output.exists()


def test_result_problems_find_totals_and_repeated_entries() -> None:
    entries = [runner.Entry("validation-a", "pass"), runner.Entry("validation-a", "pass")]
    result = runner.build_result(entries, "0.2.0", "0.1.0")
    result["totals"] = {"cases": 2, "pass": 1, "fail": 1, "skip": 0, "error": 0}
    result["cases"] = []
    validator = schemas.schema_validator({}, runner.schema_registry(VENDORED / "schemas"))
    assert runner.result_problems(result, entries, validator) == [
        "the totals {'cases': 2, 'pass': 1, 'fail': 1, 'skip': 0, 'error': 0} are not those of"
        " the entries, {'cases': 2, 'pass': 2, 'fail': 0, 'skip': 0, 'error': 0}",
        "the result does not hold one entry for every case",
        "case validation-a has 2 entries",
    ]


# --- the self-tests --------------------------------------------------------------------------


def selftest_validator(spec: Path) -> Draft202012Validator:
    schema = runner.as_object(runner.read_json_file(spec / "conformance" / "case.schema.json"), "")
    return schemas.schema_validator(schema, runner.schema_registry(spec))


def test_every_selftest_passes_with_the_stub_and_fails_with_each_seeded_fault(spec: Path) -> None:
    validator = selftest_validator(spec)
    directory = spec / "conformance" / "selftest"
    stub = {t: runner.case_format(runner.stub_engine) for t in runner.CASE_TYPES}
    # The self-tests' types are compared by assignability alone: one is no profile schema.
    checks = compare_module.Checks(compare_types=compare_module.assignability_problems)
    passed = runner.run_directory(directory, validator, stub, checks)
    assert [e.outcome for e in passed] == ["pass"] * len(selftests())
    for path in sorted(directory.glob("*/*")):
        selftest = runner.load_case(path, path.parent.name, validator)
        seeds = runner.seeded_wrong_outputs(selftest)
        assert seeds
        for _, output in seeds:
            entry = runner.run_case(
                path, path.parent.name, validator, runner_giving(output), checks
            )
            assert entry.outcome == "fail"
    assert runner.run_selftests(directory, validator) == len(selftests())


def test_a_selftest_type_outside_the_profile_fails_as_a_case_of_the_suite(spec: Path) -> None:
    validator = selftest_validator(spec)
    path = (
        spec / "conformance" / "selftest" / "expression" / "expression-selftest-expects-value.yaml"
    )
    entry = runner.run_case(path, "expression", validator, runner.case_format(runner.stub_engine))
    assert entry.outcome == "fail"
    assert "the type is not a profile schema" in str(entry.detail["message"])


def runner_giving(output: JsonObject) -> runner.Handler:
    def handler(case: runner.Case) -> runner.Handled:
        del case
        return runner.Output(output)

    return handler


def seeds_of(spec: Path, case_id: str) -> dict[str, JsonObject]:
    """Return the seeded wrong outputs of a self-test of ``selftests()``, by what is wrong."""
    path = next((spec / "conformance" / "selftest").glob(f"*/{case_id}.yaml"))
    selftest = runner.load_case(path, path.parent.name, selftest_validator(spec))
    return dict(runner.seeded_wrong_outputs(selftest))


def test_the_expected_member_is_seeded_on_its_own(spec: Path) -> None:
    seeds = seeds_of(spec, "validation-selftest-expects-expected-member")
    reported: JsonObject = {
        "severity": "error",
        "message": runner.STUB_MESSAGE,
        "code": "PGZ003",
        "pointer": "/selftestShape",
        "expected": "colour: one of blue, red",
    }
    without = {name: item for name, item in reported.items() if name != "expected"}
    assert seeds["diagnostic 0 without expected"] == {
        "outcome": "invalid",
        "diagnostics": [without],
    }
    assert seeds["diagnostic 0 with another expected"] == {
        "outcome": "invalid",
        "diagnostics": [{**reported, "expected": {"seeded": "colour: one of blue, red"}}],
    }
    assert sorted(seeds) == [
        "diagnostic 0 not reported",
        "diagnostic 0 with another code",
        "diagnostic 0 with another expected",
        "diagnostic 0 with another pointer",
        "diagnostic 0 with another severity",
        "diagnostic 0 without expected",
    ]


def test_each_stated_member_is_seeded(spec: Path) -> None:
    assert sorted(seeds_of(spec, "validation-selftest-expects-diagnostics")) == [
        "diagnostic 0 about another document",
        "diagnostic 0 not reported",
        "diagnostic 0 with another code",
        "diagnostic 0 with another pointer",
        "diagnostic 0 with another severity",
        "diagnostic 1 about another document",
        "diagnostic 1 not reported",
        "diagnostic 1 with another code",
        "diagnostic 1 with another pointer",
    ]
    assert sorted(seeds_of(spec, "expression-selftest-expects-value")) == [
        "another type",
        "another value",
        "the other outcome",
    ]
    assert sorted(seeds_of(spec, "expression-selftest-expects-type-error")) == [
        "another code",
        "the other outcome",
    ]
    assert sorted(seeds_of(spec, "decide-selftest-ordered-exact")) == [
        "a command not emitted",
        "an extra command",
        "command 0 of another type",
        "command 0 with a member added",
        "command 1 of another type",
        "command 1 with a member added",
        "the commands in reverse order",
    ]
    assert sorted(seeds_of(spec, "decide-selftest-unordered-subset")) == [
        "a command not emitted",
        "an extra command",
        "command 0 of another type",
        "command 1 of another type",
    ]


def ignoring(member: str) -> Callable[[JsonObject, JsonObject, list[str]], bool]:
    """Return the matching of diagnostics with ``member`` of the expected diagnostic ignored."""
    original = compare_module.matches

    def matches(expected: JsonObject, reported: JsonObject, names: list[str]) -> bool:
        if member in ("expected", "severity"):
            expected = {name: item for name, item in expected.items() if name != member}
        elif member in expected:
            reported = {**reported, member: expected[member]}
        return original(expected, reported, names)

    return matches


@pytest.mark.parametrize(
    ("member", "selftest", "fault"),
    [
        ("expected", "validation-selftest-expects-expected-member", "without expected"),
        ("severity", "validation-selftest-expects-diagnostics", "with another severity"),
        ("source", "validation-selftest-expects-diagnostics", "about another document"),
        ("code", "validation-selftest-expects-diagnostics", "with another code"),
        ("pointer", "validation-selftest-expects-diagnostics", "with another pointer"),
    ],
)
def test_a_comparison_that_ignores_a_member_is_caught_by_the_selftests(
    spec: Path, monkeypatch: pytest.MonkeyPatch, member: str, selftest: str, fault: str
) -> None:
    validator = selftest_validator(spec)
    directory = spec / "conformance" / "selftest"
    assert runner.run_selftests(directory, validator) == len(selftests())
    monkeypatch.setattr(compare_module, "matches", ignoring(member))
    with pytest.raises(runner.RunnerError) as caught:
        runner.run_selftests(directory, validator)
    assert f"self-test {selftest} gives pass with a seeded wrong output (diagnostic 0 {fault})" in (
        str(caught.value)
    )


def test_a_selftest_the_stub_fails_stops_the_run(spec: Path, tmp_path: Path) -> None:
    # A self-test that the case format rejects gives an error entry, never a pass.
    write_case(spec, {"id": "validation-selftest-broken", "type": "validation"}, "selftest")
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    with pytest.raises(
        runner.RunnerError, match="self-test validation-selftest-broken gives error"
    ):
        run(spec, tmp_path)


def test_no_selftest_stops_the_run(spec: Path, tmp_path: Path) -> None:
    shutil.rmtree(spec / "conformance" / "selftest")
    (spec / "conformance" / "selftest").mkdir()
    with pytest.raises(runner.RunnerError, match="no self-test under"):
        run(spec, tmp_path)


def test_seeded_faults_of_each_shape() -> None:
    valid = runner.Case(
        "validation-x", "validation", {"manifests": {"a.yaml": {}}}, {"outcome": "valid"}
    )
    assert runner.seeded_wrong_outputs(valid) == [
        (
            "an error reported",
            {
                "outcome": "valid",
                "diagnostics": [
                    {
                        "code": "PGZ999",
                        "pointer": "",
                        "severity": "error",
                        "message": runner.STUB_MESSAGE,
                        "source": "a.yaml",
                    }
                ],
            },
        )
    ]
    error = runner.Case(
        "expression-x", "expression", {}, {"outcome": "evaluation-error", "code": "PGZ999"}
    )
    assert runner.seeded_wrong_outputs(error) == [
        ("the other outcome", {"outcome": "type-error", "code": "PGZ999"}),
        ("another code", {"outcome": "evaluation-error", "code": "PGZ998"}),
    ]
    absent = runner.Case(
        "expression-x", "expression", {}, {"outcome": "absent", "type": {"type": "null"}}
    )
    assert dict(runner.seeded_wrong_outputs(absent)) == {
        "the other outcome": {"outcome": "evaluation-error", "code": "PGZ999"},
        "another type": {"outcome": "absent", "type": {"type": "string"}},
        "a value": {"outcome": "absent", "type": {"type": "null"}, "value": None},
    }
    same = runner.Case(
        "decide-x",
        "decide",
        {},
        {"commands": [{"type": "a"}, {"type": "a"}], "order": "ordered", "match": "subset"},
    )
    assert "the commands in reverse order" not in dict(runner.seeded_wrong_outputs(same))


def test_every_seeded_fault_of_an_eval_case_fails_and_the_stub_passes() -> None:
    expect: JsonObject = {
        "passed": True,
        "metrics": {"m": {"score": "0.5", "passed": True}},
        "record": {"runs": 2, "latency": {"p50": "1ms"}},
        "verdict": "promote",
        "gate": {"result": {"gate": "evaluation", "suites": {"s": True}}, "passes": True},
        "windows": [
            {
                "window": {"start": "2026-03-02T09:00:00Z", "end": "2026-03-02T10:00:00Z"},
                "runs": [],
                "verdict": "wait",
            }
        ],
        "breaches": [],
    }
    given: JsonObject = {"histories": {"r": []}, "observations": {"r": {"latency": 1}}}
    failed: JsonObject = {"passed": False}
    for expected in (expect, failed):
        evaluated = runner.Case("eval-x", "eval", given, expected)
        stub = runner.stub_engine(evaluated)
        assert compare_module.compare("eval", given, expected, stub).passed
        seeds = runner.seeded_wrong_outputs(evaluated)
        assert seeds
        for what, output in seeds:
            assert not compare_module.compare("eval", given, expected, output).passed, what
    names = {
        what
        for what, _ in runner.seeded_wrong_outputs(runner.Case("eval-x", "eval", given, expect))
    }
    assert {
        "the other verdict of the suite",
        "no score record",
        "the score of m changed",
        "the passed of m changed",
        "the runs of the record changed",
        "the latency of the record changed",
        "the verdict changed",
        "the gate changed",
        "the windows changed",
        "the breaches changed",
        "another observation of r",
    } <= names


def test_every_http_case_is_skipped_for_want_of_a_router() -> None:
    sent = runner.Case("http-x", "http", {}, {})
    assert runner.http(sent) == runner.Skip("router not available")


def test_independent_expectations_and_http_self_tests_are_left_out(spec: Path) -> None:
    selftest = spec / "conformance" / "selftest"
    write_case(
        spec,
        case("http-selftest-anything", {"requests": []}, {"responses": []}),
        "selftest",
    )
    nested = selftest / "eval" / "independent" / "eval-independent-x.yaml"
    nested.parent.mkdir(parents=True)
    nested.write_text("not a self-test", encoding="utf-8")
    (nested.parent / "README.md").write_text("notes", encoding="utf-8")
    assert runner.left_out_selftests(selftest) == {
        "eval/independent": "independent expectations, not self-tests",
        "http": "the runner compares no output of an http case",
    }
    assert runner.left_out_selftests(selftest / "missing") == {}
    validator = case_validator(spec)
    assert runner.run_selftests(selftest, validator) == len(selftests())


def case_validator(spec: Path) -> Draft202012Validator:
    """Return the validator of the case format of the release in ``spec``."""
    schema = runner.as_object(
        runner.read_json_file(spec / "conformance" / "case.schema.json"), "case schema"
    )
    return schemas.schema_validator(schema, runner.schema_registry(spec))


def test_the_counts_of_each_type_and_every_skip_are_described() -> None:
    entries = [
        runner.Entry("validation-a", "pass"),
        runner.Entry("eval-b", "skip", {"reason": "not yet"}),
        runner.Entry("eval-c", "fail", {"actual": {}}),
        runner.Entry("http-d", "skip", {"reason": "router not available"}),
    ]
    assert runner.describe(entries) == (
        "4 cases (validation 1, expression 0, decide 0, eval 2, http 1):"
        " pass 1, fail 1, skip 2, error 0"
    )
    assert runner.describe_by_type(entries) == [
        "validation: 1 cases: pass 1, fail 0, skip 0, error 0",
        "expression: 0 cases: pass 0, fail 0, skip 0, error 0",
        "decide: 0 cases: pass 0, fail 0, skip 0, error 0",
        "eval: 2 cases: pass 0, fail 1, skip 1, error 0",
        "http: 1 cases: pass 0, fail 0, skip 1, error 0",
        "skip eval-b: not yet",
        "skip http-d: router not available",
    ]


# --- a later release than the pinned one ----------------------------------------------------


def relax_environment(spec: Path) -> None:
    """Let the environment of the release in ``spec`` have the member ``fictional``."""
    path = spec / "schemas" / "environment.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["$defs"]["spec"]["properties"]["fictional"] = {"type": "boolean"}
    path.write_text(json.dumps(schema), encoding="utf-8")


def test_a_candidate_is_run_with_the_data_of_its_release(spec: Path, tmp_path: Path) -> None:
    fictional: JsonObject = {**ENVIRONMENT, "spec": {"fictional": True}}
    write_case(
        spec,
        case("validation-fictional", {"manifests": {"e.yaml": fictional}}, {"outcome": "valid"}),
    )
    relax_environment(spec)
    output = tmp_path / "result.json"
    assert outcomes(runner.run(spec, output, "0.2.0")) == {"validation-fictional": "fail"}
    entries = runner.run_candidate(spec, output, "0.3.0")
    assert outcomes(entries) == {"validation-fictional": "pass"}
    written = runner.as_object(runner.read_json_file(output), "the result")
    assert written["specVersion"] == "0.3.0"
    # The vendored data is read again once the candidate run is over.
    assert outcomes(runner.run(spec, output, "0.2.0")) == {"validation-fictional": "fail"}


@pytest.mark.parametrize("version", ["0.2.0", "0.1.9", "0.3", "later"])
def test_a_candidate_must_be_later_than_the_pin(spec: Path, tmp_path: Path, version: str) -> None:
    with pytest.raises(runner.RunnerError, match=f"the candidate {version} is not a version later"):
        runner.candidate_release(spec, version)


def test_a_candidate_without_the_index_of_its_schemas_is_refused(spec: Path) -> None:
    (spec / "schemas" / "index.json").unlink()
    with pytest.raises(runner.RunnerError, match="the candidate release cannot be read"):
        runner.candidate_release(spec, "0.3.0")


def only_types(spec: Path, *types: str) -> None:
    """Let the release in ``spec`` have the case types ``types`` alone, and their self-tests."""
    for folder in (spec / "conformance" / "selftest").iterdir():
        if folder.name not in types:
            shutil.rmtree(folder)
    path = spec / "conformance" / "case.schema.json"
    schema = json.loads(path.read_text(encoding="utf-8"))
    schema["anyOf"] = [{"$ref": f"#/$defs/{name}Case"} for name in types]
    path.write_text(json.dumps(schema), encoding="utf-8")


def test_the_case_types_are_those_of_the_case_format() -> None:
    vendored = runner.read_json_file(VENDORED / "conformance" / "case.schema.json")
    assert runner.case_types(vendored) == ["validation", "expression", "decide"]
    typed: JsonObject = {"properties": {"type": {"const": "eval"}}}
    assert runner.case_types({"anyOf": [{"$ref": "#/$defs/e"}], "$defs": {"e": typed}}) == ["eval"]
    broken_schemas: list[JsonValue] = [
        {"anyOf": [{"$ref": "#/$defs/none"}], "$defs": {"e": typed}},
        {"anyOf": [{"$ref": "#/$defs/e"}], "$defs": {"e": {"properties": {"type": {}}}}},
        {"anyOf": [{"$ref": "#/$defs/e"}], "$defs": {"e": {"properties": []}}},
        {"anyOf": [{"$ref": "#/$defs/e"}], "$defs": {"e": {"properties": {"type": 1}}}},
        {"anyOf": [{"$ref": "#/$defs/e"}], "$defs": {"e": True}},
        {"anyOf": [{"$ref": "#/$defs/e"}], "$defs": []},
        {"anyOf": ["#/$defs/e"], "$defs": {"e": typed}},
    ]
    for broken in broken_schemas:
        with pytest.raises(runner.RunnerError, match="a branch of the case schema has no type"):
            runner.case_types(broken)
    empty_schemas: list[JsonValue] = [{}, {"anyOf": []}, {"anyOf": "validation"}]
    for empty in empty_schemas:
        with pytest.raises(runner.RunnerError, match="the case schema lists no case type"):
            runner.case_types(empty)
    with pytest.raises(runner.CaseError, match="the case schema is not an object"):
        runner.case_types([])


def test_a_candidate_is_judged_as_a_claim_as_an_engine() -> None:
    types = ["validation", "eval", "http"]
    entries = [
        runner.Entry("validation-a", "pass"),
        runner.Entry("eval-b", "pass"),
        runner.Entry("http-c", "skip", {"reason": "router not available"}),
        runner.Entry("http-d", "pass"),
    ]
    assert runner.candidate_problems(entries, types) == []
    assert runner.candidate_problems(entries[:2], types) == ["the case type http has no case"]
    assert runner.candidate_problems(entries[1:], types) == ["the case type validation has no case"]
    worse = [
        runner.Entry("eval-e", "skip", {"reason": "not yet"}),
        runner.Entry("validation-f", "fail", {"actual": {}}),
        runner.Entry("http-g", "error", {"message": "broke"}),
        runner.Entry("http-h", "fail", {"actual": {}}),
    ]
    assert runner.candidate_problems(entries + worse, types) == [
        "the case eval-e is skip",
        "the case validation-f is fail",
        "the case http-g is error",
        "the case http-h is fail",
    ]


def test_every_listed_type_has_its_line_also_without_a_case() -> None:
    entries = [runner.Entry("eval-b", "pass"), runner.Entry("other-c", "pass")]
    assert runner.describe_by_type(entries, ["http", "eval"]) == [
        "http: 0 cases: pass 0, fail 0, skip 0, error 0",
        "eval: 1 cases: pass 1, fail 0, skip 0, error 0",
        "other: 1 cases: pass 1, fail 0, skip 0, error 0",
    ]


def test_the_command_line_of_a_candidate(
    spec: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    output = str(tmp_path / "result.json")
    # The case format lists three types, two of which have no case: the run fails.
    assert runner.main([str(spec), output, "--spec-version", "0.3.0", "--candidate"]) == 1
    out = capsys.readouterr().out
    assert "candidate 0.3.0: validation: 1 cases: pass 1, fail 0, skip 0, error 0" in out
    assert "candidate 0.3.0: expression: 0 cases: pass 0, fail 0, skip 0, error 0" in out
    assert "candidate 0.3.0: the case type expression has no case" in out
    assert "candidate 0.3.0: the case type decide has no case" in out
    only_types(spec, "validation")
    assert runner.main([str(spec), output, "--candidate"]) == 1
    assert "--candidate needs the version" in capsys.readouterr().out
    assert runner.main([str(spec), output, "--spec-version", "0.3.0", "--candidate"]) == 0
    out = capsys.readouterr().out
    assert "candidate 0.3.0: validation: 1 cases: pass 1, fail 0, skip 0, error 0" in out
    write_case(
        spec, case("validation-other", {"manifests": {"a.yaml": ENVIRONMENT}}, EXPECT_PENDING)
    )
    assert runner.main([str(spec), output, "--spec-version", "0.3.0", "--candidate"]) == 1
    assert "candidate 0.3.0: validation: 2 cases: pass 1, fail 1" in capsys.readouterr().out
    assert runner.main([str(spec), output, "--spec-version", "0.2.0", "--candidate"]) == 1
    assert "is not a version later than the pinned 0.2.0" in capsys.readouterr().out
    case_schema = spec / "conformance" / "case.schema.json"
    kept = case_schema.read_text(encoding="utf-8")
    case_schema.write_text('{"anyOf": []}', encoding="utf-8")
    assert runner.main([str(spec), output, "--spec-version", "0.3.0", "--candidate"]) == 1
    assert "the case schema lists no case type" in capsys.readouterr().out
    case_schema.write_text(kept, encoding="utf-8")
    shutil.rmtree(spec / "conformance" / "cases")
    assert runner.main([str(spec), output, "--spec-version", "0.3.0", "--candidate"]) == 1
    assert "there is no directory" in capsys.readouterr().out


# --- writing and reading ---------------------------------------------------------------------


def test_numbers_are_written_exactly() -> None:
    value: JsonValue = {
        "big": 10**22,
        "fine": Decimal("0.30000000000000004"),
        "text": 'a "quoted" é\n',
        "flags": [True, False, None, 0],
    }
    assert runner.dump_json(value) == (
        '{"big": 10000000000000000000000, "fine": 0.30000000000000004,'
        ' "text": "a \\"quoted\\" é\\n", "flags": [true, false, null, 0]}'
    )


@pytest.mark.parametrize(
    ("pattern", "text", "matches"),
    [
        ("^[a-z]+$", "abc", True),
        ("^[a-z]+$", "abc\n", False),
        ("^[$a]+$", "$a$", True),
        (r"^\$$", "$", True),
    ],
)
def test_patterns_end_only_at_the_end(pattern: str, text: str, matches: bool) -> None:
    validator = schemas.schema_validator(
        {"type": "string", "pattern": pattern}, runner.schema_registry(VENDORED / "schemas")
    )
    assert (not schemas.schema_errors(validator, text)) is matches


def test_a_pattern_in_data_is_not_rewritten() -> None:
    assert schemas.plain({"const": {"pattern": "a$"}, "pattern": "a$"}, schema=True) == {
        "const": {"pattern": "a$"},
        "pattern": r"a\Z",
    }
    assert schemas.plain([Decimal("1.0"), Decimal("0.5")]) == [1, 0.5]


def test_the_pinned_version_is_read(tmp_path: Path) -> None:
    pin = tmp_path / "spec-release.txt"
    pin.write_text("# a comment\nversion=0.2.0\nurl=\n", encoding="utf-8")
    assert runner.pinned_version(pin) == "0.2.0"
    pin.write_text("version=\n", encoding="utf-8")
    with pytest.raises(runner.RunnerError, match="pins no version"):
        runner.pinned_version(pin)


def test_the_command_line(spec: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    write_valid_alone(spec)
    output = tmp_path / "result.json"
    assert runner.main([str(spec), str(output), "--spec-version", "0.2.0"]) == 0
    out = capsys.readouterr().out
    assert f"self-tests: {len(selftests())} pass with the stub engine" in out
    assert "2 cases (validation 2, expression 0, decide 0): pass 2, fail 0, skip 0, error 0" in out
    assert "static rules: 122 codes, " in out
    shutil.rmtree(spec / "conformance" / "cases")
    assert runner.main([str(spec), str(output), "--spec-version", "0.2.0"]) == 1
    assert "conformance-runner: there is no directory" in capsys.readouterr().out


# --- the gate --------------------------------------------------------------------------------


def write_independent_list(spec: Path, ids: list[str]) -> None:
    """Write the release's ``results/schema-level.json``, an entry for each of ``ids``."""
    entries: list[JsonValue] = [{"id": i, "outcome": "skip", "reason": "x"} for i in ids]
    path = spec / gate.INDEPENDENT_LIST
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(runner.dump_json({"cases": entries}), encoding="utf-8")


def git(directory: Path, *arguments: str) -> str:
    """Run git in ``directory`` with a fixed identity and no hooks; return its output."""
    done = subprocess.run(
        [
            "git",
            "-C",
            str(directory),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.org",
            "-c",
            "core.hooksPath=/dev/null",
            "-c",
            "commit.gpgsign=false",
            *arguments,
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


def commit(directory: Path, message: str = "change") -> None:
    """Commit everything in the repository at ``directory``."""
    git(directory, "add", "--all")
    git(directory, "commit", "--quiet", "--allow-empty", "-m", message)


@pytest.fixture
def gated(spec: Path, tmp_path: Path) -> tuple[Path, Path, Path]:
    """A suite of one passing and one failing case, run; the result, the spec and the list.

    The failing case expects a diagnostic of a rule that is not implemented. The list lies in a
    repository of its own, committed once.
    """
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    write_case(
        spec, case("validation-other", {"manifests": {"a.yaml": ENVIRONMENT}}, EXPECT_PENDING)
    )
    write_independent_list(spec, ["validation-other", "validation-reading-two"])
    result = tmp_path / "result.json"
    runner.run(spec, result, "0.2.0")
    repository = tmp_path / "repository"
    passing = repository / "conformance" / "passing.txt"
    passing.parent.mkdir(parents=True)
    git(repository, "init", "--quiet")
    passing.write_text("# listed\nvalidation-reading-two\n", encoding="utf-8")
    commit(repository)
    return result, spec, passing


def check(gated: tuple[Path, Path, Path], *options: str) -> int:
    result, spec, passing = gated
    return gate.main([str(result), str(spec), str(passing), *options])


def test_the_gate_passes_with_the_passing_case_listed(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    assert check(gated) == 0
    assert capsys.readouterr().out == (
        "conformance-progress: 2 cases: pass 1, fail 1, skip 0, error 0; listed 1;"
        " listed before 1\n"
    )


@pytest.mark.parametrize("text", ["", "# only a comment\n\n"])
def test_the_gate_fails_on_an_empty_list(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], text: str
) -> None:
    gated[2].write_text(text, encoding="utf-8")
    assert check(gated) == 1
    assert "the list of passing cases is empty" in capsys.readouterr().out
    gated[2].unlink()
    assert check(gated) == 1


def test_the_gate_fails_when_a_listed_case_no_longer_passes(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    gated[2].write_text("validation-other\nvalidation-reading-two\n", encoding="utf-8")
    assert check(gated) == 1
    assert "case validation-other is listed as passing and is fail" in capsys.readouterr().out


def test_the_gate_fails_when_a_passing_case_is_removed_from_the_result(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    result = gated[0]
    edit_cases(result, lambda cases: [c for c in cases if at(c, "id") != "validation-reading-two"])
    assert check(gated) == 1
    out = capsys.readouterr().out
    assert "case validation-reading-two of the suite has no entry in the result" in out
    assert "is listed as passing and is missing from the result" in out


def test_the_gate_fails_when_a_case_of_the_suite_is_missing(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    write_case(
        gated[1],
        case("validation-added", {"manifests": {"a.yaml": ENVIRONMENT}}, {"outcome": "valid"}),
    )
    assert check(gated) == 1
    assert "case validation-added of the suite has no entry" in capsys.readouterr().out


def test_the_gate_fails_on_a_listed_case_whose_file_is_malformed(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    result, spec, _ = gated
    path = spec / "conformance" / "cases" / "validation" / "validation-reading-two.yaml"
    path.write_text("formatVersion: [", encoding="utf-8")
    runner.run(spec, result, "0.2.0")
    assert check(gated) == 1
    out = capsys.readouterr().out
    assert "pass 0, fail 1, skip 0, error 1; listed 1" in out
    assert "case validation-reading-two is listed as passing and is error" in out


def test_the_gate_fails_on_repeated_entries_and_ids(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    result, _, passing = gated
    edit_cases(
        result, lambda cases: [*cases, {"id": "validation-other", "outcome": "skip", "reason": "x"}]
    )
    passing.write_text("validation-reading-two\nvalidation-reading-two\n", encoding="utf-8")
    assert check(gated) == 1
    out = capsys.readouterr().out
    assert "case validation-other has more than one entry in the result" in out
    assert "case validation-reading-two is listed more than once" in out


@pytest.mark.parametrize(
    ("text", "cause"),
    [
        ("{", "is not JSON"),
        ('{"cases": 1}', "has no list of cases"),
        ('{"cases": [{"outcome": "pass"}]}', "entry 0 of the result has no id"),
    ],
)
def test_the_gate_fails_on_a_result_it_cannot_read(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], text: str, cause: str
) -> None:
    gated[0].write_text(text, encoding="utf-8")
    assert check(gated) == 1
    assert cause in capsys.readouterr().out
    gated[0].unlink()
    assert check(gated) == 1
    assert "cannot read the result" in capsys.readouterr().out


def test_the_gate_fails_without_a_suite(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    shutil.rmtree(gated[1] / "conformance" / "cases")
    assert check(gated) == 1
    assert "there is no directory" in capsys.readouterr().out
    judged = gate.judge({}, [], ["a"], independent=[], accepted=gate.Accepted())
    assert judged.problems[0] == "the suite has no case"


def test_update_adds_newly_passing_cases(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    gated[2].write_text("", encoding="utf-8")
    assert check(gated, "--update") == 0
    assert "1 newly passing case(s) added" in capsys.readouterr().out
    lines = gated[2].read_text(encoding="utf-8").splitlines()
    assert [line for line in lines if not line.startswith("#")] == ["validation-reading-two"]
    assert check(gated, "--update") == 0
    assert "0 newly passing case(s) added" in capsys.readouterr().out


def test_update_refuses_when_a_listed_case_no_longer_passes(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    text = "validation-other\nvalidation-reading-two\n"
    gated[2].write_text(text, encoding="utf-8")
    assert check(gated, "--update") == 1
    assert "refusing to update" in capsys.readouterr().out
    assert gated[2].read_text(encoding="utf-8") == text


# --- misplaced and broken cases --------------------------------------------------------------


@pytest.mark.parametrize(
    ("place", "named"),
    [
        ("notes.txt", "notes.txt"),
        ("validation/deeper/validation-nested.yaml", "validation/deeper/validation-nested.yaml"),
        ("validation/validation-other.json", "validation/validation-other.json"),
        ("validation/validation-other.yml", "validation/validation-other.yml"),
        ("eval/deeper/eval-one.yaml", "eval/deeper/eval-one.yaml"),
    ],
)
def test_a_misplaced_file_stops_the_run_and_fails_the_gate(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], place: str, named: str
) -> None:
    result, spec, _ = gated
    path = spec / "conformance" / "cases" / place
    path.parent.mkdir(parents=True, exist_ok=True)
    text = runner.dump_json(
        case("validation-nested", {"manifests": {"a.yaml": ENVIRONMENT}}, {"outcome": "valid"})
    )
    path.write_text(text, encoding="utf-8")
    with pytest.raises(runner.RunnerError, match=f"that are not <type>/<id>.yaml: {named}$"):
        runner.run(spec, result, "0.2.0")
    assert runner.main([str(spec), str(result), "--spec-version", "0.2.0"]) == 1
    assert "that are not <type>/<id>.yaml" in capsys.readouterr().out


def test_a_misplaced_self_test_stops_the_run(spec: Path, tmp_path: Path) -> None:
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001))
    (spec / "conformance" / "selftest" / "README.md").write_text("x", encoding="utf-8")
    with pytest.raises(runner.RunnerError, match=r"not <type>/<id>.yaml: README\.md"):
        run(spec, tmp_path)


@pytest.mark.parametrize(
    ("text", "cause"),
    [
        ("formatVersion: [", "cannot read"),
        ('{"formatVersion": 1, "id": "validation-broken"}', "the case format rejects the case"),
    ],
)
def test_an_unreadable_or_invalid_case_fails_the_gate(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], text: str, cause: str
) -> None:
    result, spec, _ = gated
    write_independent_list(
        spec, ["validation-broken", "validation-other", "validation-reading-two"]
    )
    path = spec / "conformance" / "cases" / "validation" / "validation-broken.yaml"
    path.write_text(text, encoding="utf-8")
    entries = runner.run(spec, result, "0.2.0")
    assert cause in str(next(e for e in entries if e.id == "validation-broken").detail)
    assert check(gated) == 1
    out = capsys.readouterr().out
    assert "pass 1, fail 1, skip 0, error 1; listed 1" in out
    assert out.endswith("\n  case validation-broken has the outcome error\n")


def test_the_gate_fails_on_an_error_entry_of_an_unlisted_case(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    edit_cases(
        gated[0],
        lambda cases: [
            {"id": "validation-other", "outcome": "error", "message": "x"}
            if at(c, "id") == "validation-other"
            else c
            for c in cases
        ],
    )
    assert check(gated) == 1
    assert capsys.readouterr().out.endswith("\n  case validation-other has the outcome error\n")


def test_the_gate_cross_checks_the_suite_with_the_independent_list(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    result, spec, _ = gated
    write_independent_list(spec, ["validation-gone", "validation-reading-two"])
    assert check(gated) == 1
    out = capsys.readouterr().out
    assert (
        "case validation-other of the suite is not in conformance/results/schema-level.json" in out
    )
    assert (
        "case validation-gone of conformance/results/schema-level.json is not in the suite" in out
    )
    # A case removed from cases/ and from the result is noticed only by the independent list.
    write_independent_list(spec, ["validation-other", "validation-reading-two"])
    (spec / "conformance" / "cases" / "validation" / "validation-other.yaml").unlink()
    edit_cases(result, lambda cases: [c for c in cases if at(c, "id") != "validation-other"])
    assert check(gated) == 1
    assert capsys.readouterr().out.endswith(
        "\n  case validation-other of conformance/results/schema-level.json is not in the suite\n"
    )


def test_the_gate_fails_on_an_entry_for_no_case_of_the_suite(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    edit_cases(gated[0], lambda cases: [*cases, {"id": "validation-x", "outcome": "pass"}])
    assert check(gated) == 1
    assert "the result has an entry for validation-x, which is not a case of the suite" in (
        capsys.readouterr().out
    )


@pytest.mark.parametrize("text", [None, "{", '{"cases": []}'])
def test_the_gate_fails_without_an_independent_list(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str], text: str | None
) -> None:
    path = gated[1] / gate.INDEPENDENT_LIST
    if text is None:
        path.unlink()
    else:
        path.write_text(text, encoding="utf-8")
    assert check(gated) == 1
    assert "conformance-progress: cannot cross-check the suite: " in capsys.readouterr().out


# --- the list only grows ---------------------------------------------------------------------


@pytest.fixture
def two_passing(gated: tuple[Path, Path, Path]) -> tuple[Path, Path, Path]:
    """The suite of ``gated`` with a second passing case, listed and committed."""
    result, spec, passing = gated
    write_case(spec, reading_case("validation-reading-bytes", TWO_DOCUMENTS, EXPECT_PGV001))
    write_independent_list(
        spec, ["validation-other", "validation-reading-bytes", "validation-reading-two"]
    )
    runner.run(spec, result, "0.2.0")
    passing.write_text("validation-reading-bytes\nvalidation-reading-two\n", encoding="utf-8")
    commit(passing.parent.parent)
    return gated


def regress(gated: tuple[Path, Path, Path]) -> None:
    """Make validation-reading-two fail and remove it from the list, in the same change."""
    result, spec, passing = gated
    expect: JsonObject = {
        "outcome": "invalid",
        "diagnostics": [{"code": "PGV002", "pointer": "", "source": "bad.yaml"}],
    }
    write_case(spec, reading_case("validation-reading-two", TWO_DOCUMENTS, expect))
    runner.run(spec, result, "0.2.0")
    passing.write_text("validation-reading-bytes\n", encoding="utf-8")


REMOVED_WITHOUT_REASON = (
    "case validation-reading-two was listed as passing before and is no longer listed; a case"
    " leaves the list only with a reason in passing-removed.txt"
)


def test_a_case_removed_from_the_list_as_it_regresses_fails_the_gate(
    two_passing: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    regress(two_passing)
    assert check(two_passing) == 1
    out = capsys.readouterr().out
    assert "pass 1, fail 2, skip 0, error 0; listed 1; listed before 2" in out
    assert out.endswith(f"\n  {REMOVED_WITHOUT_REASON}\n")
    # Committed, on the branch or on the default branch alike: the history still lists it.
    commit(two_passing[2].parent.parent)
    assert check(two_passing) == 1
    assert capsys.readouterr().out.endswith(f"\n  {REMOVED_WITHOUT_REASON}\n")


def test_a_case_removed_with_a_reason_leaves_the_list(
    two_passing: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    regress(two_passing)
    removals = two_passing[2].with_name("passing-removed.txt")
    removals.write_text(
        "# removals\nvalidation-reading-two the case now cites a rule the engine lacks\n",
        encoding="utf-8",
    )
    assert check(two_passing) == 0
    assert "listed 1; listed before 2\n" in capsys.readouterr().out
    commit(two_passing[2].parent.parent)
    assert check(two_passing) == 0


@pytest.mark.parametrize(
    ("text", "problem"),
    [
        (
            "validation-reading-two\n",
            "the removal of case validation-reading-two in passing-removed.txt gives no reason",
        ),
        (
            "validation-reading-two  \n",
            "the removal of case validation-reading-two in passing-removed.txt gives no reason",
        ),
        (
            "validation-reading-two a reason\nvalidation-reading-two again\n",
            "the removal of case validation-reading-two is given more than once in"
            " passing-removed.txt",
        ),
        (
            "validation-reading-two a reason\nvalidation-never a reason\n",
            "case validation-never is removed in passing-removed.txt and was never listed as"
            " passing",
        ),
        (
            "validation-reading-two a reason\nvalidation-reading-bytes a reason\n",
            "case validation-reading-bytes is listed as passing and removed in passing-removed.txt",
        ),
    ],
)
def test_a_removal_that_does_not_hold_fails_the_gate(
    two_passing: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
    text: str,
    problem: str,
) -> None:
    regress(two_passing)
    two_passing[2].with_name("passing-removed.txt").write_text(text, encoding="utf-8")
    assert check(two_passing) == 1
    assert f"\n  {problem}\n" in capsys.readouterr().out


def test_removals_may_be_named_elsewhere(
    two_passing: tuple[Path, Path, Path], tmp_path: Path
) -> None:
    regress(two_passing)
    removals = tmp_path / "removals.txt"
    removals.write_text("validation-reading-two a reason\n", encoding="utf-8")
    assert check(two_passing) == 1
    assert check(two_passing, "--removals", str(removals)) == 0


def test_a_case_listed_on_a_merged_branch_stays_listed(
    two_passing: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    repository = two_passing[2].parent.parent
    git(repository, "checkout", "--quiet", "-b", "side", "HEAD~1")
    two_passing[2].write_text("validation-reading-two\nvalidation-other\n", encoding="utf-8")
    commit(repository, "list a case on a side branch")
    git(repository, "checkout", "--quiet", "-")
    git(repository, "merge", "--quiet", "--strategy=ours", "-m", "merge", "side")
    assert check(two_passing) == 1
    out = capsys.readouterr().out
    assert "case validation-other was listed as passing before and is no longer listed" in out


def test_update_does_not_add_a_removed_case(
    two_passing: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    passing = two_passing[2]
    passing.write_text("validation-reading-bytes\n", encoding="utf-8")
    passing.with_name("passing-removed.txt").write_text(
        "validation-reading-two a reason\n", encoding="utf-8"
    )
    assert check(two_passing, "--update") == 0
    assert "0 newly passing case(s) added" in capsys.readouterr().out
    assert gate.read_passing(passing) == ["validation-reading-bytes"]


def test_the_gate_fails_outside_a_repository(
    gated: tuple[Path, Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result, spec, passing = gated
    elsewhere = tmp_path / "elsewhere" / "passing.txt"
    elsewhere.parent.mkdir()
    shutil.copy(passing, elsewhere)
    assert gate.main([str(result), str(spec), str(elsewhere)]) == 1
    assert "is not in a git repository, so what was listed before cannot be read" in (
        capsys.readouterr().out
    )


def test_the_gate_fails_in_a_shallow_clone(
    two_passing: tuple[Path, Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result, spec, passing = two_passing
    repository = passing.parent.parent
    clone = tmp_path / "clone"
    git(tmp_path, "clone", "--quiet", "--depth", "1", repository.as_uri(), str(clone))
    shallow = clone / "conformance" / "passing.txt"
    assert gate.main([str(result), str(spec), str(shallow)]) == 1
    assert "the clone is shallow, so what was listed before cannot be read" in (
        capsys.readouterr().out
    )


def test_a_repository_without_a_commit_lists_nothing_before(
    gated: tuple[Path, Path, Path], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    result, spec, passing = gated
    fresh = tmp_path / "fresh"
    git(tmp_path, "init", "--quiet", str(fresh))
    listed = fresh / "passing.txt"
    shutil.copy(passing, listed)
    assert gate.main([str(result), str(spec), str(listed)]) == 0
    assert "listed 1; listed before 0\n" in capsys.readouterr().out


# --- exact numbers in the case format --------------------------------------------------------


@pytest.mark.parametrize(
    ("version", "outcome"),
    [
        (Decimal("1"), "pass"),
        (Decimal("1.0"), "pass"),
        (Decimal("1E0"), "pass"),
        (Decimal("1.00000000000000001"), "error"),
        (Decimal("0.99999999999999999"), "error"),
    ],
)
def test_a_case_is_validated_with_its_exact_numbers(
    spec: Path, tmp_path: Path, version: Decimal, outcome: str
) -> None:
    data = reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001)
    data["formatVersion"] = version
    write_case(spec, data)
    write_valid_alone(spec)
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-two": outcome, VALID_ALONE: "pass"}
    if outcome == "error":
        assert "the case format rejects the case" in str(entries[0].detail["message"])


@pytest.mark.parametrize(
    ("value", "integer"),
    [
        (Decimal("2"), True),
        (Decimal("2.000"), True),
        (Decimal("2E0"), True),
        (Decimal("2E+3"), True),
        (Decimal("2.00000000000000001"), False),
        (Decimal("2.5"), False),
    ],
)
def test_an_integer_is_an_integral_number(value: Decimal, integer: bool) -> None:
    validator = schemas.schema_validator({"type": "integer", "minimum": 0, "maximum": 2000})
    assert (not schemas.schema_errors(validator, value)) is integer
    assert not schemas.schema_errors(schemas.schema_validator({"type": "number"}), value)


def test_numbers_are_compared_with_their_exact_values() -> None:
    at_most_two = schemas.schema_validator({"maximum": 2})
    assert not schemas.schema_errors(at_most_two, Decimal("2.000"))
    assert schemas.schema_errors(at_most_two, Decimal("2.00000000000000001"))
    one = schemas.schema_validator({"const": 1})
    assert not schemas.schema_errors(one, Decimal("1E0"))
    assert schemas.schema_errors(one, Decimal("1.00000000000000001"))


# --- expression cases ------------------------------------------------------------------------

INPUT: JsonObject = {
    "input": {
        "type": {
            "type": "object",
            "properties": {"n": {"type": "integer"}, "note": {"type": "string"}},
            "required": ["n"],
            "additionalProperties": False,
        },
        "value": {"n": 4},
    }
}


def expression_case(given: JsonObject) -> runner.Case:
    return runner.Case("expression-x", "expression", {"language": "cel", **given}, {})


@pytest.mark.parametrize(
    ("given", "output"),
    [
        (
            {"expression": "input.n * 2", "variables": INPUT},
            {"outcome": "value", "value": 8, "type": {"type": "integer"}},
        ),
        (
            {"expression": "${ input.note }", "form": "member", "variables": INPUT},
            {"outcome": "absent", "type": {"type": "string"}},
        ),
        (
            {"expression": "Count: ${ input.n }", "form": "manifest-string", "variables": INPUT},
            {"outcome": "value", "value": "Count: 4", "type": {"type": "string"}},
        ),
        ({"expression": "input.n / 0", "variables": INPUT}, {"outcome": "evaluation-error"}),
        ({"expression": "input.m", "variables": INPUT}, {"outcome": "type-error"}),
        ({"expression": "1 +"}, {"outcome": "type-error"}),
    ],
)
def test_an_expression_is_checked_then_evaluated(given: JsonObject, output: JsonObject) -> None:
    handled = runner.expression(expression_case(given))
    assert isinstance(handled, runner.Output)
    actual = handled.actual
    if output["outcome"] in ("type-error", "evaluation-error"):
        assert actual["outcome"] == output["outcome"]
        reported = actual["diagnostics"]
        assert isinstance(reported, list)
        assert reported
        assert all(str(at(d, "code")).startswith("PGX") for d in reported)
    else:
        assert actual == output


def test_an_expression_in_another_language_is_skipped() -> None:
    case_ = runner.Case("expression-x", "expression", {"language": "jq", "expression": "."}, {})
    assert runner.expression(case_) == runner.Skip(
        "the expression language 'jq' is not implemented"
    )


def test_an_expression_of_an_unknown_form_is_refused() -> None:
    with pytest.raises(runner.CaseError, match=r'at "/form": .*"text" is not one of'):
        runner.expression(expression_case({"expression": "1", "form": "text"}))


DATE_OF_NO_LENGTH: JsonObject = {"type": "string", "format": "date", "maxLength": 0}
# A repetition counted above 200 is not decided, so this pattern is not assignable to itself.
UNDECIDED_PATTERN: JsonObject = {"type": "string", "pattern": "^a{300}$"}


@pytest.mark.parametrize(
    ("left", "right", "equivalent"),
    [
        ({"type": "integer"}, {"type": "integer"}, True),
        ({"type": "integer"}, {"type": "integer", "description": "a count"}, True),
        ({"type": "string", "enum": ["a"]}, {"type": "string", "const": "a"}, True),
        ({"type": "integer"}, {"type": "number"}, False),
        ({"type": "number"}, {"type": "integer"}, False),
        ({"$ref": "#/$defs/missing"}, {"type": "string"}, False),
        # Outside the profile: equal as JSON, but no type of the profile.
        ({"$ref": "#/$defs/missing"}, {"$ref": "#/$defs/missing"}, False),
        ({"type": "object"}, {"type": "object"}, False),
        # Outside the profile, and each assignable to the other if ``not`` were ignored.
        ({"type": "integer", "not": {"const": 5}}, {"type": "integer"}, False),
        # In the profile and equal as JSON, but the profile does not find it assignable to itself.
        (UNDECIDED_PATTERN, UNDECIDED_PATTERN, False),
        # A finite part of the source holds only the values the source admits: no empty date.
        (DATE_OF_NO_LENGTH, DATE_OF_NO_LENGTH, True),
    ],
)
def test_types_are_equivalent_when_each_is_assignable_to_the_other(
    left: JsonValue, right: JsonValue, equivalent: bool
) -> None:
    assert compare_module.types_equivalent(left, right) is equivalent
    assert compare_module.types_equivalent(right, left) is equivalent


AFTER_ALIQUOTS: JsonObject = {
    "language": "cel",
    "expression": "input.aliquots + 1",
    "variables": {
        "input": {
            "type": {
                "type": "object",
                "properties": {"aliquots": {"type": "integer", "minimum": 1, "maximum": 9}},
                "required": ["aliquots"],
                "additionalProperties": False,
            },
            "value": {"aliquots": 3},
        }
    },
}


def reported_entry(
    spec: Path, given: JsonObject, expect: JsonObject, output: JsonObject
) -> runner.Entry:
    """Run a case of ``given`` and ``expect`` against an engine that reports ``output``."""
    path = write_case(spec, case("expression-reported", given, expect))
    schema = runner.as_object(runner.read_json_file(spec / "conformance" / "case.schema.json"), "")
    validator = schemas.schema_validator(schema, runner.schema_registry(spec))
    return runner.run_case(path, "expression", validator, runner_giving(output))


def test_a_reported_type_outside_the_profile_fails_the_case(spec: Path) -> None:
    expect: JsonObject = {"outcome": "value", "value": 4, "type": {"type": "integer"}}
    right = reported_entry(spec, AFTER_ALIQUOTS, expect, expect)
    assert right.outcome == "pass"
    wrong: JsonObject = {**expect, "type": {"type": "integer", "not": {"const": 5}}}
    entry = reported_entry(spec, AFTER_ALIQUOTS, expect, wrong)
    assert entry.outcome == "fail"
    message = str(entry.detail["message"])
    assert "the type is not a profile schema: the meta-schema of the profile rejects it" in message
    assert "the expected type" not in message


def test_a_reported_type_the_code_rules_of_the_profile_reject_fails_the_case(spec: Path) -> None:
    expect: JsonObject = {"outcome": "value", "value": 4, "type": {"type": "integer"}}
    wrong: JsonObject = {**expect, "type": {"$ref": "#/$defs/missing"}}
    entry = reported_entry(spec, AFTER_ALIQUOTS, expect, wrong)
    assert entry.outcome == "fail"
    assert "the type is not a profile schema: PGV" in str(entry.detail["message"])


def test_a_type_equal_to_the_expected_one_passes_only_when_equivalent(spec: Path) -> None:
    given: JsonObject = {"language": "cel", "expression": "${input.day}", "form": "member"}
    expect: JsonObject = {"outcome": "absent", "type": UNDECIDED_PATTERN}
    entry = reported_entry(spec, given, expect, expect)
    assert entry.outcome == "fail"
    message = str(entry.detail["message"])
    assert "the type is not assignable to the expected type: " in message
    assert "the expected type is not assignable to the type: " in message
    assert "not a profile schema" not in message


def test_an_expression_case_passes_with_an_equivalent_type(spec: Path, tmp_path: Path) -> None:
    write_case(
        spec,
        case(
            "expression-equivalent",
            {"language": "cel", "expression": "'a'"},
            {"outcome": "value", "value": "a", "type": {"type": "string", "description": "text"}},
        ),
    )
    write_case(
        spec,
        case(
            "expression-other-type",
            {"language": "cel", "expression": "1"},
            {"outcome": "value", "value": 1, "type": {"type": "number"}},
        ),
    )
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"expression-equivalent": "pass", "expression-other-type": "fail"}


# --- the embedded manifests of a reading case ------------------------------------------------


@pytest.mark.parametrize(
    ("manifests", "outcome"),
    [
        ({"environments/bench.yaml": ENVIRONMENT}, "pass"),
        ({"environments/elsewhere.yaml": ENVIRONMENT}, "pass"),
        # No manifest: the case format asks for one at least, so the engine refuses the case.
        ({}, "error"),
        # Not an object: the envelope rejects it, and that is reported beside the file's PGV001.
        ({"environments/bench.yaml": None}, "fail"),
        ({"environments/bench.yaml": {**ENVIRONMENT, "metadata": {"name": "cold-room"}}}, "pass"),
        # Two environments of one name: each is reported, which the case does not expect.
        (
            {"environments/bench.yaml": ENVIRONMENT, "environments/cold.yaml": ENVIRONMENT},
            "fail",
        ),
        (
            {
                "environments/bench.yaml": ENVIRONMENT,
                "environments/cold.yaml": {**ENVIRONMENT, "metadata": {"name": "cold"}},
            },
            "pass",
        ),
    ],
)
def test_a_reading_case_is_decided_by_every_rule(
    spec: Path, tmp_path: Path, manifests: JsonObject, outcome: str
) -> None:
    data = reading_case("validation-reading-two", TWO_DOCUMENTS, EXPECT_PGV001)
    data["given"] = {"manifests": manifests, "files": {"bad.yaml": TWO_DOCUMENTS}}
    write_case(spec, data)
    entries, _ = run(spec, tmp_path)
    assert outcomes(entries) == {"validation-reading-two": outcome}


# --- a refused update leaves the list as it was ----------------------------------------------


def add_entry(entry: JsonObject) -> Callable[[tuple[Path, Path, Path]], None]:
    def change(gated: tuple[Path, Path, Path]) -> None:
        edit_cases(gated[0], lambda cases: [*cases, entry])

    return change


def make_error(gated: tuple[Path, Path, Path]) -> None:
    edit_cases(
        gated[0],
        lambda cases: [
            {"id": "validation-other", "outcome": "error", "message": "x"}
            if at(c, "id") == "validation-other"
            else c
            for c in cases
        ],
    )


def unlist_the_independent_case(gated: tuple[Path, Path, Path]) -> None:
    write_independent_list(gated[1], ["validation-reading-two"])


def drop_from_the_list(gated: tuple[Path, Path, Path]) -> None:
    gated[2].write_text("# nothing listed\n", encoding="utf-8")
    edit_cases(
        gated[0],
        lambda cases: [
            {"id": "validation-reading-two", "outcome": "skip", "reason": "x"}
            if at(c, "id") == "validation-reading-two"
            else c
            for c in cases
        ],
    )


def unreasoned_removal(gated: tuple[Path, Path, Path]) -> None:
    gated[2].with_name("passing-removed.txt").write_text("validation-other\n", encoding="utf-8")


def unreadable_result(gated: tuple[Path, Path, Path]) -> None:
    gated[0].write_text("{", encoding="utf-8")


@pytest.mark.parametrize(
    ("change", "cause"),
    [
        (
            add_entry({"id": "validation-elsewhere", "outcome": "pass"}),
            "the result has an entry for validation-elsewhere, which is not a case of the suite",
        ),
        (make_error, "case validation-other has the outcome error"),
        (
            unlist_the_independent_case,
            "case validation-other of the suite is not in conformance/results/schema-level.json",
        ),
        (drop_from_the_list, "case validation-reading-two was listed as passing before"),
        (unreasoned_removal, "the removal of case validation-other in passing-removed.txt"),
        (unreadable_result, "is not JSON"),
    ],
)
def test_a_refused_update_leaves_the_list_byte_for_byte(
    gated: tuple[Path, Path, Path],
    capsys: pytest.CaptureFixture[str],
    change: Callable[[tuple[Path, Path, Path]], None],
    cause: str,
) -> None:
    passing = gated[2]
    change(gated)
    before = passing.read_bytes()
    files = sorted(p.name for p in passing.parent.iterdir())
    assert check(gated, "--update") == 1
    out = capsys.readouterr().out
    assert cause in out
    assert "newly passing case(s) added" not in out
    assert passing.read_bytes() == before
    assert sorted(p.name for p in passing.parent.iterdir()) == files


def test_an_update_writes_the_whole_list_once(
    gated: tuple[Path, Path, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    passing = gated[2]
    passing.write_text("# old header\n", encoding="utf-8")
    assert check(gated, "--update") == 0
    assert "1 newly passing case(s) added" in capsys.readouterr().out
    assert passing.read_text(encoding="utf-8") == gate.HEADER + "validation-reading-two\n"
    assert [p.name for p in passing.parent.iterdir()] == ["passing.txt"]
