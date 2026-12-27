"""The deterministic metrics of the standard library, by the examples of their definitions."""

from decimal import Decimal
from fractions import Fraction

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation import metrics
from processgrid.core.evaluation.metrics import (
    METRICS,
    distance,
    references_resolve,
    similarity,
    value,
    within_limit,
)

F = Fraction
OBSERVATION: JsonObject = {
    "output": {"ph": 7},
    "path": ["read", "done"],
    "toolCalls": [],
    "latency": 1000,
    "tokens": {"input": 300, "output": 20},
    "cost": {"amount": 4, "currency": "EUR"},
}


def given(
    *, expected: JsonValue = None, metadata: JsonValue = None, **observed: JsonValue
) -> JsonObject:
    case: JsonObject = {"input": {}}
    if expected is not None:
        case["expected"] = expected
    if metadata is not None:
        case["metadata"] = metadata
    observation = {**OBSERVATION, **observed}
    if "error" in observed:
        del observation["output"]
    return {"case": case, "observation": observation}


def test_the_eight_metrics() -> None:
    assert sorted(METRICS) == sorted(
        [
            "exact-match",
            "fuzzy-match",
            "schema-validity",
            "tool-correctness",
            "path-match",
            "latency",
            "tokens",
            "cost",
        ]
    )
    with pytest.raises(KeyError):
        value("bleu", given())


def test_the_answer_is_the_value_cut_to_six_places() -> None:
    assert metrics.answer("fuzzy-match", given(expected="kitten", output="sitting")) == {
        "score": Decimal("0.571428")
    }
    assert metrics.answer("exact-match", given(expected={"ph": 7})) == {"score": 1}
    assert metrics.answer("exact-match", given(expected={"ph": 8})) == {"score": 0}


@pytest.mark.parametrize(
    ("first", "second", "steps"),
    [("kitten", "sitting", 3), ("", "", 0), ("", "abc", 3), ("abc", "", 3), ("ab", "ba", 2)],
)
def test_edit_distance(first: str, second: str, steps: int) -> None:
    assert distance(first, second) == steps
    assert distance(second, first) == steps


def test_similarity() -> None:
    assert similarity("", "") == 1
    assert similarity("", "a") == 0
    assert similarity("kitten", "sitting") == F(4, 7)
    assert similarity(["a", "b"], ["a", "b"]) == 1


def test_exact_match() -> None:
    assert value("exact-match", given(expected={"ph": Decimal("7.00")})) == 1
    assert value("exact-match", given(expected={"ph": Decimal("7.1")})) == 0
    assert value("exact-match", given()) == 0
    assert value("exact-match", given(expected={"ph": 7}, error={"type": "timeout"})) == 0
    assert value("exact-match", given(expected=None, output=None)) == 0
    assert value("exact-match", {"case": {"expected": None}, "observation": {"output": None}}) == 1
    # A run that failed did not complete, whatever output its observation holds.
    failed: JsonObject = {"output": None, "error": {"type": "timeout"}}
    assert value("exact-match", {"case": {"expected": None}, "observation": failed}) == 0


def test_fuzzy_match() -> None:
    assert value("fuzzy-match", given(expected="kitten", output="sitting")) == F(4, 7)
    assert value("fuzzy-match", given(expected="", output="")) == 1
    assert value("fuzzy-match", given(expected="🧪a", output="🧪b")) == F(1, 2)
    assert value("fuzzy-match", given(expected={"b": 1, "a": 2}, output='{"a":2,"b":1}')) == 1
    assert value("fuzzy-match", given(expected="x", error={"type": "timeout"})) == 0
    assert value("fuzzy-match", given()) == 0
    no_text = Decimal("7.2500000000000000001")
    assert value("fuzzy-match", given(expected=no_text, output="7.25")) == 0
    assert value("fuzzy-match", given(expected="7.25", output=no_text)) == 0


SCHEMA: JsonObject = {
    "type": "object",
    "properties": {"ph": {"$ref": "#/$defs/ph"}},
    "required": ["ph"],
    "$defs": {"ph": {"type": "number", "maximum": 14}},
}


