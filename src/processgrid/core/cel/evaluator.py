"""The evaluator of the restricted CEL profile.

``evaluate`` runs an expression that the checker accepted, with the semantics of CEL restricted by
the profile: ``int`` arithmetic that overflows is an error, strings are counted by code point, the
macros over a map visit its keys in ascending order of code points, ``&&``, ``||``, ``all`` and
``exists`` absorb an error when the other operands decide the result, and the values of the
variables are converted to CEL values by their schemas (``PGX306``). The result is converted back
to JSON (``PGX307``).
"""

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from decimal import Decimal

from processgrid.core._json import JsonValue
from processgrid.core.cel.ast import (
    Binary,
    Call,
    Conditional,
    Expr,
    Ident,
    Index,
    ListLit,
    Literal,
    MapLit,
    Select,
    Unary,
)
from processgrid.core.cel.checker import MACROS, Checked
from processgrid.core.cel.functions import (
    Duration,
    Timestamp,
    duration_in_range,
    format_double,
    format_duration,
    format_timestamp,
    lower_ascii,
    parse_duration,
    parse_timestamp,
    search,
    timestamp_in_range,
    upper_ascii,
)
from processgrid.core.cel.problems import Problem
from processgrid.core.cel.templates import Template, Text
from processgrid.core.cel.types import (
    BOOL,
    DOUBLE,
    INT,
    NULL,
    STRING,
    EmptyList,
    Enum,
    ListOf,
    MapOf,
    Nullable,
    Object,
    PType,
    Union,
)
from processgrid.core.cel.validity import Declared
from processgrid.core.diagnostics import ABSENT, Absent, Diagnostic, Span
from processgrid.core.schema.regex import PatternTooLargeError

type CelValue = (
    bool
    | int
    | float
    | Decimal
    | str
    | Timestamp
    | Duration
    | list[CelValue]
    | dict[str, CelValue]
    | None
)
"""A value at run time: a ``double`` is a ``float``, a list a ``list`` and a map a ``dict``.

A ``Decimal`` is a number of a member that an open object does not declare, kept as it is written.
"""

type Value = JsonValue
"""The value of an expression, as JSON data: a ``double`` is a ``Decimal`` of its shortest form."""

MIN_INT = -(2**63)
MAX_INT = 2**63 - 1
MAX_ELEMENTS = 100_000
"""The most elements the comprehension macros of one evaluation may visit (``PGX309``)."""

_INT_TEXT = re.compile(r"-?[0-9]+")
_NUMBER_TEXT = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")


@dataclass(frozen=True, slots=True)
class Failed:
    """An evaluation that failed, with the diagnostic of its error."""

    diagnostics: tuple[Diagnostic, ...]


class _Failure(Exception):  # noqa: N818 - an error of the expression, carried as a value of CEL would be
    def __init__(self, problem: Problem) -> None:
        self.problem = problem


class _Absent(Exception):  # noqa: N818 - not an error: the value of the member is absent
    pass


def _fail(code: str, span: Span, message: str, **parts: JsonValue) -> _Failure:
    return _Failure(
        Problem(code, span, message, parts.get("expected", ABSENT), parts.get("actual", ABSENT))
    )


def _too_large(error: PatternTooLargeError, span: Span) -> _Failure:
    """Return the failure of a pattern beyond the bound of this engine: a cost limit (``PGX309``).

    The pattern is portable; it is the engine that will not compile a program that large.
    """
    return _fail(
        "PGX309",
        span,
        f"The pattern needs more than {error.limit} instructions to be matched, the most this"
        " engine compiles.",
        expected=error.limit,
    )


def evaluate(
    checked: Checked,
    values: Mapping[str, JsonValue],
    converted: dict[str, CelValue] | None = None,
) -> Value | Absent | Failed:
    """Evaluate ``checked`` with ``values``, the JSON values of its variables by name.

    ``converted`` holds variables whose CEL values are known, and gets those that the evaluation
    converts. It may be given again to an evaluation in which each of them has the same value and
    the same type; converting a large value takes longer than most expressions.

    Returns the value as JSON data, ``ABSENT`` when a plain path of the form ``member`` reads an
    absent field, or ``Failed`` with the diagnostic of an evaluation error.
    """
    evaluator = _Evaluator(checked, values, {} if converted is None else converted)
    try:
        shape = checked.shape
        if isinstance(shape, Text):
            return shape.value
        if isinstance(shape, Template):
            return "".join(
                part if isinstance(part, str) else _text(evaluator.eval(part, {}))
                for part in shape.parts
            )
        return _to_json(evaluator.eval(shape.expr, {}), shape.expr.span)
    except _Absent:
        return ABSENT
    except _Failure as failure:
        return Failed((failure.problem.diagnostic(checked.pointer, checked.source),))


