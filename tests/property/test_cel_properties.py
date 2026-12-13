"""Laws of the checker and the evaluator of the CEL profile.

A checked expression of static type ``T`` evaluates, with values of the types of its variables,
to a value of ``T`` (valid against the schema the checker gives it) or to an evaluation error the
profile declares (``PGX301`` to ``PGX310``). And neither the checker nor the evaluator raises on
any input: text of any shape, in any form, with values of the declared types or of none.
"""

import decimal
from decimal import Decimal

from hypothesis import event, example, given
from hypothesis import strategies as st
from tests.property.strategies import (
    any_json,
    arbitrary_expressions,
    checked_inputs,
    decimal_contexts,
    expressions,
    input_types,
    instances,
    permuted,
    profile_types,
    validator,
)

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import Checked, Failed, Form, Value, check, evaluate
from processgrid.core.cel.types import (
    EmptyList,
    Enum,
    Error,
    ListOf,
    MapOf,
    Nullable,
    Object,
    PType,
    Scalar,
    Union,
    Untyped,
    from_schema,
    same,
)
from processgrid.core.diagnostics import ABSENT, Absent
from processgrid.core.schema.types import Type

EVALUATION_ERRORS = frozenset(f"PGX{number}" for number in range(301, 311))
"""The codes of the errors the profile declares for evaluation."""

FORMS: tuple[Form, ...] = ("expression", "manifest-string", "member")


@given(checked_inputs())
# A number that the nearest double does not keep: its schema, by const, admits only the number.
@example(({"type": "number", "const": 9007199254740993}, "input", 9007199254740993))
@example(
    (
        {"type": "number", "enum": [Decimal("0.30000000000000000001")]},
        "input",
        Decimal("0.30000000000000000001"),
    )
)
@example(
    (
        {"type": "number", "exclusiveMinimum": Decimal("0.1")},
        "input",
        Decimal("0.10000000000000000001"),
    )
)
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


def _typed(found: PType) -> bool:
    """Whether ``found`` has a type everywhere: an untyped schema is told apart by its place."""
    match found:
        case Untyped() | Error():
            return False
        case Scalar() | Enum() | EmptyList():
            return True
        case ListOf(element=inner) | MapOf(value=inner) | Nullable(inner=inner):
            return _typed(inner)
        case Object():
            return all(_typed(field.type) for _, field in found.fields)
        case Union():
            return all(_typed(variant) for _, variant in found.variants)


@st.composite
def reordered(draw: st.DrawFn) -> tuple[JsonObject, JsonValue]:
    schema = draw(profile_types)
    return schema, draw(permuted(schema))


@given(reordered())
def test_the_order_a_schema_lists_things_in_does_not_change_its_type(
    drawn: tuple[JsonObject, JsonValue],
) -> None:
    schema, other = drawn
    first, second = from_schema(Type(schema)), from_schema(Type(other))
    if not _typed(first):
        event("untyped")
        return
    assert same(first, second), (schema, other)
    assert same(second, first), (schema, other)
    variables = {"a": Type(schema), "b": Type(other)}
    assert isinstance(check("true ? a : b", variables), Checked), (schema, other)
    assert isinstance(check("[a, b, a]", variables), Checked), (schema, other)