def test_schema_validity() -> None:
    assert value("schema-validity", given(metadata={"outputSchema": SCHEMA})) == 1
    assert (
        value("schema-validity", given(metadata={"outputSchema": SCHEMA}, output={"ph": 15})) == 0
    )
    assert value("schema-validity", given(metadata={"outputSchema": SCHEMA}, error={})) == 0
    assert value("schema-validity", given(metadata={})) == 0
    assert value("schema-validity", given(metadata={"outputSchema": True})) == 0
    assert value("schema-validity", given(metadata={"outputSchema": {"type": "nothing"}})) == 0
    broken: JsonValue = {**SCHEMA, "properties": {"ph": {"$ref": "#/$defs/missing"}}}
    assert value("schema-validity", given(metadata={"outputSchema": broken})) == 0
    # A reference that does not resolve fails the schema even where the output does not reach it.
    unused: JsonValue = {**SCHEMA, "$defs": {"ph": True, "other": {"$ref": "#/$defs/missing"}}}
    assert value("schema-validity", given(metadata={"outputSchema": unused})) == 0


DIALECT: list[tuple[JsonObject, JsonValue, int]] = [
    ({"type": "string", "format": "date-time"}, "not-a-date", 1),
    ({"format": "time"}, "noon", 1),
    ({"format": "duration"}, "long", 1),
    ({"format": "uri"}, "no uri", 1),
    ({"format": "hostname"}, "not a host!", 1),
    ({"format": "unknown-format"}, "x", 1),
    ({"format": "date"}, "2026-03-02", 1),
    ({"format": "date"}, "2026-13-02", 1),
    ({"format": "email"}, "kim@example.org", 1),
    ({"format": "email"}, "kim", 1),
    ({"format": "idn-email"}, "kim", 1),
    ({"format": "ipv4"}, "192.0.2.1", 1),
    ({"format": "ipv4"}, "192.0.2", 1),
    ({"format": "ipv6"}, "2001:db8::1", 1),
    ({"format": "ipv6"}, "2001:db8::g", 1),
    ({"format": "uuid"}, "123e4567-e89b-12d3-a456-426614174000", 1),
    ({"format": "uuid"}, "123e4567e89b12d3a456426614174000", 1),
    ({"format": "regex"}, "a+", 1),
    ({"format": "regex"}, "(", 1),
    ({"format": "date"}, 7, 1),
    ({"pattern": "^(?=a)a"}, "a", 1),
    ({"pattern": "^(?=b)a"}, "a", 0),
    ({"pattern": "^(?!b)a$"}, "a", 1),
    ({"pattern": "(?<=a)b"}, "ab", 1),
    ({"pattern": "^a$"}, "a\n", 0),
    ({"pattern": "^\\d$"}, "٣", 0),
    ({"pattern": "^\\d$"}, "3", 1),
    ({"pattern": "b"}, "abc", 1),
    ({"patternProperties": {"^(?=x)": {"type": "integer"}}}, {"xy": "1"}, 0),
    ({"patternProperties": {"^(?=x)": {"type": "integer"}}}, {"xy": 1, "y": "1"}, 1),
    ({"type": "integer"}, Decimal("1.0"), 1),
    ({"multipleOf": Decimal("0.1")}, Decimal("0.3"), 1),
    ({"multipleOf": Decimal("0.1")}, Decimal("0.35"), 0),
    ({"type": "number"}, True, 0),
    ({"uniqueItems": True}, [1, Decimal("1.0")], 0),
    ({"uniqueItems": True}, [1, True], 1),
    ({"items": {"pattern": "^a$"}}, ["a\n"], 0),
    ({"prefixItems": [{"pattern": "^a$"}]}, ["a\n"], 0),
    ({"allOf": [{"pattern": "^a$"}]}, "a\n", 0),
    ({"properties": {"p": {"pattern": "^a$"}}}, {"p": "a\n"}, 0),
    ({"$defs": {"d": {"pattern": "^a$"}}, "$ref": "#/$defs/d"}, "a\n", 0),
    ({"not": {"not": {"pattern": "^a$"}}}, "a\n", 0),
    ({"patternProperties": {"^a$": False}}, {"a\n": 1}, 1),
    ({"patternProperties": {"^a$": False}}, {"a": 1}, 0),
    ({"patternProperties": {"^a$": True}, "additionalProperties": False}, {"a\n": 1}, 0),
    ({"dependentSchemas": {"p": {"pattern": "^a$"}}}, {"p": 1}, 1),
    ({"properties": {"pattern": {"type": "string"}}}, {"pattern": "^a$"}, 1),
    ({"const": {"pattern": "^a$"}}, {"pattern": "^a$"}, 1),
    (
        {"$schema": "http://json-schema.org/draft-07/schema#", "prefixItems": [{"type": "string"}]},
        [1],
        0,
    ),
    ({"type": "integer"}, Decimal("1.5"), 0),
    ({"multipleOf": 2}, "x", 1),
    ({"multipleOf": 2}, 3, 0),
    ({"multipleOf": 2}, True, 1),
    ({"enum": [{"pattern": "^a$"}]}, {"pattern": "^a$"}, 1),
    ({"const": {"x": {"pattern": "^a$"}}}, {"x": {"pattern": "^a$"}}, 1),
    ({"const": [{"pattern": "^a$"}]}, [{"pattern": "^a$"}], 1),
    ({"$defs": {"a": {"$ref": "#/$defs/a"}}, "$ref": "#/$defs/a"}, 1, 0),
    ({"pattern": "^\\s$"}, "\xa0", 1),
    ({"pattern": "^\\s$"}, "\u2003", 1),
    ({"pattern": "^(?=a)a"}, "b", 0),
    ({"pattern": "(?<=P)a"}, "Paris", 1),
    ({"pattern": "(?<!P)a"}, "Paris", 0),
    ({"pattern": "^\\u{1F600}$"}, "😀", 1),
    ({"pattern": "^.$"}, "😀", 1),
    ({"pattern": "^\\p{Lu}$"}, "Á", 1),
    ({"pattern": "(?<n>a)\\k<n>"}, "aa", 1),
    ({"pattern": "\\bcat\\b"}, "concatenate", 0),
    ({"pattern": "\\a"}, "a", 0),
    ({"pattern": "(?P<n>a)"}, "a", 0),
    ({"pattern": "a{2,1}"}, "a", 0),
    ({"patternProperties": {"(": True}}, {}, 0),
    ({"$defs": {"unused": {"pattern": "\\a"}}}, "x", 0),
    ({"definitions": {"unused": {"pattern": "\\a"}}}, "x", 0),
    ({"properties": {"pattern": {"const": "\\a"}}}, {"pattern": "\\a"}, 1),
    ({"contentMediaType": "application/json"}, "{", 1),
    ({"format": "regex"}, "(", 1),
]
"""Schemas, outputs and their score by ``library/std/metrics.md``: every ``format`` and content
keyword is an annotation; a pattern is a regular expression of ECMA-262 with the flag ``u``, and one
that is not makes the schema not valid, wherever it stands; numbers are exact."""


