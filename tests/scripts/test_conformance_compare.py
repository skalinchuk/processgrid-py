"""The comparator of conformance results, on its own: the edges the corpus does not reach.

The corpus in ``tests/corpus/comparator`` holds the counterexamples written from the
specification; these tests pin what the comparator does with output of the wrong shape, with an
equivalence of types handed to it, and with pairings that need a search.
"""

import json
from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from conformance_compare import (
    Checks,
    Data,
    compare,
    compare_decide,
    compare_expression,
    contains,
    exact,
    json_equal,
    json_problems,
    manifest_names,
    matches,
)
from processgrid.core.documents import JsonObject, JsonValue

json_values = st.recursive(
    st.none()
    | st.booleans()
    | st.integers()
    | st.decimals(allow_nan=False, allow_infinity=False)
    | st.text(),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(), inner, max_size=3),
    max_leaves=10,
)


@given(json_values)
def test_every_value_equals_and_contains_itself(value: JsonValue) -> None:
    assert json_equal(value, value)
    assert contains(value, value)


@given(json_values, json_values)
def test_equality_is_symmetric(left: JsonValue, right: JsonValue) -> None:
    assert json_equal(left, right) == json_equal(right, left)


@pytest.mark.parametrize(
    ("left", "right"),
    [(True, 1), (False, 0), (None, False), ("1", 1), ([], {}), ([1], 1), ({"a": 1}, [1])],
)
def test_values_of_different_types_are_never_equal(left: JsonValue, right: JsonValue) -> None:
    assert not json_equal(left, right)
    assert not json_equal(right, left)


def test_numbers_are_equal_by_their_value() -> None:
    assert json_equal(Decimal("1.0e+22"), 10**22)
    assert json_equal(Decimal("-0.0"), 0)
    assert not json_equal(Decimal("0.1"), Decimal("0.10000000000000000001"))


def test_containment_needs_every_expected_member_at_any_depth() -> None:
    assert contains({"a": {"b": 1, "c": 2}, "d": 3}, {"a": {"b": Decimal("1.0")}})
    assert not contains({"a": {"c": 2}}, {"a": {"b": 1}})
    assert not contains([{"a": 1}], {"a": 1})
    assert not contains({"a": 1}, 1)


def test_a_diagnostic_without_source_with_several_manifests_matches_nothing() -> None:
    expected: JsonObject = {"code": "PGZ001", "pointer": ""}
    reported: JsonObject = {"code": "PGZ001", "pointer": "", "severity": "error"}
    assert matches(expected, reported, ["only.yaml"])
    assert not matches(expected, reported, ["a.yaml", "b.yaml"])
    assert not matches({**expected, "source": "a.yaml"}, reported, ["a.yaml", "b.yaml"])
    assert matches({**expected, "source": "a.yaml"}, {**reported, "source": "a.yaml"}, ["a.yaml"])


def test_a_reported_code_or_pointer_that_is_no_string_matches_nothing() -> None:
    expected: JsonObject = {"code": "PGZ001", "pointer": ""}
    assert not matches(expected, {"pointer": ""}, ["a.yaml"])
    assert not matches(expected, {"code": "PGZ001"}, ["a.yaml"])


def test_files_count_among_the_documents_a_source_names() -> None:
    given_data: JsonObject = {"manifests": {"a.yaml": {}}, "files": {"b.yaml": "x: 1\n"}}
    assert manifest_names(given_data) == ["a.yaml", "b.yaml"]
    expect: JsonObject = {"outcome": "invalid", "diagnostics": [{"code": "PGV001", "pointer": ""}]}
    actual: JsonObject = {"diagnostics": [{"code": "PGV001", "pointer": "", "severity": "error"}]}
    # Two documents, so neither the expectation nor the report without a source names one.
    verdict = compare("validation", given_data, expect, actual)
    assert not verdict.passed
    assert "not reported: PGV001 at ''" in verdict.message


def test_a_validation_failure_names_every_cause() -> None:
    expect: JsonObject = {"outcome": "valid", "diagnostics": [{"code": "PGZ002", "pointer": "/a"}]}
    reported: JsonObject = {
        "code": "PGZ001",
        "pointer": "",
        "source": "a.yaml",
        "severity": "error",
    }
    actual: JsonObject = {"outcome": "invalid", "diagnostics": [{**reported, "message": "m"}]}
    verdict = compare("validation", {"manifests": {"a.yaml": {}}}, expect, actual)
    assert verdict.message == (
        "the case expects validity and an error was reported: PGZ001 at '' in a.yaml (error); "
        "not reported: PGZ002 at '/a'; "
        "reported and not expected: PGZ001 at '' in a.yaml (error)"
    )


