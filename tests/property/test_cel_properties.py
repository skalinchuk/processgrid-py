"""Laws of the checker and the evaluator of the CEL profile.

A checked expression of static type ``T`` evaluates, with values of the types of its variables,
to a value of ``T`` (valid against the schema the checker gives it) or to an evaluation error the
profile declares (``PGX301`` to ``PGX310``). And neither the checker nor the evaluator raises on
any input: text of any shape, in any form, with values of the declared types or of none.
"""

import decimal

from hypothesis import event, given
from hypothesis import strategies as st
from tests.property.strategies import (
    any_json,
    arbitrary_expressions,
    checked_inputs,
    decimal_contexts,
    expressions,
    input_types,
    instances,
    validator,
)

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import Checked, Failed, Form, Value, check, evaluate
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.schema.types import Type

EVALUATION_ERRORS = frozenset(f"PGX{number}" for number in range(301, 311))
"""The codes of the errors the profile declares for evaluation."""

FORMS: tuple[Form, ...] = ("expression", "manifest-string", "member")


@given(checked_inputs())
def test_a_checked_expression_yields_a_value_of_its_type_or_a_declared_error(
    drawn: tuple[JsonObject, str, JsonValue],
) -> None:
    schema, expression, value = drawn
    checked = check(expression, {"input": Type(schema)}, form="expression")
    if not isinstance(checked, Checked):
        event("rejected by the checker")
        return
    result = evaluate(checked, {"input": value})
    if isinstance(result, Failed):
        event("an evaluation error")
        codes = {diagnostic.code for diagnostic in result.diagnostics}
        assert codes, expression
        assert codes <= EVALUATION_ERRORS, (expression, value, result.diagnostics)
        return
    event("a value")
    assert result is not ABSENT, expression
    of_type = checked.schema()
    schemas, (path,) = validator(of_type)
    assert schemas.validate(result, path) == (), (expression, value, result, of_type)


@st.composite
def any_input(draw: st.DrawFn) -> tuple[JsonObject, str, Form, JsonValue]:
    schema, paths = draw(input_types())
    expression = draw(
        arbitrary_expressions | expressions(paths, "bool") | expressions(paths, "int")
    )
    form = draw(st.sampled_from(FORMS))
    value = draw(instances(schema) | any_json)
    return schema, expression, form, value


@given(any_input())
def test_the_checker_and_the_evaluator_never_raise(
    drawn: tuple[JsonObject, str, Form, JsonValue],
) -> None:
    schema, expression, form, value = drawn
    checked = check(expression, {"input": Type(schema)}, form=form)
    if isinstance(checked, Checked):
        event("checked")
        evaluate(checked, {"input": value})
    else:
        event("rejected")
        assert checked.diagnostics, expression


def _outcome(schema: JsonObject, expression: str, value: JsonValue) -> object:
    """Return what checking and evaluating gives, in a form that compares the digits exactly."""
    checked = check(expression, {"input": Type(schema)}, form="expression")
    if not isinstance(checked, Checked):
        return checked.diagnostics
    result: Value | Absent | Failed = evaluate(checked, {"input": value})
    return checked.schema(), result if isinstance(result, Failed) else _exact(result)


def _exact(value: JsonValue | Absent) -> object:
    """Return ``value`` with each number written out, so that ``1.0`` and ``1`` stay apart."""
    if isinstance(value, list):
        return [_exact(item) for item in value]
    if isinstance(value, dict):
        return {key: _exact(item) for key, item in value.items()}
    if isinstance(value, decimal.Decimal | bool | int):
        return (type(value).__name__, str(value))
    return value


@given(checked_inputs(), decimal_contexts)
def test_the_result_does_not_depend_on_the_decimal_context(
    drawn: tuple[JsonObject, str, JsonValue], context: decimal.Context
) -> None:
    schema, expression, value = drawn
    expected = _outcome(schema, expression, value)
    with decimal.localcontext(context):
        assert _outcome(schema, expression, value) == expected, (expression, value)
