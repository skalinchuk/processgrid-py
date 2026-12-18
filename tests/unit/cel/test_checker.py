"""The type checker of the restricted CEL profile: typing rules, narrowing and the mistakes.

The expression cases of the pinned specification (``cases/``, copied unchanged from the release)
that expect a static error are checked here by their code, and the schema the checker gives every
case that expects a value is compared with the case's ``expect.type``. Each code ``PGX101`` to
``PGX119`` is tested with its message and its fix, and every other diagnostic of the checker with
its whole content.
"""

import json
from collections.abc import Mapping
from decimal import Decimal
from pathlib import Path

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import Checked, Rejected, check
from processgrid.core.cel.checker import (
    COUNT,
    NO_FACTS,
    Facts,
    Scope,
    closest,
    descend,
    distance,
    plain_path,
)
from processgrid.core.cel.parser import parse
from processgrid.core.cel.templates import Form
from processgrid.core.cel.types import BOOL, STRING
from processgrid.core.cel.types import INT as COUNT_TYPE
from processgrid.core.diagnostics import Span
from processgrid.core.documents import Parsed, read_document
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable

CASES = Path(__file__).parent / "cases"
PARSER_CODES = frozenset(
    {f"PGX00{n}" for n in range(1, 10)}
    | {"PGX101", "PGX102", "PGX103", "PGX106", "PGX107", "PGX109", "PGX110", "PGX116", "PGX118"}
)


def load(path: Path) -> dict[str, JsonValue]:
    reading = read_document(path.read_bytes())
    assert isinstance(reading, Parsed)
    assert isinstance(reading.value, dict)
    return reading.value


def as_form(value: JsonValue) -> Form:
    forms: tuple[Form, ...] = ("expression", "manifest-string", "member")
    for form in forms:
        if value == form:
            return form
    raise AssertionError(f"not a form: {value!r}")


def case_check(case: Mapping[str, JsonValue]) -> Checked | Rejected:
    given = case["given"]
    assert isinstance(given, dict)
    expression = given["expression"]
    assert isinstance(expression, str)
    variables = given.get("variables") or {}
    assert isinstance(variables, dict)
    types: dict[str, Type] = {}
    for name, variable in variables.items():
        assert isinstance(variable, dict)
        types[name] = Type(variable["type"])
    return check(expression, types, form=as_form(given.get("form", "expression")))


def cases(outcomes: set[str]) -> list[Path]:
    found: list[Path] = []
    for path in sorted(CASES.glob("*.yaml")):
        expect = load(path)["expect"]
        assert isinstance(expect, dict)
        if expect["outcome"] in outcomes:
            found.append(path)
    return found


def static_cases() -> list[Path]:
    """The cases that expect a type error that the checker, not the parser, reports."""
    found: list[Path] = []
    for path in cases({"type-error"}):
        expect = load(path)["expect"]
        assert isinstance(expect, dict)
        if expect["code"] not in PARSER_CODES:
            found.append(path)
    return found


# --- The cases of the specification --------------------------------------------------------------


def test_the_cases_are_found() -> None:
    assert len(cases({"type-error"})) == 115
    assert len(static_cases()) == 79
    assert len(cases({"value", "absent"})) == 206


@pytest.mark.parametrize("path", static_cases(), ids=lambda path: path.stem)
def test_a_case_with_a_static_error_gets_its_code(path: Path) -> None:
    case = load(path)
    expect = case["expect"]
    assert isinstance(expect, dict)
    result = case_check(case)
    assert isinstance(result, Rejected)
    assert expect["code"] in [diagnostic.code for diagnostic in result.diagnostics]


@pytest.mark.parametrize("path", cases({"value", "absent"}), ids=lambda path: path.stem)
def test_a_case_with_a_value_passes_the_checker(path: Path) -> None:
    case = load(path)
    result = case_check(case)
    assert isinstance(result, Checked)


def test_the_schema_of_each_case_with_a_value() -> None:
    """Print the schema the checker gives each case that expects a value, beside ``expect.type``.

    Equality as JSON data is the strict comparison; the runner compares the two by assignability
    in both directions, which accepts more. Run with ``-s`` to read the report.
    """
    equal: list[str] = []
    different: list[str] = []
    for path in cases({"value", "absent"}):
        case = load(path)
        result = case_check(case)
        assert isinstance(result, Checked)
        expect = case["expect"]
        assert isinstance(expect, dict)
        schema = result.schema()
        (equal if schema == expect["type"] else different).append(path.stem)
        print(f"{path.stem}: {schema!r} expected {expect['type']!r}")
    print(f"{len(equal)} equal as JSON data, {len(different)} different: {different}")
    assert (len(equal), different) == (206, [])