def test_types_are_compared_by_the_equivalence_handed_in() -> None:
    expect: JsonObject = {"outcome": "value", "value": 1, "type": {"type": "integer"}}
    actual: JsonObject = {
        "outcome": "value",
        "value": 1,
        "type": {"type": "integer", "minimum": -(10**30)},
    }
    assert not compare("expression", {}, expect, actual).passed
    assert compare_expression(expect, actual, lambda left, right: []).passed
    verdict = compare_expression(expect, actual, lambda left, right: ["seeded"])
    assert not verdict.passed
    assert verdict.message.endswith("is not equivalent to {'type': 'integer'}: seeded")


@pytest.mark.parametrize(
    "actual",
    [
        {"outcome": "value", "type": {"type": "integer"}},
        {"outcome": "value", "value": 1},
        {"outcome": "absent", "value": 1, "type": {"type": "integer"}},
    ],
)
def test_an_expression_output_lacking_a_member_fails(actual: JsonObject) -> None:
    expect: JsonObject = {"outcome": actual["outcome"], "type": {"type": "integer"}}
    if actual["outcome"] == "value":
        expect["value"] = 1
    assert not compare("expression", {}, expect, actual).passed


def test_an_error_code_must_be_a_string_among_the_diagnostics() -> None:
    expect: JsonObject = {"outcome": "type-error", "code": "PGZ101"}
    assert not compare("expression", {}, expect, {"outcome": "type-error"}).passed
    actual: JsonObject = {"outcome": "type-error", "diagnostics": [{"code": 101}, "PGZ101"]}
    assert not compare("expression", {}, expect, actual).passed


def test_an_unordered_pairing_is_searched_for() -> None:
    a: JsonObject = {"type": "t", "step": "a"}
    b: JsonObject = {"type": "t", "step": "b"}
    expect: JsonObject = {
        "commands": [{"type": "t"}, a, b],
        "order": "unordered",
        "match": "subset",
    }
    assert compare_decide(expect, {"commands": [a, b, {"type": "t", "step": "c"}]}).passed
    assert compare_decide(expect, {"commands": [b, a, b]}).passed
    assert not compare_decide(expect, {"commands": [a, a, a]}).passed


def test_commands_that_are_no_list_fail() -> None:
    expect: JsonObject = {"commands": [], "order": "ordered"}
    assert not compare_decide(expect, {"commands": None}).passed
    assert not compare_decide(expect, {}).passed


def test_an_unknown_case_type_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown case type 'http'"):
        compare("http", {}, {}, {})


# --- malformed output ------------------------------------------------------------------------

ONE_MANIFEST: JsonObject = {"manifests": {"a.yaml": {}}}
WELL_FORMED: JsonObject = {"code": "PGV010", "pointer": "/x", "severity": "warning", "message": "m"}


@pytest.mark.parametrize(
    ("actual", "cause"),
    [
        ({"outcome": "valid"}, "the diagnostics are not a list"),
        ({"outcome": "valid", "diagnostics": "oops"}, "the diagnostics are not a list"),
        ({"outcome": "valid", "diagnostics": ["PGV010 error"]}, "diagnostic 0: $: 'PGV010 error'"),
        (
            {"outcome": "valid", "diagnostics": [{"code": "PGV010", "pointer": "/x"}]},
            "diagnostic 0: $: 'message' is a required property",
        ),
        (
            {"outcome": "valid", "diagnostics": [{**WELL_FORMED, "severity": "ERROR"}]},
            "diagnostic 0: $.severity: 'ERROR' is not one of",
        ),
        (
            {"outcome": "valid", "diagnostics": [{**WELL_FORMED, "code": "PGV010\n"}]},
            "diagnostic 0: $.code",
        ),
        (
            {"outcome": "valid", "diagnostics": [{**WELL_FORMED, "pointer": "x"}]},
            "diagnostic 0: $.pointer",
        ),
        (
            {"outcome": "valid", "diagnostics": [{**WELL_FORMED, "colour": "red"}]},
            "diagnostic 0: $: Additional properties are not allowed",
        ),
        ({"diagnostics": [WELL_FORMED]}, "the outcome None is not 'valid' or 'invalid'"),
        ({"outcome": "VALID", "diagnostics": []}, "the outcome 'VALID' is not 'valid' or"),
    ],
)
def test_a_malformed_validation_output_never_passes(actual: JsonObject, cause: str) -> None:
    verdict = compare("validation", ONE_MANIFEST, {"outcome": "valid"}, actual)
    assert not verdict.passed
    assert verdict.message.startswith("the output is malformed: ")
    assert cause in verdict.message