def _text(value: CelValue) -> str:
    """Return the text of a value embedded in a template."""
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, float):
        return format_double(value)
    return str(value)


def _to_json(value: CelValue, span: Span) -> JsonValue:
    """Convert a value of CEL to JSON data (``PGX307`` for a number that is not finite)."""
    match value:
        case bool() | int() | Decimal() | str() | None:
            return value
        case float():
            if not math.isfinite(value):
                raise _fail(
                    "PGX307",
                    span,
                    f"The value {format_double(value)} cannot be represented in JSON.",
                )
            return Decimal(repr(value))
        case Timestamp():
            return format_timestamp(value)
        case Duration():
            return format_duration(value)
        case list():
            return [_to_json(item, span) for item in value]
        case dict():
            return {key: _to_json(item, span) for key, item in value.items()}


# --- From JSON values to CEL values --------------------------------------------------------------


class MismatchError(Exception):
    """A JSON value that does not match the type it is converted to."""


def _generic(value: JsonValue) -> CelValue:
    """Keep a JSON value of no known type as it is: a member that an open object does not declare.

    It cannot be read, only passed on with its object, so its numbers stay exact.
    """
    match value:
        case list():
            return [_generic(item) for item in value]
        case dict():
            return {key: _generic(item) for key, item in value.items()}
        case _:
            return value


def convert(value: JsonValue, found: PType) -> CelValue:  # noqa: PLR0911, PLR0912 - one return for each case; one branch for each case of the profile
    """Convert ``value`` to a CEL value of type ``found``; ``MismatchError`` if it is not one."""
    match found:
        case Nullable(inner=inner):
            return None if value is None else convert(value, inner)
        case _ if found == NULL:
            if value is not None:
                raise MismatchError
            return None
        case _ if found == BOOL:
            if not isinstance(value, bool):
                raise MismatchError
            return value
        case _ if found == INT:
            return _integer(value)
        case _ if found == DOUBLE:
            return _double(value)
        case _ if found == STRING:
            if not isinstance(value, str):
                raise MismatchError
            return value
        case Enum(values=values):
            if not (isinstance(value, str) and value in values):
                raise MismatchError
            return value
        case ListOf(element=element):
            if not isinstance(value, list):
                raise MismatchError
            return [convert(item, element) for item in value]
        case EmptyList():
            if value != []:
                raise MismatchError
            return []
        case MapOf(value=member):
            if not isinstance(value, dict):
                raise MismatchError
            return {key: convert(item, member) for key, item in value.items()}
        case Object():
            return _object(value, found)
        case Union():
            if not isinstance(value, dict):
                raise MismatchError
            variants = dict(found.variants)
            tag = value.get(found.tag)
            if not isinstance(tag, str) or tag not in variants:
                raise MismatchError
            return _object(value, variants[tag])
        case _:
            return _generic(value)


def _integer(value: JsonValue) -> int:
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise MismatchError
    # The range is checked on the number as it is written: int() of a decimal with a large
    # exponent, such as 1e50000000, would write out every digit of it first.
    if not MIN_INT <= value <= MAX_INT:
        raise MismatchError
    if isinstance(value, Decimal) and value != value.to_integral_value():
        raise MismatchError
    return int(value)


def _double(value: JsonValue) -> float:
    if isinstance(value, bool) or not isinstance(value, int | Decimal):
        raise MismatchError
    try:
        number = float(value)
    except OverflowError:
        raise MismatchError from None
    if not math.isfinite(number):
        raise MismatchError
    return number