@pytest.mark.parametrize(("schema", "output", "score"), DIALECT)
def test_schema_validity_is_json_schema_standing_alone(
    schema: JsonObject, output: JsonValue, score: int
) -> None:
    assert (
        value("schema-validity", given(metadata={"outputSchema": schema}, output=output)) == score
    )


@pytest.mark.parametrize(
    "schema",
    [
        {"$defs": {"a b": {"type": "integer"}}, "$ref": "#/$defs/a%20b"},
        {
            "$id": "http://e/root",
            "$defs": {"y": {"type": "integer"}},
            "$ref": "http://e/root#/$defs/y",
        },
        {
            "$defs": {
                "x": {"$id": "http://e/x", "$defs": {"y": {"type": "integer"}}, "$ref": "#/$defs/y"}
            },
            "$ref": "#/$defs/x",
        },
    ],
)
def test_schema_validity_follows_references_inside_the_schema(schema: JsonObject) -> None:
    assert value("schema-validity", given(metadata={"outputSchema": schema}, output=1)) == 1
    assert value("schema-validity", given(metadata={"outputSchema": schema}, output="1")) == 0


REFERENCES: list[tuple[JsonObject, bool]] = [
    ({"$ref": "#"}, True),
    ({"$defs": {"a": True}, "items": {"$ref": "#/$defs/a"}}, True),
    ({"$defs": {"a": {"$anchor": "here"}}, "not": {"$ref": "#here"}}, True),
    ({"$dynamicAnchor": "meta", "anyOf": [{"$dynamicRef": "#meta"}]}, True),
    ({"$defs": {"a~b": {}, "c/d": {}}, "allOf": [{"$ref": "#/$defs/a~0b"}]}, True),
    ({"$defs": {"c/d": {}}, "allOf": [{"$ref": "#/$defs/c~1d"}]}, True),
    ({"prefixItems": [{}, {"$ref": "#/prefixItems/0"}]}, True),
    ({"prefixItems": [{}], "items": {"$ref": "#/prefixItems/1"}}, False),
    ({"prefixItems": [{}], "items": {"$ref": "#/prefixItems/x"}}, False),
    ({"properties": {"a": {"$ref": "#/$defs/none"}}}, False),
    ({"properties": {"a": {"$ref": "other.json"}}}, False),
    ({"properties": {"a": {"$ref": "#nowhere"}}}, False),
    ({"const": {"$ref": "#/nowhere"}}, True),
    ({"enum": [{"$ref": "#/nowhere"}]}, True),
    ({"$defs": {"n": 3}, "not": {"$ref": "#/$defs/n"}}, False),
    ({"if": {"$ref": "#/x"}}, False),
    ({"patternProperties": {"a": {"$ref": "#/x"}}}, False),
    ({"dependentSchemas": {"a": {"$ref": "#/x"}}}, False),
    ({"oneOf": [{"$ref": "#/x"}]}, False),
    ({"unevaluatedProperties": {"$ref": "#/x"}}, False),
    ({"allOf": "not a list"}, True),
    ({"properties": "not an object"}, True),
    # The fragment is percent-decoded before it is read as a pointer (RFC 6901, section 6).
    ({"$defs": {"a b": {}}, "$ref": "#/$defs/a%20b"}, True),
    (
        {
            "$defs": {"a/b": {}, "%": {}},
            "allOf": [{"$ref": "#/$defs/a~1b"}, {"$ref": "#/$defs/%25"}],
        },
        True,
    ),
    ({"$defs": {"a%20b": {}}, "$ref": "#/$defs/a%20b"}, False),
    ({"$defs": {"a": {"$anchor": "h"}}, "$ref": "#%68"}, True),
    ({"$defs": {"a": {}}, "$ref": "#/$defs/a%2"}, False),
    # An index of an array has no sign and no leading zero.
    ({"prefixItems": [{}, {}], "items": {"$ref": "#/prefixItems/01"}}, False),
    ({"prefixItems": [{}, {}], "items": {"$ref": "#/prefixItems/-1"}}, False),
    ({"prefixItems": [{}, {}], "items": {"$ref": "#/prefixItems/10"}}, False),
    (
        {"prefixItems": [{}, {}, {}, {}, {}, {}, {}, {}, {}, {}, {}], "$ref": "#/prefixItems/10"},
        True,
    ),
    ({"$ref": "#/"}, False),
    ({"$defs": {"": {}}, "$ref": "#/$defs/"}, True),
    # The root's $id names it: a reference by that URI, or relative to it, resolves inside it.
    ({"$id": "http://e/root", "$defs": {"y": {}}, "$ref": "http://e/root#/$defs/y"}, True),
    ({"$id": "http://e/root", "$defs": {"y": {}}, "$ref": "root#/$defs/y"}, True),
    ({"$id": "http://e/root#", "$defs": {"y": {}}, "$ref": "http://e/root#/$defs/y"}, True),
    ({"$id": "http://e/root", "$defs": {"y": {}}, "$ref": "http://e/other#/$defs/y"}, False),
    ({"$id": "urn:example:root", "$defs": {"y": {}}, "$ref": "#/$defs/y"}, True),
    ({"$id": "urn:example:root", "$defs": {"y": {}}, "$ref": "urn:example:root#/$defs/y"}, True),
    ({"$id": "http://e/root", "$defs": {"a": {"$anchor": "h"}}, "$ref": "http://e/root#h"}, True),
    ({"$id": "http://e/root", "$defs": {"a": {"$anchor": "h"}}, "$ref": "http://e/other#h"}, False),
    # A nested $id starts a resource: a fragment inside it is read against that resource.
    (
        {
            "$defs": {"x": {"$id": "http://e/x", "$defs": {"y": {}}, "$ref": "#/$defs/y"}},
            "$ref": "#/$defs/x",
        },
        True,
    ),
    (
        {"$defs": {"x": {"$id": "http://e/x", "$ref": "#/$defs/y"}, "y": {}}, "$ref": "#/$defs/x"},
        False,
    ),
    ({"$defs": {"x": {"$id": "x.json", "$defs": {"y": {}}}}, "$ref": "x.json#/$defs/y"}, True),
    ({"$defs": {"x": {"$id": "x.json", "$defs": {"y": {}}}}, "$ref": "x.json#/$defs/z"}, False),
    ({"$defs": {"x": {"$id": "x.json", "$anchor": "h"}}, "$ref": "x.json#h"}, True),
    ({"$defs": {"x": {"$id": "x.json", "$anchor": "h"}}, "$ref": "#h"}, False),
    ({"$defs": {"x": {"$id": "x.json"}}, "$ref": "x.json"}, True),
    ({"$defs": {"x": {"$id": "x.json"}}, "$ref": "y.json"}, False),
    # A fragment is read against the resource of its place, also when its $id is a URN.
    (
        {"$defs": {"x": {"$id": "urn:example:x", "$defs": {"y": {}}, "$ref": "#/$defs/y"}}},
        True,
    ),
    ({"$defs": {"x": {"$id": "urn:example:x", "$ref": "#/$defs/y"}, "y": {}}}, False),
    ({"$defs": {"x": {"$id": "urn:example:x", "$anchor": "h", "$ref": "#h"}}}, True),
    # A reference or an $id that is no URI reference resolves nothing.
    ({"$id": "http://e/", "$defs": {"y": {}}, "$ref": "http://[::1#/$defs/y"}, False),
    ({"$defs": {"y": {}}, "$ref": "http://[::1#/$defs/y"}, False),
    ({"$id": "http://e/", "$defs": {"x": {"$id": "http://[::1", "$ref": "#"}}}, False),
    (
        {"$id": "http://e/", "$defs": {"x": {"$id": "http://[::1", "$anchor": "h"}}, "$ref": "#h"},
        False,
    ),
    ({"$id": "http://e/", "$defs": {"x": {"$id": "http://[::1"}}}, True),
]