def test_a_well_formed_validation_output_is_compared_by_the_rules() -> None:
    actual: JsonObject = {"outcome": "valid", "diagnostics": [WELL_FORMED]}
    expect: JsonObject = {"outcome": "valid", "additionalDiagnostics": "allowed"}
    assert compare("validation", ONE_MANIFEST, expect, actual).passed
    assert compare(
        "validation", ONE_MANIFEST, expect, {"outcome": "valid", "diagnostics": []}
    ).passed
    info: JsonObject = {**WELL_FORMED, "severity": "info", "source": "a.yaml", "expected": [1]}
    assert compare(
        "validation", ONE_MANIFEST, {"outcome": "valid"}, {**actual, "diagnostics": [info]}
    ).passed


def test_the_rules_still_name_their_causes_beside_a_malformed_output() -> None:
    expect: JsonObject = {"outcome": "invalid", "diagnostics": [{"code": "PGZ001", "pointer": ""}]}
    verdict = compare("validation", ONE_MANIFEST, expect, {"outcome": "invalid"})
    assert verdict.message == (
        "the output is malformed: the diagnostics are not a list; "
        "the case expects invalidity and no error was reported; "
        "not reported: PGZ001 at ''"
    )


def test_the_diagnostic_schema_is_handed_in() -> None:
    actual: JsonObject = {"outcome": "valid", "diagnostics": [{"code": "anything"}]}
    assert compare(
        "validation", ONE_MANIFEST, {"outcome": "valid"}, actual, Checks(diagnostic=lambda d: [])
    ).passed
    refused = compare(
        "validation",
        ONE_MANIFEST,
        {"outcome": "valid"},
        actual,
        Checks(diagnostic=lambda d: ["no"]),
    )
    assert refused.message == "the output is malformed: diagnostic 0: no"


@pytest.mark.parametrize(
    ("actual", "cause"),
    [
        ({"value": 1, "type": {"type": "integer"}}, "the outcome None is not one of"),
        ({"outcome": "VALUE", "value": 1, "type": {"type": "integer"}}, "the outcome 'VALUE'"),
        ({"outcome": "value", "type": {"type": "integer"}}, "there is no value"),
        ({"outcome": "value", "value": 1}, "the type is not a schema"),
        ({"outcome": "value", "value": 1, "type": "integer"}, "the type is not a schema"),
        ({"outcome": "absent"}, "the type is not a schema"),
        ({"outcome": "type-error"}, "neither a code nor a list of diagnostics"),
        ({"outcome": "type-error", "code": 101}, "the code 101 is not a string"),
        ({"outcome": "type-error", "diagnostics": {}}, "the diagnostics are not a list"),
        ({"outcome": "type-error", "diagnostics": ["PGZ101"]}, "diagnostic 0 is not an object"),
        ({"outcome": "type-error", "diagnostics": [{"code": 1}]}, "diagnostic 0 has no code"),
    ],
)
def test_a_malformed_expression_output_never_passes(actual: JsonObject, cause: str) -> None:
    verdict = compare(
        "expression", {}, {"outcome": "value", "value": 1, "type": {"type": "integer"}}, actual
    )
    assert not verdict.passed
    assert verdict.message.startswith("the output is malformed: ")
    assert cause in verdict.message


def test_an_error_with_a_malformed_extra_diagnostic_never_passes() -> None:
    expect: JsonObject = {"outcome": "type-error", "code": "PGZ101"}
    good: JsonObject = {"outcome": "type-error", "code": "PGZ101"}
    assert compare("expression", {}, expect, good).passed
    assert compare("expression", {}, expect, {**good, "diagnostics": [{"code": "PGZ102"}]}).passed
    absent: JsonObject = {"outcome": "absent", "type": {"type": "null"}}
    assert compare("expression", {}, absent, absent).passed
    verdict = compare("expression", {}, expect, {**good, "diagnostics": [{}]})
    assert verdict.message == "the output is malformed: diagnostic 0 has no code"