# --- Variables of the tests ----------------------------------------------------------------------


SCHEMAS = Path(__file__).parent / "variables.json"
"""The schemas of the variables ``input`` and ``steps`` that the tests below read."""


def load_json(path: Path) -> JsonValue:
    loaded: JsonValue = json.loads(path.read_text(encoding="utf-8"), parse_float=Decimal)
    return loaded


def variables(path: Path = SCHEMAS) -> dict[str, Type]:
    loaded = load_json(path)
    assert isinstance(loaded, dict)
    return {name: Type(schema) for name, schema in loaded.items()}


VARIABLES = variables()
RICH = variables(Path(__file__).parent / "rich-variables.json")
"""A variable ``r`` with maps, lists and unions whose schemas say more than their types."""
VARIABLE_SETS = {"input": VARIABLES, "rich": RICH}


def checked(
    text: str, form: Form = "expression", variables: Mapping[str, Type] = VARIABLES
) -> Checked:
    result = check(text, variables, form=form)
    assert isinstance(result, Checked), result
    return result


def schema(
    text: str, form: Form = "expression", variables: Mapping[str, Type] = VARIABLES
) -> JsonValue:
    return checked(text, form, variables).schema()


def diagnostics(
    text: str, form: Form = "expression", variables: Mapping[str, Type] = VARIABLES
) -> list[JsonObject]:
    result = check(text, variables, form=form, pointer="/when", source="p.yaml")
    assert isinstance(result, Rejected), result
    found: list[JsonObject] = []
    for diagnostic in result.diagnostics:
        data = diagnostic.to_json()
        assert (data.pop("severity"), data.pop("pointer"), data.pop("source")) == (
            "error",
            "/when",
            "p.yaml",
        )
        fix = data.get("fix")
        if isinstance(fix, dict) and isinstance(fix.get("replacement"), dict):
            replacement = fix["replacement"]
            assert isinstance(replacement, dict)
            assert replacement["pointer"] == "/when"
            fix["replacement"] = replacement["value"]
        found.append(data)
    return found


def only(text: str, form: Form = "expression") -> JsonObject:
    found = diagnostics(text, form)
    assert len(found) == 1, found
    return found[0]


def code(text: str, form: Form = "expression") -> str:
    found = only(text, form)
    value = found["code"]
    assert isinstance(value, str)
    return value


def span(text: str, part: str, occurrence: int = 0) -> JsonObject:
    start = -1
    for _ in range(occurrence + 1):
        start = text.index(part, start + 1)
    return {"start": start, "end": start + len(part)}


# --- The mistakes of other languages: each code with its message and its fix --------------------


def test_pgx101_strict_equality() -> None:
    assert only("${ input.status === 'open' }", "manifest-string") == {
        "code": "PGX101",
        "span": {"start": 16, "end": 19},
        "message": "'===' is not an operator of CEL; equality is written '=='.",
        "expected": "==",
        "actual": "===",
        "fix": {
            "description": "Replace '===' with '=='.",
            "replacement": "${ input.status == 'open' }",
        },
    }


def test_pgx102_strict_inequality() -> None:
    assert only("${ input.status !== 'open' }", "manifest-string") == {
        "code": "PGX102",
        "span": {"start": 16, "end": 19},
        "message": "'!==' is not an operator of CEL; inequality is written '!='.",
        "expected": "!=",
        "actual": "!==",
        "fix": {
            "description": "Replace '!==' with '!='.",
            "replacement": "${ input.status != 'open' }",
        },
    }


def test_pgx103_optional_chaining() -> None:
    assert only("${ input.customer?.email }", "manifest-string") == {
        "code": "PGX103",
        "span": {"start": 17, "end": 19},
        "message": "Optional chaining '?.' does not exist in CEL; test presence with has().",
        "actual": "?.",
        "fix": {"description": "Write has(input.customer) ? input.customer.email : <default>."},
    }