@pytest.mark.parametrize(("schema", "resolves"), REFERENCES)
def test_every_reference_at_a_place_of_a_schema_resolves(
    schema: JsonObject, resolves: bool
) -> None:
    assert references_resolve(schema) is resolves


def test_tool_correctness() -> None:
    calls: list[JsonValue] = [
        {"skill": "search", "version": "1.0.0", "input": {"query": "nitrate", "limit": 10}},
        {"skill": "search", "version": "1.0.0", "input": {"query": "other"}},
        {"skill": "fetch", "version": "1.0.0", "input": {}, "error": {"type": "timeout"}},
    ]
    names: JsonValue = {"expectedTools": ["search", "fetch"]}
    assert value("tool-correctness", given(metadata=names, toolCalls=calls)) == 1
    assert value(
        "tool-correctness", given(metadata={"expectedTools": ["search"]}, toolCalls=calls)
    ) == F(1, 2)
    exact_input: JsonValue = {
        "expectedTools": [
            {"skill": "search", "input": {"limit": Decimal("10.0"), "query": "nitrate"}}
        ]
    }
    # The call with another query matches no item: "search" is in U as well as "fetch".
    assert value("tool-correctness", given(metadata=exact_input, toolCalls=calls)) == F(1, 3)
    assert value("tool-correctness", given(metadata=exact_input, toolCalls=calls[:1])) == 1
    unmatched: JsonValue = {"expectedTools": [{"skill": "search", "input": {"query": "unrelated"}}]}
    assert value("tool-correctness", given(metadata=unmatched, toolCalls=calls[:1])) == 0
    assert value("tool-correctness", given(metadata={"expectedTools": []})) == 1
    assert value("tool-correctness", given(metadata={"expectedTools": []}, toolCalls=calls)) == 0
    assert value("tool-correctness", given(metadata={"expectedTools": ["a", "a"]})) == 0
    assert value("tool-correctness", given(metadata={"expectedTools": ["a"]}, toolCalls=None)) == 0
    wrong_tools: list[JsonValue] = [
        "search",
        [1],
        [{"skill": "a"}],
        [{"skill": 1, "input": {}}],
        [{"skill": "a", "input": 1, "x": 2}],
    ]
    for wrong in wrong_tools:
        assert value("tool-correctness", given(metadata={"expectedTools": wrong})) == 0
    assert value("tool-correctness", given()) == 0