@pytest.mark.parametrize(
    ("actual", "cause"),
    [
        ({"commands": None}, "the commands are not a list"),
        ({"commands": [["t"]]}, "command 0 is not an object"),
        ({"commands": [{"step": "a"}]}, "command 0 has no type"),
        ({"commands": [{"type": ""}]}, "command 0 has no type"),
        ({"commands": [{"type": 1}]}, "command 0 has no type"),
    ],
)
def test_a_malformed_decide_output_never_passes(actual: JsonObject, cause: str) -> None:
    expect: JsonObject = {"commands": [{"type": "t"}], "order": "ordered", "match": "subset"}
    verdict = compare("decide", {}, expect, actual)
    assert not verdict.passed
    assert verdict.message.startswith("the output is malformed: ")
    assert cause in verdict.message


# --- floats ----------------------------------------------------------------------------------
# An engine's output may hold floats, as a JSON parser that is not exact gives them.


@pytest.mark.parametrize(
    ("left", "right"),
    [(1.5, Decimal("1.5")), (1.0, 1), (1.0, Decimal("1")), (0.5, 0.5), (-0.0, 0), (1e22, 10**22)],
)
def test_a_float_equals_a_number_of_its_exact_value(left: Data, right: Data) -> None:
    assert json_equal(left, right)
    assert json_equal(right, left)


@pytest.mark.parametrize(
    ("left", "right"),
    [
        (0.1, Decimal("0.1")),
        (0.1 + 0.2, Decimal("0.3")),
        (2.0**53, 2**53 + 1),
        (True, 1.0),
        (False, 0.0),
        (1.0, "1"),
        (1.0, [1.0]),
    ],
)
def test_a_float_is_never_equal_to_another_value(left: Data, right: Data) -> None:
    assert not json_equal(left, right)
    assert not json_equal(right, left)


def test_the_exact_value_of_a_float_is_its_value() -> None:
    assert json_equal(0.1, Decimal("0.1000000000000000055511151231257827021181583404541015625"))
    assert exact(json.loads('{"a": [0.5, 1.0, 1, true, null, "x"]}')) == {
        "a": [Decimal("0.5"), Decimal("1"), 1, True, None, "x"]
    }


NOT_NUMBERS = [float("nan"), float("inf"), float("-inf"), Decimal("NaN"), Decimal("Infinity")]


@pytest.mark.parametrize("value", NOT_NUMBERS)
def test_nan_and_infinity_are_no_json_values(value: float | Decimal) -> None:
    assert not json_equal(value, value)
    assert not json_equal(value, 0)
    assert not json_equal([value], [value])
    assert not contains(value, value)
    assert json_problems({"a": [value]}) == [f"$.a[0]: {value!r} is not a JSON number"]
    with pytest.raises(ValueError, match="is not a JSON number"):
        exact(value)


def test_what_is_no_json_data_is_named() -> None:
    data: dict[object, object] = {1: "a", "b": (1,)}
    assert json_problems(data) == [
        "$: the member name 1 is not a string",
        "$.b: (1,) is not JSON data",
    ]
    good: Data = {"a": [1, 1.5, Decimal("2.5"), True, None, "x", {}]}
    assert json_problems(good) == []


def test_floats_in_an_output_are_compared_exactly() -> None:
    expect: JsonObject = {"outcome": "value", "value": Decimal("1.5"), "type": {"type": "number"}}
    actual = json.loads('{"outcome": "value", "value": 1.5, "type": {"type": "number"}}')
    assert compare("expression", {}, expect, actual).passed
    integer: JsonObject = {"outcome": "value", "value": 1, "type": {"type": "integer"}}
    actual = json.loads('{"outcome": "value", "value": 1.0, "type": {"type": "integer"}}')
    assert compare("expression", {}, integer, actual).passed
    command: JsonObject = {"commands": [{"type": "t", "n": Decimal("0.1")}], "order": "ordered"}
    actual = json.loads('{"commands": [{"type": "t", "n": 0.1}]}')
    assert not compare("decide", {}, command, actual).passed


@pytest.mark.parametrize("text", ["NaN", "Infinity", "-Infinity"])
def test_an_output_with_a_number_json_lacks_is_malformed(text: str) -> None:
    expect: JsonObject = {"outcome": "valid", "additionalDiagnostics": "allowed"}
    actual = json.loads(
        '{"outcome": "valid", "diagnostics": [{"code": "PGV010", "pointer": "", "severity": '
        f'"info", "message": "m", "actual": {{"n": [{text}]}}}}]}}'
    )
    verdict = compare("validation", ONE_MANIFEST, expect, actual)
    assert verdict.message == (
        f"the output is malformed: $.diagnostics[0].actual.n[0]: {float(text)!r} is not a JSON"
        " number"
    )