def test_pgx104_nullish_coalescing() -> None:
    fix = "Write has({0}) ? {0} : 'none', or {0} != null ? {0} : 'none' for a nullable field."
    assert only("${ input.note ?? 'none' }", "manifest-string") == {
        "code": "PGX104",
        "span": {"start": 14, "end": 16},
        "message": "'??' does not exist in CEL; choose a default with has() and '?:'.",
        "actual": "??",
        "fix": {
            "description": fix.format("input.note"),
            "replacement": "${ has(input.note) ? input.note : 'none' }",
        },
    }
    nullable = only("${ input.closedAt ?? 'none' }", "manifest-string")
    assert nullable["fix"] == {
        "description": fix.format("input.closedAt"),
        "replacement": "${ input.closedAt != null ? input.closedAt : 'none' }",
    }
    required = only("${ input.id ?? 'none' }", "manifest-string")
    assert required["fix"] == {"description": fix.format("input.id")}


def test_pgx105_length() -> None:
    assert only("${ input.items.length > 0 }", "manifest-string") == {
        "code": "PGX105",
        "span": {"start": 15, "end": 21},
        "message": "Lists and strings have no field 'length'; use size().",
        "actual": "length",
        "fix": {
            "description": "Replace '.length' with '.size()'.",
            "replacement": "${ input.items.size() > 0 }",
        },
    }
    assert code("input.id.length") == "PGX105"
    assert code("input.id.length()") == "PGX105"


def test_pgx106_arrow_function() -> None:
    assert only("${ input.items.filter(i => i.qty > 1) }", "manifest-string") == {
        "code": "PGX106",
        "span": {"start": 24, "end": 26},
        "message": (
            "Arrow functions do not exist in CEL; a macro takes the variable as its first argument."
        ),
        "actual": "=>",
        "fix": {
            "description": "Write input.items.filter(i, i.qty > 1).",
            "replacement": "${ input.items.filter(i, i.qty > 1) }",
        },
    }


def test_pgx107_backtick() -> None:
    assert only("${ `Order ${input.id}` }", "manifest-string") == {
        "code": "PGX107",
        "span": {"start": 3, "end": 4},
        "message": "Backtick template literals do not exist in CEL.",
        "actual": "`",
        "fix": {
            "description": (
                "Write the text in the manifest string around ${ … }, or concatenate with '+'."
            )
        },
    }


def test_pgx108_undefined() -> None:
    message = "'undefined' does not exist in CEL; an absent field is tested with has()."
    assert only("${ input.coupon !== undefined }", "manifest-string") == {
        "code": "PGX108",
        "span": {"start": 3, "end": 29},
        "message": message,
        "actual": "undefined",
        "fix": {
            "description": "Write has(input.coupon).",
            "replacement": "${ has(input.coupon) }",
        },
    }
    assert only("${ input.coupon === undefined }", "manifest-string")["fix"] == {
        "description": "Write !has(input.coupon).",
        "replacement": "${ !has(input.coupon) }",
    }


def test_pgx109_single_equals() -> None:
    assert only("${ input.status = 'open' }", "manifest-string") == {
        "code": "PGX109",
        "span": {"start": 16, "end": 17},
        "message": "A single '=' is not a comparison; equality is written '=='.",
        "expected": "==",
        "actual": "=",
        "fix": {
            "description": "Replace '=' with '=='.",
            "replacement": "${ input.status == 'open' }",
        },
    }


def test_pgx110_words_for_logic() -> None:
    assert only("${ input.vip and input.count > 100 }", "manifest-string") == {
        "code": "PGX110",
        "span": {"start": 13, "end": 16},
        "message": "'and' is not an operator of CEL; logical and is written '&&'.",
        "expected": "&&",
        "actual": "and",
        "fix": {
            "description": "Replace 'and' with '&&'.",
            "replacement": "${ input.vip && input.count > 100 }",
        },
    }
    assert only("not input.vip")["fix"] == {
        "description": "Replace 'not' with '!'.",
        "replacement": "!input.vip",
    }


def test_pgx111_javascript_methods() -> None:
    assert only("${ input.tags.includes('urgent') }", "manifest-string") == {
        "code": "PGX111",
        "span": {"start": 14, "end": 22},
        "message": "Lists have no method 'includes'; membership is written with 'in'.",
        "actual": "includes",
        "fix": {
            "description": "Write 'urgent' in input.tags.",
            "replacement": "${ 'urgent' in input.tags }",
        },
    }


