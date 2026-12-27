"""The eight deterministic metrics of the standard library ``std``, computed natively.

Each metric reads the input of the metric contract, ``{"case": r, "observation": o}``, and nothing
else, and gives an exact value from 0 to 1 by the definitions of the library's ``metrics.md``; its
output is ``{"score": s}``, ``s`` the value cut to six decimal places toward zero. A metric always
completes: where its definition needs something the record or the observation does not give, the
value is 0.
"""

from collections.abc import Callable, Hashable, Iterator, Sequence
from fractions import Fraction
from typing import TYPE_CHECKING

from jsonschema import Draft202012Validator
from jsonschema.exceptions import SchemaError

from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.canonical import Canonical, canonical
from processgrid.core.cel.validity import Declared
from processgrid.core.evaluation.exact import cut, exact, is_number, json_key
from processgrid.core.schema.types import Type

if TYPE_CHECKING:
    from decimal import Decimal

ZERO = Fraction(0)
ONE = Fraction(1)

_SCHEMA_MAPS = frozenset(
    {"properties", "patternProperties", "$defs", "definitions", "dependentSchemas"}
)
"""The keywords whose value maps names to schemas."""
_SCHEMA_LISTS = frozenset({"prefixItems", "allOf", "anyOf", "oneOf"})
"""The keywords whose value is a list of schemas."""
_SCHEMA_ONE = frozenset(
    {
        "items",
        "additionalProperties",
        "not",
        "if",
        "then",
        "else",
        "contains",
        "propertyNames",
        "unevaluatedItems",
        "unevaluatedProperties",
    }
)
"""The keywords whose value is one schema."""
_REFERENCES = ("$ref", "$dynamicRef")
_ANCHORS = ("$anchor", "$dynamicAnchor")
_TOOL_MEMBERS = frozenset({"skill", "input"})


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _parts(metric_input: JsonValue) -> tuple[JsonObject, JsonObject, JsonObject]:
    """Return the record, its metadata and the observation of the input of a metric."""
    case = _object(_object(metric_input).get("case"))
    return case, _object(case.get("metadata")), _object(_object(metric_input).get("observation"))


def _completed(observation: JsonObject) -> bool:
    return "output" in observation and "error" not in observation


def distance(first: Sequence[Hashable], second: Sequence[Hashable]) -> int:
    """Return the Levenshtein distance of two sequences: insertions, deletions, substitutions."""
    previous = list(range(len(second) + 1))
    for i, item in enumerate(first, 1):
        current = [i]
        for j, other in enumerate(second, 1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (item != other))
            )
        previous = current
    return previous[-1]


def similarity(first: Sequence[Hashable], second: Sequence[Hashable]) -> Fraction:
    """Return 1 less the edit distance over the longer length; 1 when both are empty."""
    longest = max(len(first), len(second))
    if longest == 0:
        return ONE
    return 1 - Fraction(distance(first, second), longest)


def exact_match(metric_input: JsonValue) -> Fraction:
    """1 when the run completed with the output the record expects, compared as JSON data."""
    case, _, observation = _parts(metric_input)
    if "expected" not in case or not _completed(observation):
        return ZERO
    return ONE if json_equal(case["expected"], observation["output"]) else ZERO


def _text(value: JsonValue) -> str | None:
    """Return the text of a value: a string itself, else its canonical JSON, or ``None``."""
    if isinstance(value, str):
        return value
    written = canonical(value)
    return written.data.decode() if isinstance(written, Canonical) else None


def fuzzy_match(metric_input: JsonValue) -> Fraction:
    """Return the similarity of the texts of the expected output and the output."""
    case, _, observation = _parts(metric_input)
    if "expected" not in case or not _completed(observation):
        return ZERO
    expected, output = _text(case["expected"]), _text(observation["output"])
    if expected is None or output is None:
        return ZERO
    return similarity(expected, output)


def _schema_places(schema: JsonValue) -> Iterator[JsonObject]:
    """Yield every object at a place the dialect reads as a schema, ``schema`` first."""
    if not isinstance(schema, dict):
        return
    yield schema
    for keyword, value in schema.items():
        if keyword in _SCHEMA_ONE:
            yield from _schema_places(value)
        elif keyword in _SCHEMA_LISTS and isinstance(value, list):
            for item in value:
                yield from _schema_places(item)
        elif keyword in _SCHEMA_MAPS and isinstance(value, dict):
            for item in value.values():
                yield from _schema_places(item)


def _resolves(schema: JsonObject, reference: str, anchors: frozenset[str]) -> bool:
    """Whether ``reference`` names a place inside ``schema`` that holds a schema."""
    if not reference.startswith("#"):
        return False
    fragment = reference[1:]
    if fragment and not fragment.startswith("/"):
        return fragment in anchors
    found: JsonValue = schema
    for token in fragment.split("/")[1:]:
        name = token.replace("~1", "/").replace("~0", "~")
        if isinstance(found, dict) and name in found:
            found = found[name]
        elif isinstance(found, list) and name.isdigit() and int(name) < len(found):
            found = found[int(name)]
        else:
            return False
    return isinstance(found, dict | bool)


def references_resolve(schema: JsonObject) -> bool:
    """Whether every reference at a place read as a schema resolves inside ``schema`` alone."""
    places = list(_schema_places(schema))
    anchors = frozenset(
        str(place[name])
        for place in places
        for name in _ANCHORS
        if isinstance(place.get(name), str)
    )
    return all(
        _resolves(schema, str(place[name]), anchors)
        for place in places
        for name in _REFERENCES
        if name in place
    )


