"""Derived schemas become those that the specification's test pairs give."""

from datetime import datetime
from enum import Enum
from typing import Annotated, Literal, cast

import pytest
from pydantic import BaseModel, Field, StringConstraints, TypeAdapter
from tests.unit.release import unpack

from processgrid.authoring import SkillError
from processgrid.authoring.normalisation import normalise, profile_type
from processgrid.authoring.types import NativeType
from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.documents import Parsed, read_yaml
from processgrid.runtime.jsondata import json_data


@pytest.fixture(scope="module")
def pairs(tmp_path_factory: pytest.TempPathFactory) -> dict[str, JsonObject]:
    """Return the pairs of ``profiles/normalisation-pairs.yaml`` by their identifiers."""
    directory = unpack("profiles", tmp_path_factory.mktemp("profiles"))
    reading = read_yaml((directory / "normalisation-pairs.yaml").read_bytes())
    assert isinstance(reading, Parsed)
    assert isinstance(reading.value, dict)
    listed = reading.value["pairs"]
    assert isinstance(listed, list)
    return {str(pair["id"]): pair for pair in listed if isinstance(pair, dict)}


def _object(value: JsonValue) -> JsonObject:
    assert isinstance(value, dict)
    return value


def test_every_pair_is_reproduced(pairs: dict[str, JsonObject]) -> None:
    """Both sides of every pair: the schema that comes out, or the code of the rejection."""
    assert len(pairs) == 62
    wrong: list[str] = []
    for name, pair in pairs.items():
        found, problems = profile_type(_object(pair["emitted"]))
        if "normalised" in pair:
            right = not problems and json_equal(found, pair["normalised"])
        else:
            right = {problem.code for problem in problems} == {str(pair["code"])}
        if not right:
            wrong.append(f"{name}: {found} {[(p.code, p.pointer) for p in problems]}")
    assert wrong == []


# --- What Pydantic emits -------------------------------------------------------------------------


class Person(BaseModel):
    name: str
    age: int


class TreeNode(BaseModel):
    value: int
    children: list["TreeNode"]


class Money(BaseModel):
    amount: float | str
    currency: Annotated[str, StringConstraints(pattern=r"^[A-Z]{3}$")]


class Steps(BaseModel):
    step: Annotated[int, Field(multiple_of=5)]
    price: Annotated[float, Field(multiple_of=0.01)]


class NullableField(BaseModel):
    name: str
    middleName: str | None  # noqa: N815 - the name in the corpus


class Item(BaseModel):
    sku: str
    quantity: int


class Page[T](BaseModel):
    items: list[T]
    total: int
    nextCursor: str | None  # noqa: N815 - the name in the corpus


class WithDeprecated(BaseModel):
    name: str
    legacyCode: Annotated[str | None, Field(deprecated=True)] = None  # noqa: N815 - as above


class Cat(BaseModel):
    kind: Literal["cat"]
    lives: int


class Dog(BaseModel):
    kind: Literal["dog"]
    good: bool


class Created(BaseModel):
    type: Literal["created"]
    id: str


class Deleted(BaseModel):
    type: Literal["deleted"]
    id: str
    reason: str


class EventRecord(BaseModel):
    at: datetime
    event: Annotated[Created | Deleted, Field(discriminator="type")]


class ByEmail(BaseModel):
    email: str


class ByPhone(BaseModel):
    phone: str


class Only(Enum):
    ONLY = "only"


NATIVE: dict[str, object] = {
    "pydantic-string": str,
    "pydantic-object-required-fields": Person,
    "pydantic-recursive-tree": TreeNode,
    "pydantic-money": Money,
    "pydantic-multiple-of": Steps,
    "pydantic-nullable-field": NullableField,
    "pydantic-generic-page": Page[Item],
    "pydantic-deprecated-field": WithDeprecated,
    "pydantic-discriminated-union": Annotated[Cat | Dog, Field(discriminator="kind")],
    "pydantic-discriminated-union-field": EventRecord,
    "pydantic-bytes": bytes,
    "constructed-match-all-pattern-properties": dict[
        Annotated[str, StringConstraints(pattern=".*")], int
    ],
    "constructed-single-enum-to-const": Only,
    "pydantic-map-key-pattern": dict[Annotated[str, StringConstraints(pattern="^[a-z]+$")], int],
    "pydantic-untagged-object-union": ByEmail | ByPhone,
    "pydantic-string-pattern-unicode": Annotated[str, StringConstraints(pattern=r"^\p{L}+$")],
    "constructed-min-properties": Annotated[dict[str, str], Field(min_length=1)],
    "constructed-empty-bounds": Annotated[str, StringConstraints(min_length=5, max_length=3)],
}
"""The Python type of every pair whose schema Pydantic emits."""