def test_pgx112_string_plus_other() -> None:
    assert only("${ 'Total: ' + input.count }", "manifest-string") == {
        "code": "PGX112",
        "span": {"start": 15, "end": 26},
        "message": "'+' joins two strings; the right operand is an int.",
        "actual": "int",
        "fix": {
            "description": "Convert it with string(input.count).",
            "replacement": "${ 'Total: ' + string(input.count) }",
        },
    }


def test_pgx113_javascript_functions() -> None:
    assert only("${ parseInt(input.id) > 3 }", "manifest-string") == {
        "code": "PGX113",
        "span": {"start": 3, "end": 11},
        "message": "'parseInt' is a function of JavaScript; CEL converts with int().",
        "actual": "parseInt",
        "fix": {"description": "Write int(input.id).", "replacement": "${ int(input.id) > 3 }"},
    }


def test_pgx114_null_test_of_an_optional_field() -> None:
    assert only("${ input.coupon == null }", "manifest-string") == {
        "code": "PGX114",
        "span": {"start": 3, "end": 23},
        "message": (
            "input.coupon reads an optional field: when the field is absent it is not null, and "
            "reading it is an error; test presence with has()."
        ),
        "actual": "input.coupon",
        "fix": {
            "description": "Write !has(input.coupon).",
            "replacement": "${ !has(input.coupon) }",
        },
    }


def test_pgx115_mixed_arithmetic() -> None:
    assert only("${ input.price * 2 }", "manifest-string") == {
        "code": "PGX115",
        "span": {"start": 15, "end": 16},
        "message": (
            "Arithmetic does not mix double and int: input.price is a double and 2 is an int."
        ),
        "actual": ["double", "int"],
        "fix": {
            "description": "Write the literal as 2.0.",
            "replacement": "${ input.price * 2.0 }",
        },
    }


def test_pgx116_chained_comparison() -> None:
    assert only("${ 0 < input.count < 10 }", "manifest-string") == {
        "code": "PGX116",
        "span": {"start": 19, "end": 20},
        "message": "Comparisons do not chain; combine them with '&&'.",
        "fix": {
            "description": "Write 0 < input.count && input.count < 10.",
            "replacement": "${ 0 < input.count && input.count < 10 }",
        },
    }


def test_pgx117_truthiness() -> None:
    assert only("${ input.items ? 'some' : 'none' }", "manifest-string") == {
        "code": "PGX117",
        "span": {"start": 3, "end": 14},
        "message": (
            "A condition must be a bool; input.items is a list(object), and there is no "
            "truthiness in CEL."
        ),
        "expected": "bool",
        "actual": "list(object)",
        "fix": {
            "description": "Write size(input.items) > 0.",
            "replacement": "${ size(input.items) > 0 ? 'some' : 'none' }",
        },
    }


def test_pgx118_typeof() -> None:
    assert only("${ typeof input.id === 'string' }", "manifest-string") == {
        "code": "PGX118",
        "span": {"start": 3, "end": 9},
        "message": "'typeof' does not exist in CEL; types are checked before the expression runs.",
        "actual": "typeof",
        "fix": {"description": "Remove the test: the checker already knows the type of input.id."},
    }


def test_pgx119_hyphenated_names() -> None:
    assert only("${ steps.check-stock.output.available }", "manifest-string") == {
        "code": "PGX119",
        "span": {"start": 9, "end": 20},
        "message": (
            "'check-stock' is read as 'check' minus 'stock'; step identifiers are lower camelCase."
        ),
        "actual": "check-stock",
        "fix": {
            "description": "Write steps.checkStock.output.available.",
            "replacement": "${ steps.checkStock.output.available }",
        },
    }
    assert only("${ input.lot-number }", "manifest-string") == {
        "code": "PGX119",
        "span": {"start": 9, "end": 19},
        "message": (
            "'lot-number' is read as 'lot' minus 'number'; a field whose name is not an "
            "identifier is read with an index."
        ),
        "actual": "lot-number",
        "fix": {
            "description": "Write input['lot-number'].",
            "replacement": "${ input['lot-number'] }",
        },
    }


# --- The typing rules, one by one ----------------------------------------------------------------

EXPECTATIONS = Path(__file__).parent / "checker-expectations.json"
"""Expressions over ``VARIABLES``, each with the schema of its value or its whole diagnostics."""