# --- exact numbers in the schemas ------------------------------------------------------------

INFO: JsonObject = {**WELL_FORMED, "severity": "info"}


@pytest.mark.parametrize("start", [Decimal("1"), Decimal("1.0"), Decimal("1E0"), Decimal("10E-1")])
def test_an_integral_decimal_is_an_integer_position(start: Decimal) -> None:
    diagnostic: JsonObject = {**INFO, "span": {"start": start, "end": 2}}
    actual: JsonObject = {"outcome": "valid", "diagnostics": [diagnostic]}
    assert compare("validation", ONE_MANIFEST, {"outcome": "valid"}, actual).passed


@pytest.mark.parametrize(
    "start", [Decimal("1.00000000000000001"), Decimal("1.5"), Decimal("0.99999999999999999")]
)
def test_a_fractional_position_is_never_an_integer(start: Decimal) -> None:
    diagnostic: JsonObject = {**INFO, "span": {"start": start, "end": 2}}
    actual: JsonObject = {"outcome": "valid", "diagnostics": [diagnostic]}
    verdict = compare("validation", ONE_MANIFEST, {"outcome": "valid"}, actual)
    assert not verdict.passed
    assert verdict.message.startswith("the output is malformed: diagnostic 0: $.span.start: ")
    assert "is not of type 'integer'" in verdict.message


# --- eval ------------------------------------------------------------------------------------

EVAL_RECORD: JsonObject = {
    "passed": True,
    "metrics": {"m": {"score": "1/3", "passed": True}},
    "record": {"runs": 3, "failedRuns": 0, "budgets": {}},
}
WINDOW: JsonObject = {
    "window": {"start": "2026-03-02T09:00:00Z", "end": "2026-03-02T10:00:00Z"},
    "runs": ["run-1", "run-2"],
    "verdict": "wait",
}
BASELINE: JsonObject = {"start": "2026-03-02T00:00:00Z", "end": "2026-03-03T00:00:00Z", "runs": 4}
BREACH: JsonObject = {
    "source": "distribution",
    "window": {"start": "2026-03-03T00:00:00Z", "end": "2026-03-04T00:00:00Z"},
    "runs": 4,
    "baseline": BASELINE,
    "measures": {"overrides": {"distance": "0.75", "maxShift": "0.25", "breached": True}},
}


def test_an_eval_output_equal_to_its_expectation_passes() -> None:
    expect: JsonObject = {**EVAL_RECORD, "record": {"runs": 3}, "verdict": "wait"}
    actual: JsonObject = {**EVAL_RECORD, "verdict": "wait"}
    assert compare("eval", {}, expect, actual).passed


def test_bounds_of_windows_are_compared_as_instants() -> None:
    shifted: JsonObject = {
        **WINDOW,
        "window": {"start": "2026-03-02T10:00:00+01:00", "end": "2026-03-02T10:00:00.000Z"},
    }
    moved_breach: JsonObject = {
        **BREACH,
        "window": {"start": "2026-03-03T01:00:00+01:00", "end": "2026-03-04T00:00:00Z"},
    }
    expect: JsonObject = {**EVAL_RECORD, "windows": [WINDOW], "breaches": [BREACH]}
    actual: JsonObject = {**EVAL_RECORD, "windows": [shifted], "breaches": [moved_breach]}
    assert compare("eval", {}, expect, actual).passed


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"passed": False}, "passed is False"),
        ({"metrics": {"m": {"score": "0.3", "passed": True}}}, "the metrics are"),
        ({"record": {"runs": 2, "failedRuns": 0, "budgets": {}}}, "the runs of the score record"),
        ({"record": {"failedRuns": 0}}, "the runs of the score record is None"),
        ({"verdict": "promote"}, "the verdict is 'promote'"),
        ({"gate": {"passes": False}}, "the gate is"),
        ({"windows": []}, "0 window(s) analysed, the case expects 1"),
        ({"windows": [{**WINDOW, "runs": ["run-2", "run-1"]}]}, "window 0 runs"),
        ({"windows": [{**WINDOW, "verdict": "abort"}]}, "window 0 verdict"),
        (
            {"windows": [{**WINDOW, "window": {"start": "2026-03-02T09:00:01Z", "end": "x"}}]},
            "window 0 start",
        ),
        ({"breaches": []}, "0 breach(es) recorded, the case expects 1"),
        ({"breaches": [{**BREACH, "source": "sampling"}]}, "breach 0 source"),
        ({"breaches": [{**BREACH, "runs": 3}]}, "breach 0 runs"),
        ({"breaches": [{**BREACH, "measures": {}}]}, "breach 0 measures"),
        (
            {"breaches": [{**BREACH, "baseline": {**BASELINE, "runs": 3}}]},
            "breach 0 baseline runs differ",
        ),
        (
            {"breaches": [{**BREACH, "baseline": {**BASELINE, "start": "2026-03-01T00:00:00Z"}}]},
            "breach 0 baseline start",
        ),
    ],
)
def test_each_difference_of_an_eval_output_fails(change: JsonObject, message: str) -> None:
    expect: JsonObject = {
        **EVAL_RECORD,
        "verdict": "wait",
        "gate": {"result": {"gate": "evaluation", "suites": {"s": True}}, "passes": True},
        "windows": [WINDOW],
        "breaches": [BREACH],
    }
    verdict = compare("eval", {}, expect, {**expect, **change})
    assert not verdict.passed
    assert message in verdict.message


