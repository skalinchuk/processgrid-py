"""Benchmarks of the core, gated by ``scripts/verify.sh benchmark``.

Every benchmark is compared with ``calibration``, a fixed pure-Python loop of similar shape
that uses no project code: the gate compares the ratio of the two, not absolute times, so the
baseline carries over between machines of different speed.

The benchmarks are the work the engine does most: evaluating a checked expression, deciding
whether one type is assignable to another, and writing a document as canonical JSON.
"""

from collections.abc import Callable
from decimal import Decimal
from typing import Protocol

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.canonical import Canonical, canonical
from processgrid.core.cel import Checked, check, evaluate
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.types import Type
from processgrid.core.schema.verdict import Assignable

ROUNDS = 300
WARMUP_ROUNDS = 10
PAYLOAD = bytes((index * 7919) % 251 for index in range(16 * 1024))


class Benchmark(Protocol):
    """The part of pytest-benchmark's fixture used here, typed (the fixture itself is not)."""

    def pedantic[T](
        self,
        target: Callable[[], T],
        *,
        rounds: int,
        warmup_rounds: int,
    ) -> T:
        """Run ``target()`` for ``rounds`` measured rounds and return its result."""
        ...


def _calibration() -> int:
    total = 0
    for byte in PAYLOAD:
        total = (total + byte) % 65521
    return total


def test_calibration(benchmark: Benchmark) -> None:
    result = benchmark.pedantic(_calibration, rounds=ROUNDS, warmup_rounds=WARMUP_ROUNDS)
    assert result == sum(PAYLOAD) % 65521


# --- evaluating an expression --------------------------------------------------------------------

ORDER: JsonObject = {
    "type": "object",
    "properties": {
        "lines": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "sku": {"type": "string", "maxLength": 20},
                    "quantity": {"type": "integer", "minimum": 0},
                    "price": {"type": "number"},
                    "tags": {"type": "array", "items": {"type": "string"}},
                },
                "required": ["sku", "quantity", "price", "tags"],
                "additionalProperties": False,
            },
        },
        "customer": {"type": "string"},
    },
    "required": ["lines", "customer"],
    "additionalProperties": False,
}
LINES: list[JsonValue] = [
    {
        "sku": f"SKU-{index:04d}",
        "quantity": index % 7,
        "price": Decimal(index % 50) + Decimal("0.25"),
        "tags": ["urgent"] if index % 5 == 0 else ["standard", "boxed"],
    }
    for index in range(200)
]
EXPRESSION = (
    "input.lines.filter(l, l.quantity > 2 && !('urgent' in l.tags))"
    ".map(l, l.sku.lowerAscii() + ':' + string(l.quantity)).size() > 10"
    " && input.lines.exists(l, l.price > 40.0) && input.customer.startsWith('C-')"
)


def test_cel_evaluation(benchmark: Benchmark) -> None:
    checked = check(EXPRESSION, {"input": Type(ORDER)}, form="expression")
    assert isinstance(checked, Checked)
    values: dict[str, JsonValue] = {"input": {"lines": LINES, "customer": "C-0001"}}
    result = benchmark.pedantic(
        lambda: evaluate(checked, values), rounds=ROUNDS, warmup_rounds=WARMUP_ROUNDS
    )
    assert result is True


# --- assignability -------------------------------------------------------------------------------


def _record(sku: JsonObject, quantity: JsonObject, extra: JsonObject) -> JsonObject:
    item: JsonObject = {
        "type": "object",
        "properties": {"sku": sku, "quantity": quantity, **extra},
        "required": ["sku", "quantity"],
        "additionalProperties": False,
    }
    return {
        "type": "object",
        "properties": {
            "kind": {"type": "string", "const": "order"},
            "items": {"type": "array", "items": {"$ref": "#/$defs/item"}, "maxItems": 50},
            "note": {"type": ["string", "null"], "maxLength": 200},
            "status": {"type": "string", "enum": ["open", "held"]},
        },
        "required": ["kind", "items", "status"],
        "additionalProperties": False,
        "$defs": {"item": item},
    }


SOURCE = _record(
    {"type": "string", "pattern": "^SKU-[0-9]{4}$"},
    {"type": "integer", "minimum": 1, "maximum": 99, "multipleOf": 3},
    {},
)
TARGET = _record(
    {"type": "string", "pattern": "^[A-Z]+-[0-9]+$", "maxLength": 20},
    {"type": "number", "minimum": 0, "multipleOf": Decimal("0.5")},
    {"price": {"type": "number"}},
)


def test_assignability(benchmark: Benchmark) -> None:
    result = benchmark.pedantic(
        lambda: assignable(Type(SOURCE), Type(TARGET)), rounds=ROUNDS, warmup_rounds=WARMUP_ROUNDS
    )
    assert result == Assignable()


# --- canonical JSON ------------------------------------------------------------------------------

DOCUMENT: JsonValue = {
    "lines": LINES,
    "customer": "C-0001",
    "names": {f"key-{index:03d}-é": [index, Decimal("1.5") * index, None] for index in range(200)},
}


def test_canonical_json(benchmark: Benchmark) -> None:
    result = benchmark.pedantic(
        lambda: canonical(DOCUMENT), rounds=ROUNDS, warmup_rounds=WARMUP_ROUNDS
    )
    assert isinstance(result, Canonical)
    assert result.data.startswith(b'{"customer":"C-0001","lines":[')