def expectations() -> list[dict[str, JsonValue]]:
    loaded = load_json(EXPECTATIONS)
    assert isinstance(loaded, list)
    entries: list[dict[str, JsonValue]] = []
    for entry in loaded:
        assert isinstance(entry, dict)
        entries.append(entry)
    return entries


@pytest.mark.parametrize(
    "entry",
    expectations(),
    ids=lambda entry: (
        f"{entry.get('form', 'expression')} {entry.get('variables', 'input')}: "
        f"{entry['expression']}"
    ),
)
def test_an_expression_gets_its_schema_or_its_diagnostics(entry: dict[str, JsonValue]) -> None:
    text = entry["expression"]
    assert isinstance(text, str)
    form = as_form(entry.get("form", "expression"))
    variables = VARIABLE_SETS[str(entry.get("variables", "input"))]
    if "schema" in entry:
        assert schema(text, form, variables) == entry["schema"]
    else:
        assert diagnostics(text, form, variables) == entry["diagnostics"]


# --- Helpers of the checker ----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("first", "second", "expected"),
    [
        ("", "", 0),
        ("abc", "abc", 0),
        ("", "abc", 3),
        ("abc", "", 3),
        ("abc", "abd", 1),
        ("abc", "ab", 1),
        ("ab", "abc", 1),
        ("abc", "acb", 1),
        ("ca", "abc", 3),
        ("status", "stauts", 1),
        ("kitten", "sitting", 3),
        ("ab", "ba", 1),
        ("aaa", "a", 2),
    ],
)
def test_the_distance_between_names(first: str, second: str, expected: int) -> None:
    assert distance(first, second) == expected
    assert distance(second, first) == expected


def test_the_closest_name_is_near_enough_to_be_a_misspelling() -> None:
    assert closest("stauts", ["status", "state"]) == "status"
    assert closest("ab", ["ax", "zz"]) == "ax"
    assert closest("ab", ["xy"]) is None
    assert closest("abcdef", ["abcxyz"]) is None
    assert closest("abcde", ["abcxy"]) is None
    assert closest("abcde", ["abcdx"]) == "abcdx"
    assert closest("abcdef", ["abcdxy"]) == "abcdxy"
    assert closest("abcdefghi", ["abcdefxyz"]) is None
    assert closest("abcdefghi", ["abcdefgxy"]) == "abcdefgxy"
    assert closest("x", []) is None
    assert closest("note", ["nate", "note2"]) == "nate"


def test_descending_a_schema() -> None:
    position = VARIABLES["input"]
    item = descend(position, "properties", "items", "items")
    assert item is not None
    assert item.schema == definitions()["Item"]
    maybe = descend(descend(position, "properties", "maybe"), "properties", "sku")
    assert maybe is not None
    assert maybe.schema == {"type": "string", "maxLength": 12}
    assert descend(position, "properties", "nothing") is None
    assert descend(None, "properties") is None
    assert descend(Type({"anyOf": [{"type": "null"}]}), "items") is None
    assert descend(Type(True), "items") is None
    for keyword in ("anyOf", "oneOf"):
        nullable_object: JsonValue = {
            keyword: [
                {"type": "null"},
                {"type": "object", "properties": {"a": {"type": "integer"}}},
            ]
        }
        below = descend(Type(nullable_object), "properties", "a")
        assert below is not None
        assert below.schema == {"type": "integer"}


def definitions() -> dict[str, JsonValue]:
    loaded = load_json(SCHEMAS)
    assert isinstance(loaded, dict)
    schema = loaded["input"]
    assert isinstance(schema, dict)
    found = schema["$defs"]
    assert isinstance(found, dict)
    return found


@pytest.mark.parametrize(
    ("text", "plain"),
    [
        ("a", True),
        ("a.b.c", True),
        ("a['b'][0]", True),
        ("a[b]", False),
        ("a.b()", False),
        ("f(a).b", False),
        ("1", False),
        ("a[1.0]", False),
        ("a.b[c].d", False),
        ("[a][0]", False),
    ],
)
def test_plain_paths(text: str, plain: bool) -> None:
    assert plain_path(parse(text).expr) is plain