def test_path_match() -> None:
    path: JsonValue = {"expectedPath": ["read", "done"]}
    assert value("path-match", given(metadata=path)) == 1
    assert value("path-match", given(metadata=path, path=["read"])) == F(1, 2)
    assert value("path-match", given(metadata={"expectedPath": []}, path=[])) == 1
    assert value("path-match", given(metadata={"expectedPath": ["a", "b"]}, path=["b", "a"])) == 0
    assert value("path-match", given(metadata=path, path=None)) == 0
    assert value("path-match", given(metadata={"expectedPath": ["a", 1]})) == 0
    assert value("path-match", given(metadata={"expectedPath": "read"})) == 0
    assert value("path-match", given()) == 0


def test_within_limit() -> None:
    assert within_limit(1000, 1000) == 1
    assert within_limit(1001, 1000) == F(1000, 1001)
    assert within_limit(0, 0) == 1
    assert within_limit(1, 0) == 0


def test_latency() -> None:
    assert value("latency", given(metadata={"latencyLimit": 1000})) == 1
    assert value("latency", given(metadata={"latencyLimit": 1000}, latency=4000)) == F(1, 4)
    assert metrics.answer("latency", given(metadata={"latencyLimit": 1000}, latency=1001)) == {
        "score": Decimal("0.999000").normalize()
    }
    assert value("latency", given(metadata={"latencyLimit": Decimal("1000.0")})) == 1
    for wrong in (-1, Decimal("1.5"), "1000", True, None):
        assert value("latency", given(metadata={"latencyLimit": wrong})) == 0
    assert value("latency", given(metadata={"latencyLimit": 10}, latency=None)) == 0
    assert value("latency", given()) == 0