def _object(value: JsonValue, found: Object) -> dict[str, CelValue]:
    if not isinstance(value, dict):
        raise MismatchError
    fields = dict(found.fields)
    result: dict[str, CelValue] = {}
    for key, item in value.items():
        member = fields.get(key)
        if member is not None:
            result[key] = convert(item, member.type)
        elif found.open:
            result[key] = _generic(item)
        else:
            raise MismatchError
    if any(field.required and name not in value for name, field in found.fields):
        raise MismatchError
    return result


# --- Equality and order --------------------------------------------------------------------------


def equal(first: CelValue, second: CelValue) -> bool:
    """Equality of CEL: lists by element, maps by key, numbers on one number line."""
    if isinstance(first, bool) or isinstance(second, bool):
        return type(first) is type(second) and first == second
    if isinstance(first, int | float | Decimal):
        return isinstance(second, int | float | Decimal) and first == second
    if isinstance(first, list):
        return (
            isinstance(second, list)
            and len(first) == len(second)
            and all(map(equal, first, second))
        )
    if isinstance(first, dict) and isinstance(second, dict):
        return first.keys() == second.keys() and all(equal(first[k], second[k]) for k in first)
    return type(first) is type(second) and first == second


def _less(first: CelValue, second: CelValue, *, inclusive: bool = False) -> bool:
    """Whether ``first`` comes before ``second``, or is equal to it when ``inclusive``.

    The inclusive order is not the negation of the strict one: NaN is in no order, as in CEL.
    """
    if isinstance(first, Timestamp | Duration):
        assert isinstance(second, Timestamp | Duration)  # noqa: S101 - the checker allowed one type
        return _before(first.nanos, second.nanos, inclusive=inclusive)
    if isinstance(first, str):
        assert isinstance(second, str)  # noqa: S101 - the checker allowed one type
        return first <= second if inclusive else first < second
    assert isinstance(first, int | float)  # noqa: S101 - the checker allowed only numbers here
    assert isinstance(second, int | float)  # noqa: S101 - the checker allowed only numbers here
    return _before(first, second, inclusive=inclusive)


def _before(first: float, second: float, *, inclusive: bool) -> bool:
    return first <= second if inclusive else first < second


_ORDER: dict[str, Callable[[CelValue, CelValue], bool]] = {
    "<": _less,
    ">": lambda a, b: _less(b, a),
    "<=": lambda a, b: _less(a, b, inclusive=True),
    ">=": lambda a, b: _less(b, a, inclusive=True),
}


# --- Evaluation ----------------------------------------------------------------------------------


type Locals = dict[str, CelValue]