def test_facts_merge() -> None:
    first = Facts(frozenset({("a",)}), frozenset({("n",)}), ((("u",), frozenset({"x", "y"})),))
    second = Facts(
        frozenset({("b",)}),
        frozenset(),
        ((("u",), frozenset({"y", "z"})), (("v",), frozenset({"w"}))),
    )
    merged = first.merge(second)
    assert merged.present == {("a",), ("b",)}
    assert merged.not_null == {("n",)}
    assert merged.variants_of(("u",)) == frozenset({"y"})
    assert merged.variants_of(("v",)) == frozenset({"w"})
    assert merged.variants_of(("z",)) is None
    assert NO_FACTS.merge(NO_FACTS) == NO_FACTS


def test_a_scope_knows_its_iteration_variables() -> None:
    scope = Scope((("i", COUNT_TYPE), ("j", STRING), ("i", BOOL)))
    assert scope.local("j") == STRING
    assert scope.local("i") == COUNT_TYPE
    assert scope.local("k") is None
    narrowed = scope.with_facts(Facts(frozenset({("a",)})))
    assert narrowed.locals == scope.locals
    assert narrowed.facts.present == {("a",)}


def test_the_count_schema() -> None:
    assert COUNT.schema == {"type": "integer", "minimum": 0}
    assert schema("size(input.tags)") == {"type": "integer", "minimum": 0}


SAMPLE: JsonValue = {
    "type": "object",
    "properties": {
        "id": {"type": "string", "minLength": 1},
        "span": {"type": "array", "prefixItems": [{"$ref": "#/$defs/grams"}], "items": False},
    },
    "required": ["id", "span"],
    "additionalProperties": False,
}

SAMPLES = {
    "input": Type(
        {
            "type": "object",
            "properties": {
                "samples": {
                    "type": "array",
                    "items": {"$ref": "#/$defs/sample"},
                    "minItems": 1,
                    "maxItems": 9,
                    "uniqueItems": True,
                },
                "few": {"$ref": "#/$defs/few"},
                "least": {"type": "array", "items": {"type": "string"}, "minItems": 2},
                "open": {"type": "array", "items": {"type": "string"}},
                "maybe": {"type": ["array", "null"], "items": {"type": "string"}, "maxItems": 4},
                "named": {"type": "object", "additionalProperties": {"type": "integer"}},
            },
            "required": ["samples", "few", "least", "open", "maybe", "named"],
            "additionalProperties": False,
            "$defs": {
                "sample": SAMPLE,
                "few": {"type": "array", "items": {"type": "string"}, "maxItems": 3},
                "grams": {"type": "number", "minimum": 0},
            },
        }
    )
}


@pytest.mark.parametrize(
    ("text", "items", "bounds"),
    [
        ("input.samples.map(s, s.id)", "string", {"minItems": 1, "maxItems": 9}),
        ("input.samples.map(s, s.id).map(i, size(i))", "integer", {"minItems": 1, "maxItems": 9}),
        ("input.few.map(s, s)", "string", {"maxItems": 3}),
        ("input.least.map(s, s)", "string", {"minItems": 2}),
        ("input.maybe != null ? input.maybe.map(s, s) : ['']", "string", {}),
        ("input.open.map(s, s)", "string", {}),
        ("input.samples.filter(s, true).map(s, s.id)", "string", {}),
        ("input.named.map(k, k)", "string", {}),
        ("[1, 2].map(n, n)", "integer", {}),
    ],
)
def test_a_mapped_list_has_the_length_of_its_list(
    text: str, items: str, bounds: JsonObject
) -> None:
    assert schema(text, variables=SAMPLES) == {"type": "array", "items": {"type": items}, **bounds}


def test_a_computed_value_carries_the_definitions_of_what_has_no_type() -> None:
    """They are the definitions of the whole value, wherever in it the reference lies."""
    found = schema("input.samples.map(s, {'all': [s]})", variables=SAMPLES)
    assert isinstance(found, dict)
    assert (found["minItems"], found["maxItems"]) == (1, 9)
    definitions = found["$defs"]
    assert isinstance(definitions, dict)
    assert definitions["t0.grams"] == {"type": "number", "minimum": 0}
    span = Type(found).child("items", "properties", "all", "items", "properties", "span")
    assert span.schema == {
        "type": "array",
        "prefixItems": [{"$ref": "#/$defs/t0.grams"}],
        "items": False,
    }
    assert assignable(Type(found), Type(found)) == Assignable()


def test_spans_sort_the_diagnostics() -> None:
    found = diagnostics("zzz + yyy == input.qqqqqq")
    assert [d["span"] for d in found] == [
        {"start": 0, "end": 3},
        {"start": 6, "end": 9},
        {"start": 19, "end": 25},
    ]