def test_a_failed_run_of_a_suite_has_no_score_record() -> None:
    expect: JsonObject = {"passed": False}
    assert compare("eval", {}, expect, {"passed": False}).passed
    kept = compare("eval", {}, expect, {**EVAL_RECORD, "passed": False})
    assert not kept.passed
    assert "has a score record, the case expects none" in kept.message
    missing = compare("eval", {}, EVAL_RECORD, {"passed": True})
    assert "has no score record, the case expects one" in missing.message


def test_the_observations_derived_from_histories_must_be_those_given() -> None:
    observation: JsonObject = {"output": 1, "latency": 5}
    given: JsonObject = {"histories": {"r": []}, "observations": {"r": observation}}
    same: JsonObject = {**EVAL_RECORD, "observations": {"r": {"latency": 5, "output": 1}}}
    assert compare("eval", given, EVAL_RECORD, same).passed
    changed: JsonObject = {"r": {**observation, "latency": 6}}
    for passed in (changed, {}):
        verdict = compare("eval", given, EVAL_RECORD, {**EVAL_RECORD, "observations": passed})
        assert "the observation of r passed to the metrics" in verdict.message


@pytest.mark.parametrize(
    ("actual", "problem"),
    [
        ({"passed": "yes"}, "passed is not a boolean"),
        ({"passed": True, "metrics": {}}, "both metrics and its other members, or neither"),
        ({**EVAL_RECORD, "gate": []}, "gate is not an object"),
        ({"passed": True, "windows": {}}, "windows is not a list"),
        ({"passed": True, "verdict": "hold"}, "the verdict 'hold' is not one of"),
    ],
)
def test_an_eval_output_of_another_shape_fails(actual: JsonObject, problem: str) -> None:
    verdict = compare("eval", {}, {"passed": True}, actual)
    assert not verdict.passed
    assert problem in verdict.message


@pytest.mark.parametrize(("member", "item"), [("windows", WINDOW), ("breaches", BREACH)])
@pytest.mark.parametrize(
    ("expected", "actual", "problem"),
    [
        (0, None, "there are no {member}, the case expects a list"),
        (0, [None], "item 0 of the {member} is not an object"),
        (0, [3], "item 0 of the {member} is not an object"),
        (1, [None, "item"], "item 0 of the {member} is not an object"),
        (1, [None], "item 0 of the {member} is not an object"),
        (1, ["item", None], "item 1 of the {member} is not an object"),
        (0, {}, "{member} is not a list"),
    ],
)
def test_an_expected_result_list_must_be_a_list_of_objects(
    member: str, item: JsonObject, expected: int, actual: JsonValue, problem: str
) -> None:
    expected_items: list[JsonValue] = [item] * expected
    expect: JsonObject = {**EVAL_RECORD, member: expected_items}
    output: JsonObject = dict(EVAL_RECORD)
    if actual is not None:
        output[member] = (
            [item if value == "item" else value for value in actual]
            if isinstance(actual, list)
            else actual
        )
    verdict = compare("eval", {}, expect, output)
    assert not verdict.passed
    assert problem.format(member=member) in verdict.message


def test_a_result_list_the_case_does_not_expect_may_be_absent() -> None:
    assert compare("eval", {}, EVAL_RECORD, EVAL_RECORD).passed