class _Evaluator:
    def __init__(
        self,
        checked: Checked,
        values: Mapping[str, JsonValue],
        converted: dict[str, CelValue],
    ) -> None:
        self.checked = checked
        self.values = values
        self.converted = converted
        self.visited = 0

    def eval(self, expr: Expr, local: Locals) -> CelValue:  # noqa: PLR0911 - one return for each case
        match expr:
            case Literal(value=value):
                return value
            case Ident(name=name):
                return self.variable(expr, name, local)
            case Select(operand=operand, name=name):
                return self.member(expr, self.eval(operand, local), name, expr.name_span)
            case Index():
                return self.index(expr, local)
            case Call():
                return self.call(expr, local)
            case Unary():
                return self.unary(expr, local)
            case Binary():
                return self.binary(expr, local)
            case Conditional(condition=condition, then=then, otherwise=otherwise):
                return self.eval(then if self.eval(condition, local) else otherwise, local)
            case ListLit(elements=elements):
                return [self.eval(element, local) for element in elements]
            case MapLit(entries=entries):
                return {str(self.eval(k, local)): self.eval(v, local) for k, v in entries}

    def variable(self, expr: Ident, name: str, local: Locals) -> CelValue:
        if name in local:
            return local[name]
        if name not in self.converted:
            if name not in self.values:
                raise _fail("PGX306", expr.span, f"The variable '{name}' has no value.")
            value = self.values[name]
            mismatch = _fail(
                "PGX306", expr.span, f"The value of '{name}' does not match its schema."
            )
            # The type keeps the kind of each value only; the schema asserts the rest.
            declared = Declared(self.checked.variables[name])
            try:
                admitted = declared.admits(value)
            except PatternTooLargeError as error:
                raise _too_large(error, expr.span) from None
            if not admitted:
                raise mismatch
            try:
                converted = convert(value, self.checked.types[name])
            except MismatchError:
                raise mismatch from None
            # A number converted to the nearest double may no longer be one the schema admits,
            # as 9007199254740993 under const: 9007199254740993 becomes 9007199254740992.
            # The converted numbers are finite: the span, that of PGX307, is never used.
            back = _to_json(converted, expr.span)  # pragma: no mutate - see above
            if back != value and not declared.admits(back):
                raise _fail(
                    "PGX306",
                    expr.span,
                    f"The value of '{name}' does not match its schema once its numbers are "
                    "converted to double.",
                )
            self.converted[name] = converted
        return self.converted[name]

    def member(self, expr: Expr, operand: CelValue, name: str, span: Span) -> CelValue:
        assert isinstance(operand, dict)  # noqa: S101 - the checker allows fields of maps only
        if name in operand:
            return operand[name]
        if id(expr) in self.checked.fields and self.checked.lenient:
            raise _Absent
        raise _fail("PGX304", span, f"The key '{name}' is not in the map.", actual=name)

    def index(self, expr: Index, local: Locals) -> CelValue:
        operand = self.eval(expr.operand, local)
        key = self.eval(expr.index, local)
        if isinstance(operand, list):
            assert isinstance(key, int)  # noqa: S101 - the checker allows an int index of a list
            if not 0 <= key < len(operand):
                raise _fail(
                    "PGX303",
                    expr.index.span,
                    f"The index {key} is outside the list of {len(operand)} elements.",
                    expected=len(operand),
                    actual=key,
                )
            return operand[key]
        assert isinstance(key, str)  # noqa: S101 - the checker allows a string index of a map
        return self.member(expr, operand, key, expr.index.span)

    # --- Operators ---------------------------------------------------------------------------

    def unary(self, expr: Unary, local: Locals) -> CelValue:
        operand = self.eval(expr.operand, local)
        if expr.op == "!":
            return not operand
        if isinstance(operand, Duration):
            return Duration(-operand.nanos)
        assert isinstance(operand, int | float)  # noqa: S101 - the checker allows numbers
        if isinstance(operand, int):
            return self.integer(-operand, expr.span)
        return -operand

    def integer(self, value: int, span: Span) -> int:
        if not MIN_INT <= value <= MAX_INT:
            raise _fail("PGX302", span, "The result is outside the range of int.")
        return value

    def binary(self, expr: Binary, local: Locals) -> CelValue:  # noqa: PLR0911 - one return for each case
        if expr.op in ("&&", "||"):
            return self.logical(expr, local)
        left = self.eval(expr.left, local)
        right = self.eval(expr.right, local)
        match expr.op:
            case "==":
                return equal(left, right)
            case "!=":
                return not equal(left, right)
            case "in":
                if isinstance(right, dict):
                    return left in right
                assert isinstance(right, list)  # noqa: S101 - the checker allows lists and maps
                return any(equal(left, item) for item in right)
            case "<" | "<=" | ">" | ">=":
                return _ORDER[expr.op](left, right)
            case _:
                return self.arithmetic(expr, left, right)

    def logical(self, expr: Binary, local: Locals) -> CelValue:
        deciding = expr.op == "||"
        error: _Failure | None = None
        for operand in (expr.left, expr.right):
            try:
                if self.eval(operand, local) is deciding:
                    return deciding
            except _Failure as failure:
                error = error or failure
        if error is not None:
            raise error
        return not deciding

    def arithmetic(self, expr: Binary, left: CelValue, right: CelValue) -> CelValue:  # noqa: PLR0911 - one return for each case
        span = expr.span
        if isinstance(left, Timestamp | Duration):
            return self.time(expr.op, left, right, span)
        if isinstance(left, str):
            assert isinstance(right, str)  # noqa: S101 - the checker allows no mixed arithmetic
            return left + right
        if isinstance(left, list):
            assert isinstance(right, list)  # noqa: S101 - the checker allows no mixed arithmetic
            return left + right
        if isinstance(left, float):
            assert isinstance(right, float)  # noqa: S101 - the checker allows no mixed arithmetic
            return _double_arithmetic(expr.op, left, right)
        assert isinstance(left, int)  # noqa: S101 - the checker allowed only ints here
        assert isinstance(right, int)  # noqa: S101 - the checker allowed only ints here
        match expr.op:
            case "+":
                return self.integer(left + right, span)
            case "-":
                return self.integer(left - right, span)
            case "*":
                return self.integer(left * right, span)
            case _:
                if right == 0:
                    raise _fail("PGX301", span, "Integer division or remainder by zero.")
                # Division of CEL truncates towards zero; that of Python rounds down.
                quotient = left // right
                if quotient < 0 and quotient * right != left:
                    quotient += 1
                if expr.op == "/":
                    return self.integer(quotient, span)
                if left == MIN_INT and right == -1:
                    raise _fail("PGX302", span, "The remainder overflows the range of int.")
                return left - right * quotient

    def time(self, op: str, left: CelValue, right: CelValue, span: Span) -> CelValue:
        assert isinstance(left, Timestamp | Duration)  # noqa: S101 - the checker allowed only times
        assert isinstance(right, Timestamp | Duration)  # noqa: S101 - the checker allowed only times
        sign = 1 if op == "+" else -1
        nanos = left.nanos + sign * right.nanos
        found: Timestamp | Duration | None
        if isinstance(left, Timestamp) != isinstance(right, Timestamp):
            found = timestamp_in_range(nanos)
        else:
            found = duration_in_range(nanos)
        if found is None:
            raise _fail(
                "PGX308", span, "The result is outside the range of timestamps or durations."
            )
        return found

    # --- Calls -------------------------------------------------------------------------------

    def call(self, expr: Call, local: Locals) -> CelValue:
        target = expr.target
        if target is None and expr.name == "has":
            argument = expr.args[0]
            assert isinstance(argument, Select)  # noqa: S101 - the checker allows selections
            operand = self.eval(argument.operand, local)
            assert isinstance(operand, dict)  # noqa: S101 - of objects and maps
            return argument.name in operand
        if target is not None and expr.name in MACROS:
            return self.macro(expr, self.eval(target, local), local)
        if isinstance(target, Ident) and target.name == "math":
            return self.extremum(expr, [self.eval(arg, local) for arg in expr.args])
        receiver: list[CelValue] = [] if target is None else [self.eval(target, local)]
        args = receiver + [self.eval(arg, local) for arg in expr.args]
        return self.function(expr, args)

    def function(self, expr: Call, args: list[CelValue]) -> CelValue:  # noqa: PLR0911, PLR0912 - one return for each case; one branch for each case of the profile
        span = expr.span
        match expr.name, args:
            case "size", [str() | list() | dict() as value]:
                return len(value)
            case "contains", [str() as text, str() as part]:
                return part in text
            case "startsWith", [str() as text, str() as part]:
                return text.startswith(part)
            case "endsWith", [str() as text, str() as part]:
                return text.endswith(part)
            case "matches", [str() as text, str() as pattern]:
                try:
                    return search(pattern, text)
                except PatternTooLargeError as error:
                    raise _too_large(error, span) from None
            case "lowerAscii", [str() as text]:
                return lower_ascii(text)
            case "upperAscii", [str() as text]:
                return upper_ascii(text)
            case "slice", [list() as items, int() as start, int() as end]:
                return _slice(items, start, end, span)
            case "distinct", [list() as items]:
                kept: list[CelValue] = []
                for item in items:
                    if not any(equal(item, earlier) for earlier in kept):
                        kept.append(item)
                return kept
            case "int", [value]:
                return _to_int(value, span)
            case "double", [value]:
                return _to_double(value, span)
            case "string", [value]:
                return _to_string(value)
            case "timestamp", [str() as text]:
                return _time(parse_timestamp(text), text, span, "timestamp")
            case "duration", [str() as text]:
                return _time(parse_duration(text), text, span, "duration")
            case _:
                raise AssertionError(f"no overload of {expr.name} for the checked arguments")

    def extremum(self, expr: Call, args: list[CelValue]) -> CelValue:
        values = args[0] if len(args) == 1 and isinstance(args[0], list) else args
        if not values:
            raise _fail(
                "PGX310",
                expr.span,
                f"math.{expr.name}() of an empty list has no value.",
                actual=[],
            )
        chosen = values[0]
        for value in values[1:]:
            if _less(chosen, value) if expr.name == "greatest" else _less(value, chosen):
                chosen = value
        return chosen

    def macro(self, expr: Call, receiver: CelValue, local: Locals) -> CelValue:
        variable, body = expr.args
        assert isinstance(variable, Ident)  # noqa: S101 - the checker allows a name
        items: list[CelValue] = []
        if isinstance(receiver, dict):
            items.extend(sorted(receiver))
        else:
            assert isinstance(receiver, list)  # noqa: S101 - the checker allows lists and maps
            items = receiver
        results: list[CelValue] = []
        error: _Failure | None = None
        deciding = expr.name == "exists"
        for item in items:
            self.visited += 1
            if self.visited > MAX_ELEMENTS:
                raise _fail(
                    "PGX309",
                    expr.span,
                    f"The macros of the expression visited more than {MAX_ELEMENTS} elements.",
                    expected=MAX_ELEMENTS,
                )
            inner = {**local, variable.name: item}
            if expr.name in ("all", "exists"):
                try:
                    if self.eval(body, inner) is deciding:
                        return deciding
                except _Failure as failure:
                    error = error or failure
                continue
            value = self.eval(body, inner)
            if expr.name == "map":
                results.append(value)
            elif value:
                results.append(item)
        if expr.name in ("all", "exists"):
            if error is not None:
                raise error
            return not deciding
        return results