def test_tokens() -> None:
    assert value("tokens", given(metadata={"tokenLimit": 320})) == 1
    assert value("tokens", given(metadata={"tokenLimit": 319})) == F(319, 320)
    assert value("tokens", given(metadata={"tokenLimit": 0}, tokens={"input": 0, "output": 0})) == 1
    assert value("tokens", given(metadata={"tokenLimit": 0})) == 0
    assert value("tokens", given(metadata={"tokenLimit": 320}, tokens={"input": 300})) == 0
    assert value("tokens", given(metadata={"tokenLimit": 320}, tokens=None)) == 0
    assert value("tokens", given(metadata={"tokenLimit": "320"})) == 0


def test_cost() -> None:
    limit: JsonValue = {"costLimit": {"amount": 4, "currency": "EUR"}}
    assert value("cost", given(metadata=limit)) == 1
    assert value("cost", given(metadata=limit, cost={"amount": 8, "currency": "EUR"})) == F(1, 2)
    assert value("cost", given(metadata=limit, cost={"amount": 1, "currency": "USD"})) == 0
    assert value("cost", given(metadata=limit, cost=None)) == 0
    wrong_limits: list[JsonValue] = [
        {"amount": 4},
        {"amount": 4, "currency": "eur"},
        {"amount": 4, "currency": "EURO"},
        {"amount": 4, "currency": "ÉUR"},
        {"amount": 4, "currency": 978},
        {"amount": -1, "currency": "EUR"},
        {"amount": 4, "currency": "EUR", "note": "x"},
        4,
    ]
    for wrong in wrong_limits:
        assert value("cost", given(metadata={"costLimit": wrong})) == 0
        currency = wrong.get("currency") if isinstance(wrong, dict) else None
        spent: JsonValue = {"amount": 1, "currency": currency}
        assert value("cost", given(metadata={"costLimit": wrong}, cost=spent)) == 0
    assert value("cost", given()) == 0


def test_a_metric_reads_nothing_but_its_input() -> None:
    for name in METRICS:
        assert value(name, None) == 0
        assert value(name, {"case": 1, "observation": []}) == 0