@pytest.mark.parametrize("depth", [100, 101, 1000, 2000])
def test_a_pattern_of_any_nesting_is_checked_without_failing(depth: int) -> None:
    pattern = "(" * depth + "a" + ")" * depth
    assert schema(f"input.id.matches('{pattern}')") == {"type": "boolean"}


NARROWING = {
    "input": Type(
        {
            "type": "object",
            "properties": {
                "o": {
                    "type": ["object", "null"],
                    "properties": {"p": {"type": ["integer", "null"]}},
                    "required": ["p"],
                    "additionalProperties": False,
                },
                "opt": {
                    "type": "object",
                    "properties": {"x": {"type": "integer"}},
                    "additionalProperties": False,
                },
            },
            "required": ["o", "opt"],
            "additionalProperties": False,
        }
    )
}
"""``input.o`` may be null; ``input.opt.x`` is optional."""


def narrowing_codes(text: str) -> list[str]:
    result = check(text, NARROWING)
    assert isinstance(result, Rejected), text
    return [diagnostic.code for diagnostic in result.diagnostics]


@pytest.mark.parametrize(
    "text",
    [
        "input.o != null && input.opt.x > 0 && input.o.p == null",
        "input.o != null && (input.opt.x > 0 && input.o.p == null)",
        "input.o == null || input.opt.x > 0 || input.o.p == null",
        "input.o == null || (input.opt.x > 0 || input.o.p == null)",
        "input.o != null && input.opt.x > 0 ? input.o.p == null : false",
        "input.o == null || input.opt.x > 0 ? true : input.o.p == null",
        "!(input.o == null || input.opt.x > 0) && input.o.p == null",
        "!(input.o != null && input.opt.x > 0) || input.o.p == null",
        "input.opt.x > 0 && input.o != null && input.o.p == null",
    ],
)
def test_a_mistake_in_a_logical_expression_keeps_the_facts_of_the_rest(text: str) -> None:
    assert narrowing_codes(text) == ["PGX205"]


@pytest.mark.parametrize(
    ("text", "found"),
    [
        # Without the test of null, both mistakes are real.
        ("input.opt.x > 0 && input.o.p == null", ["PGX205", "PGX206"]),
        # The facts of '&&' hold where it is true, those of '||' where it is false.
        ("input.o != null || input.opt.x > 0 || input.o.p == null", ["PGX205", "PGX206"]),
        ("input.o == null && input.opt.x > 0 && input.o.p == null", ["PGX205", "PGX206"]),
        ("input.o != null && input.opt.x > 0 ? false : input.o.p == null", ["PGX205", "PGX206"]),
        ("!(input.o != null && input.opt.x > 0) && input.o.p == null", ["PGX205", "PGX206"]),
        # An operand that is not a bool brings no facts.
        ("input.o != null && 1 && input.o.p == null", ["PGX117"]),
        ("-(input.o != null && input.opt.x > 0) && input.o.p == null", ["PGX205", "PGX206"]),
        ("-(input.o == null || input.opt.x > 0) && input.o.p == null", ["PGX205", "PGX206"]),
        ("-(input.o == null || input.opt.x > 0) || input.o.p == null", ["PGX205", "PGX206"]),
        ("-(input.o != null && input.opt.x > 0) || input.o.p == null", ["PGX205", "PGX206"]),
    ],
)
def test_the_facts_kept_past_a_mistake_are_only_those_that_hold(
    text: str, found: list[str]
) -> None:
    assert narrowing_codes(text) == found


# --- Types that differ only in the order their schemas list things ------------------------------

XY: JsonObject = {"type": "string", "enum": ["x", "y"]}
YX: JsonObject = {"type": "string", "enum": ["y", "x"]}
VARIANT_A: JsonObject = {
    "type": "object",
    "properties": {"kind": {"type": "string", "const": "a"}, "n": {"type": "integer"}},
    "required": ["kind", "n"],
    "additionalProperties": False,
}
VARIANT_B: JsonObject = {
    "type": "object",
    "properties": {"kind": {"type": "string", "const": "b"}, "s": {"type": "string"}},
    "required": ["kind", "s"],
    "additionalProperties": False,
}
AB_UNION: JsonObject = {"oneOf": [VARIANT_A, VARIANT_B]}
BA: list[JsonValue] = [VARIANT_B, VARIANT_A]
BA_UNION: JsonObject = {"anyOf": BA}