def _double_arithmetic(op: str, left: float, right: float) -> float:
    match op:
        case "+":
            return left + right
        case "-":
            return left - right
        case "*":
            return left * right
        case _:
            if right == 0:
                if left == 0 or math.isnan(left):
                    return math.nan
                same_sign = math.copysign(1.0, left) == math.copysign(1.0, right)
                return math.inf if same_sign else -math.inf
            return left / right


def _slice(items: list[CelValue], start: int, end: int, span: Span) -> list[CelValue]:
    if start < 0 or end < 0:
        raise _fail(
            "PGX303",
            span,
            f"slice({start}, {end}) has a negative index.",
            expected=len(items),
            actual=[start, end],
        )
    if start > end:
        raise _fail(
            "PGX310",
            span,
            f"slice({start}, {end}) starts after it ends.",
            actual=[start, end],
        )
    if end > len(items):
        raise _fail(
            "PGX303",
            span,
            f"slice({start}, {end}) ends after the list of {len(items)} elements.",
            expected=len(items),
            actual=[start, end],
        )
    return items[start:end]


def _to_int(value: CelValue, span: Span) -> int:
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    number: int | None = None
    if isinstance(value, float):
        # Like cel-go, the lowest int is refused as a double, though it is one exactly.
        if math.isfinite(value) and value != -(2.0**63):
            number = int(value)
    elif isinstance(value, str) and _INT_TEXT.fullmatch(value):
        # Read as a decimal, which is exact for any count of digits, and converted once it is
        # known to be in range: int() refuses a string of more than 4300 digits.
        written = Decimal(value)
        number = int(written) if MIN_INT <= written <= MAX_INT else None
    if number is None or not MIN_INT <= number <= MAX_INT:
        raise _fail(
            "PGX305",
            span,
            f"{_quoted(value)} cannot be converted to an int.",
            actual=_quoted(value),
        )
    return number


def _to_double(value: CelValue, span: Span) -> float:
    if isinstance(value, float):
        return value
    if isinstance(value, int) and not isinstance(value, bool):
        return float(value)
    assert isinstance(value, str)  # noqa: S101 - the checker allows numbers and strings
    if _NUMBER_TEXT.fullmatch(value):
        number = float(value)
        if math.isfinite(number):
            return number
    raise _fail("PGX305", span, f"{_quoted(value)} cannot be converted to a double.", actual=value)


def _to_string(value: CelValue) -> str:
    match value:
        case Timestamp():
            return format_timestamp(value)
        case Duration():
            return format_duration(value)
        case _:
            return _text(value)


def _quoted(value: CelValue) -> str:
    return f"'{value}'" if isinstance(value, str) else _text(value)


def _time(found: Timestamp | Duration | None, text: str, span: Span, kind: str) -> CelValue:
    if found is None:
        raise _fail("PGX308", span, f"'{text}' is not a {kind} in range.", actual=text)
    return found


__all__ = ["CelValue", "Failed", "Value", "convert", "equal", "evaluate"]
