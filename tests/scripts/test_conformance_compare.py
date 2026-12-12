"""The comparator of conformance results, on its own: the edges the corpus does not reach.

The corpus in ``tests/corpus/comparator`` holds the counterexamples written from the
specification; these tests pin what the comparator does with output of the wrong shape, with an
equivalence of types handed to it, and with pairings that need a search.
"""

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st

from conformance_compare import (
    compare,
    compare_decide,
    compare_expression,
    contains,
    json_equal,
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
    actual: JsonObject = {
        "diagnostics": [{"code": "PGZ001", "pointer": "", "source": "a.yaml", "severity": "error"}]
    }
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
    assert compare_expression(expect, actual, lambda left, right: True).passed
    assert not compare_expression(expect, actual, lambda left, right: False).passed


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
    with pytest.raises(ValueError, match="unknown case type 'eval'"):
        compare("eval", {}, {}, {})