def test_a_python_type_gives_both_sides_of_its_pair(pairs: dict[str, JsonObject]) -> None:
    """Pydantic emits what the pair says, and the type of the skill is what the pair makes of it."""
    for name, native in NATIVE.items():
        pair = pairs[name]
        emitted = json_data(TypeAdapter(cast("type[object]", native)).json_schema())
        assert json_equal(emitted, pair["emitted"]), name
        if "normalised" in pair:
            assert json_equal(NativeType(native, "validation").schema, pair["normalised"]), name
        else:
            with pytest.raises(SkillError) as refused:
                NativeType(native, "validation")
            assert {found.code for found in refused.value.diagnostics} == {str(pair["code"])}, name
            assert str(pair["code"]) in str(refused.value)


def test_every_pair_of_pydantic_is_one_of_a_python_type_or_is_named_here(
    pairs: dict[str, JsonObject],
) -> None:
    """Pydantic 2.14 writes its own names of definitions, and a reference without ``allOf``."""
    emitted = {name for name, pair in pairs.items() if pair["library"] == "pydantic"}
    assert emitted - NATIVE.keys() == {"constructed-definition-name", "constructed-allof-single"}


# --- The places of the diagnostics ---------------------------------------------------------------

BAD: JsonObject = {"type": "string", "pattern": r"^\p{L}+$"}


@pytest.mark.parametrize(
    ("emitted", "pointer"),
    [
        (BAD, "/pattern"),
        ({"type": "object", "properties": {"a": {"allOf": [BAD]}}}, "/properties/a/allOf/0"),
        ({"anyOf": [{"type": "null"}, {"type": "array", "items": BAD}]}, "/anyOf/1/items/pattern"),
        ({"type": "array", "items": [{"type": "string"}, BAD]}, "/items/1/pattern"),
        ({"anyOf": [{"anyOf": [{"type": "null"}, BAD]}, {"type": "integer"}]}, "/anyOf/0/anyOf/1"),
        ({"$defs": {"a b": BAD}, "$ref": "#/$defs/a b"}, "/$defs/a b/pattern"),
        (
            {"type": "object", "properties": {"self": {"$ref": "#"}, "a": BAD}},
            "/properties/a/pattern",
        ),
    ],
)
def test_a_diagnostic_is_at_a_place_of_the_emitted_schema(
    emitted: JsonObject, pointer: str
) -> None:
    """P-NORM-PROC-4: not at the place to which a rule moved what is wrong."""
    _, problems = profile_type(emitted)
    assert problems
    assert all(found.pointer.startswith(pointer.removesuffix("/pattern")) for found in problems), [
        found.pointer for found in problems
    ]


@pytest.mark.parametrize(
    ("emitted", "expected"),
    [
        # A literal beside its enumeration, null in an enumeration already, and a literal.
        (
            {"anyOf": [{"type": "string", "enum": ["a", None]}, {"type": "null"}]},
            {"type": ["string", "null"], "enum": ["a", None]},
        ),
        (
            {"anyOf": [{"type": "string", "pattern": "a", "const": "a"}, {"type": "null"}]},
            {"type": ["string", "null"], "pattern": "a", "enum": ["a", None]},
        ),
        # oneOf keeps what exactly one branch admits; types that differ are left out.
        ({"oneOf": [{"enum": ["a", "b"]}, {"const": "b"}]}, {"const": "a"}),
        (
            {"anyOf": [{"type": "integer", "enum": [1, "x"]}, {"type": "boolean", "const": True}]},
            {"enum": [1, True]},
        ),
        ({"oneOf": [{"const": 1}, {"const": 1}]}, {"oneOf": [{"const": 1}, {"const": 1}]}),
        # A name that is taken gets a number.
        (
            {"$defs": {"a_b": {"const": 1}, "a b": {"const": 2}}, "$ref": "#/$defs/a%20b"},
            {"$defs": {"a_b": {"const": 1}, "a_b_2": {"const": 2}}, "$ref": "#/$defs/a_b_2"},
        ),
        # Members of an intersection that declare a property alike, by reference.
        (
            {
                "$defs": {"A": {"type": "object", "properties": {"a": {"type": "string"}}}},
                "allOf": [
                    {"$ref": "#/$defs/A"},
                    {"type": "object", "properties": {"a": {"type": "string"}}, "required": ["a"]},
                ],
            },
            {
                "$defs": {
                    "A": {
                        "type": "object",
                        "properties": {"a": {"type": "string"}},
                        "additionalProperties": True,
                    }
                },
                "type": "object",
                "properties": {"a": {"type": "string"}},
                "required": ["a"],
                "additionalProperties": True,
            },
        ),
    ],
)
def test_the_edges_of_the_rules(emitted: JsonObject, expected: JsonObject) -> None:
    assert json_equal(normalise(emitted), expected), normalise(emitted)