def _within(kind: str, schema: JsonObject) -> JsonObject:
    match kind:
        case "map":
            return {"type": "object", "additionalProperties": schema}
        case "list":
            return {"type": "array", "items": schema}
        case "object":
            return {
                "type": "object",
                "properties": {"f": schema},
                "required": ["f"],
                "additionalProperties": False,
            }
        case _:
            return schema


@pytest.mark.parametrize("kind", ["plain", "map", "list", "object"])
@pytest.mark.parametrize(
    ("first", "second"), [(XY, YX), (AB_UNION, BA_UNION)], ids=["enum", "union"]
)
def test_a_conditional_joins_types_listed_in_another_order(
    kind: str, first: JsonObject, second: JsonObject
) -> None:
    variables = {"a": Type(_within(kind, first)), "b": Type(_within(kind, second))}
    for text in ("true ? a : b", "false ? b : a", "a == b", "[a, b]", "{'p': a, 'q': b}"):
        assert isinstance(check(text, variables), Checked), text


@pytest.mark.parametrize(
    ("first", "second"),
    [
        (
            {"type": ["string", "null"], "enum": ["x", "y", None]},
            {"type": ["null", "string"], "enum": [None, "y", "x"]},
        ),
        ({"oneOf": [VARIANT_A, VARIANT_B, {"type": "null"}]}, {"anyOf": [{"type": "null"}, *BA]}),
    ],
    ids=["enum", "union"],
)
def test_a_conditional_joins_nullable_types_listed_in_another_order(
    first: JsonObject, second: JsonObject
) -> None:
    assert isinstance(check("true ? a : b", {"a": Type(first), "b": Type(second)}), Checked)


def test_a_conditional_still_refuses_different_enumerations_and_variants() -> None:
    other_enum: JsonObject = {"type": "string", "enum": ["x", "z"]}
    variables = {
        "a": Type(_within("map", XY)),
        "b": Type(_within("map", other_enum)),
        "u": Type(AB_UNION),
        "v": Type({"oneOf": [VARIANT_A, {**VARIANT_B, "required": ["kind"]}]}),
    }
    for text in ("true ? a : b", "true ? u : v"):
        result = check(text, variables)
        assert isinstance(result, Rejected), text
        assert [d.code for d in result.diagnostics] == ["PGX208"], text


# --- Tuples ---------------------------------------------------------------------------------------

TUPLE: JsonObject = {
    "type": "array",
    "prefixItems": [{"type": "string"}],
    "items": {"type": "integer"},
}


@pytest.mark.parametrize("text", ["input[0]", "input[1] + 1", "size(input)", "input"])
def test_reading_a_tuple_is_pgx217_where_it_is_read(text: str) -> None:
    result = check(text, {"input": Type(TUPLE)})
    assert isinstance(result, Rejected), text
    (diagnostic,) = result.diagnostics
    start = text.index("input")
    assert (diagnostic.code, diagnostic.span) == ("PGX217", Span(start, start + 5)), text


@pytest.mark.parametrize(
    "schema",
    [
        TUPLE,
        {**TUPLE, "items": False},
        {"type": "array", "prefixItems": [{"type": "integer"}], "items": {"type": "integer"}},
        {"type": "array", "prefixItems": [], "items": {"type": "integer"}},
    ],
)
def test_a_tuple_field_is_pgx217_where_it_is_read(schema: JsonObject) -> None:
    record: JsonObject = {
        "type": "object",
        "properties": {"t": schema, "n": {"type": "integer"}},
        "required": ["t", "n"],
        "additionalProperties": False,
    }
    result = check("input.n + input.t[1]", {"input": Type(record)})
    assert isinstance(result, Rejected)
    (diagnostic,) = result.diagnostics
    text = "input.n + input.t[1]"
    assert (diagnostic.code, diagnostic.span) == ("PGX217", Span(10, 17)), text
    assert diagnostic.actual == "/properties/t"
    assert isinstance(check("input.n + 1", {"input": Type(record)}), Checked)


def test_a_tuple_that_is_not_read_is_no_error() -> None:
    assert isinstance(
        check("other + 1", {"input": Type(TUPLE), "other": Type({"type": "integer"})}), Checked
    )
