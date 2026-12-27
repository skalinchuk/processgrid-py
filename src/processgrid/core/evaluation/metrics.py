"""The eight deterministic metrics of the standard library ``std``, computed natively.

Each metric reads the input of the metric contract, ``{"case": r, "observation": o}``, and nothing
else, and gives an exact value from 0 to 1 by the definitions of the library's ``metrics.md``; its
output is ``{"score": s}``, ``s`` the value cut to six decimal places toward zero. A metric always
completes: where its definition needs something the record or the observation does not give, the
value is 0.
"""

import re
from collections.abc import Callable, Hashable, Sequence
from fractions import Fraction
from typing import TYPE_CHECKING
from urllib.parse import unquote, urldefrag, urljoin

from jsonschema import Draft202012Validator

from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.canonical import Canonical, canonical
from processgrid.core.evaluation.exact import count, cut, json_key
from processgrid.core.evaluation.standalone import admits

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


class _Places:
    """The places of a schema the dialect reads as schemas, with the base URI of each.

    A place with an ``$id`` is a resource of its own: its ``$id``, resolved against the base of the
    place that encloses it, is the base of the places inside it. The root has the base ``""``
    unless its ``$id`` gives it one; ``None`` is the base of places under an ``$id`` that is not a
    URI reference, against which nothing resolves.
    """

    def __init__(self, schema: JsonObject) -> None:
        """Walk ``schema`` and record its places, resources and anchors."""
        self.places: list[tuple[JsonObject, str | None]] = []
        self.resources: dict[str, JsonObject] = {"": schema}
        self.anchors: set[tuple[str, str]] = set()
        self._walk(schema, "")

    def _walk(self, schema: JsonValue, base: str | None) -> None:
        if not isinstance(schema, dict):
            return
        identifier = schema.get("$id")
        if isinstance(identifier, str) and base is not None:
            base = _join(base, identifier)
            if base is not None:
                self.resources[base] = schema
        if base is not None:
            self.anchors.update(
                (base, str(schema[name])) for name in _ANCHORS if isinstance(schema.get(name), str)
            )
        self.places.append((schema, base))
        for keyword, value in schema.items():
            if keyword in _SCHEMA_ONE:
                self._walk(value, base)
            elif keyword in _SCHEMA_LISTS and isinstance(value, list):
                for item in value:
                    self._walk(item, base)
            elif keyword in _SCHEMA_MAPS and isinstance(value, dict):
                for item in value.values():
                    self._walk(item, base)

    def resolves(self, reference: str, base: str | None) -> bool:
        """Whether ``reference``, at a place of the base ``base``, names a schema of the places.

        The fragment is percent-decoded before it is read as a JSON pointer (RFC 6901, section 6)
        or as the name of an anchor.
        """
        if base is None:
            return False
        # The part before the fragment is joined alone: a base whose scheme has no relative
        # references, such as urn:, keeps itself for an empty one but not for a bare fragment.
        target, _, fragment = reference.partition("#")
        uri = _join(base, target)
        if uri is None:
            return False
        resource = self.resources.get(uri)
        if resource is None:
            return False
        name = unquote(fragment)
        if name and not name.startswith("/"):
            return (uri, name) in self.anchors
        return isinstance(_pointed(resource, name), dict | bool)


def _join(base: str, reference: str) -> str | None:
    """Return ``reference`` resolved against ``base``, without a fragment; ``None`` if malformed."""
    try:
        return urldefrag(urljoin(base, reference)).url
    except ValueError:
        return None


_INDEX = re.compile(r"0|[1-9][0-9]*")
"""An index of an array in a JSON pointer: no sign and no leading zero (RFC 6901, section 4)."""


def _pointed(document: JsonValue, pointer: str) -> JsonValue:
    """Return the value ``pointer`` names in ``document``, or ``None`` when it names none."""
    found = document
    for token in pointer.split("/")[1:]:
        name = token.replace("~1", "/").replace("~0", "~")
        if isinstance(found, dict) and name in found:
            found = found[name]
        elif isinstance(found, list) and _INDEX.fullmatch(name) and int(name) < len(found):
            found = found[int(name)]
        else:
            return None
    return found


def references_resolve(schema: JsonObject) -> bool:
    """Whether every reference at a place read as a schema resolves inside ``schema`` alone."""
    places = _Places(schema)
    return all(
        places.resolves(str(place[name]), base)
        for place, base in places.places
        for name in _REFERENCES
        if name in place
    )


_META_SCHEMA = Draft202012Validator(Draft202012Validator.META_SCHEMA)
"""The meta-schema of JSON Schema 2020-12, without a format checker."""


def schema_validity(metric_input: JsonValue) -> Fraction:
    """1 when the output is valid against the ``outputSchema`` the record's metadata gives."""
    _, metadata, observation = _parts(metric_input)
    schema = metadata.get("outputSchema")
    if not isinstance(schema, dict) or not _completed(observation):
        return ZERO
    # Against the meta-schema alone: no format is asserted, ``regex`` of a pattern included,
    # which is read as ECMA-262 when the schema is applied.
    # The stub types the instance as JSON with float numbers; the meta-schema reads a Decimal as
    # the number it is.
    if not _META_SCHEMA.is_valid(  # pyright: ignore[reportUnknownMemberType]
        schema  # pyright: ignore[reportArgumentType]
    ):
        return ZERO
    if not references_resolve(schema):
        return ZERO
    return ONE if admits(schema, observation["output"]) else ZERO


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


def within_limit(measured: int, limit: int) -> Fraction:
    """1 when ``measured`` is at most ``limit``, and ``limit`` over ``measured`` otherwise."""
    if measured <= limit:
        return ONE
    return Fraction(limit, measured)


def latency(metric_input: JsonValue) -> Fraction:
    """Return the score of the latency of the run against the ``latencyLimit``."""
    _, metadata, observation = _parts(metric_input)
    limit, measured = count(metadata.get("latencyLimit")), count(observation.get("latency"))
    if limit is None or measured is None:
        return ZERO
    return within_limit(measured, limit)


def tokens(metric_input: JsonValue) -> Fraction:
    """Return the score of the tokens of the run, input and output added, against ``tokenLimit``."""
    _, metadata, observation = _parts(metric_input)
    used = _object(observation.get("tokens"))
    limit = count(metadata.get("tokenLimit"))
    counted = [count(used.get("input")), count(used.get("output"))]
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
    amount, measured = count(limit["amount"]), count(spent.get("amount"))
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