def schema_validity(metric_input: JsonValue) -> Fraction:
    """1 when the output is valid against the ``outputSchema`` the record's metadata gives."""
    _, metadata, observation = _parts(metric_input)
    schema = metadata.get("outputSchema")
    if not isinstance(schema, dict) or not _completed(observation):
        return ZERO
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError:
        return ZERO
    if not references_resolve(schema):
        return ZERO
    return ONE if Declared(Type(schema)).admits(observation["output"]) else ZERO


type _Item = tuple[str, Hashable | None]
"""An expected call: the name of the skill and the key of its input, ``None`` for any input."""


def _expected_items(listed: JsonValue) -> set[_Item] | None:
    if not isinstance(listed, list):
        return None
    items: set[_Item] = set()
    for item in listed:
        if isinstance(item, str):
            items.add((item, None))
        elif (
            isinstance(item, dict)
            and frozenset(item) == _TOOL_MEMBERS
            and isinstance(item["skill"], str)
        ):
            items.add((item["skill"], json_key(item["input"])))
        else:
            return None
    return items


def _matches(item: _Item, call: JsonObject) -> bool:
    skill, wanted = item
    return call.get("skill") == skill and (wanted is None or json_key(call.get("input")) == wanted)


def tool_correctness(metric_input: JsonValue) -> Fraction:
    """Return the expected calls matched over those and the skills of unmatched calls."""
    _, metadata, observation = _parts(metric_input)
    expected = _expected_items(metadata.get("expectedTools"))
    if expected is None:
        return ZERO
    listed = observation.get("toolCalls")
    calls = [_object(call) for call in listed] if isinstance(listed, list) else []
    matched = {item for item in expected if any(_matches(item, call) for call in calls)}
    unmatched = {
        str(call.get("skill"))
        for call in calls
        if not any(_matches(item, call) for item in expected)
    }
    if not expected and not unmatched:
        return ONE
    return Fraction(len(matched), len(expected) + len(unmatched))


def path_match(metric_input: JsonValue) -> Fraction:
    """Return the similarity of the observed path and the ``expectedPath`` of the record."""
    _, metadata, observation = _parts(metric_input)
    expected = metadata.get("expectedPath")
    path = observation.get("path")
    if not isinstance(expected, list) or not all(isinstance(step, str) for step in expected):
        return ZERO
    taken = [str(step) for step in path] if isinstance(path, list) else []
    return similarity([str(step) for step in expected], taken)


def _count(value: JsonValue) -> int | None:
    """Return a non-negative integer of the data, an integral decimal included; else ``None``."""
    if not is_number(value):
        return None
    number = exact(value)
    if number.denominator != 1 or number < 0:
        return None
    return number.numerator


def within_limit(measured: int, limit: int) -> Fraction:
    """1 when ``measured`` is at most ``limit``, and ``limit`` over ``measured`` otherwise."""
    if measured <= limit:
        return ONE
    return Fraction(limit, measured)


def latency(metric_input: JsonValue) -> Fraction:
    """Return the score of the latency of the run against the ``latencyLimit``."""
    _, metadata, observation = _parts(metric_input)
    limit, measured = _count(metadata.get("latencyLimit")), _count(observation.get("latency"))
    if limit is None or measured is None:
        return ZERO
    return within_limit(measured, limit)


def tokens(metric_input: JsonValue) -> Fraction:
    """Return the score of the tokens of the run, input and output added, against ``tokenLimit``."""
    _, metadata, observation = _parts(metric_input)
    used = _object(observation.get("tokens"))
    limit = _count(metadata.get("tokenLimit"))
    counted = [_count(used.get("input")), _count(used.get("output"))]
    if limit is None or None in counted:
        return ZERO
    return within_limit(sum(n for n in counted if n is not None), limit)


def cost(metric_input: JsonValue) -> Fraction:
    """Return the score of the cost of the run against the ``costLimit``, in one currency."""
    _, metadata, observation = _parts(metric_input)
    limit, spent = metadata.get("costLimit"), _object(observation.get("cost"))
    if not isinstance(limit, dict) or set(limit) != {"amount", "currency"}:
        return ZERO
    currency = limit["currency"]
    amount, measured = _count(limit["amount"]), _count(spent.get("amount"))
    if (
        not isinstance(currency, str)
        or len(currency) != 3
        or not currency.isascii()
        or not currency.isupper()
        or amount is None
        or measured is None
        or spent.get("currency") != currency
    ):
        return ZERO
    return within_limit(measured, amount)


METRICS: dict[str, Callable[[JsonValue], Fraction]] = {
    "exact-match": exact_match,
    "fuzzy-match": fuzzy_match,
    "schema-validity": schema_validity,
    "tool-correctness": tool_correctness,
    "path-match": path_match,
    "latency": latency,
    "tokens": tokens,
    "cost": cost,
}
"""The deterministic metrics of ``std``, by the name that configures the adapter ``std/metric``."""


def value(metric: str, metric_input: JsonValue) -> Fraction:
    """Return the exact value of the metric ``metric``; ``KeyError`` for a metric ``std`` lacks."""
    return METRICS[metric](metric_input)


def answer(metric: str, metric_input: JsonValue) -> JsonObject:
    """Return the output of the metric ``metric``: ``{"score": s}``, the value cut to six places."""
    score: int | Decimal = cut(value(metric, metric_input))
    return {"score": score}
