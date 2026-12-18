"""The types of the expression profile, their mapping from JSON Schema and back, and common types.

A type of the profile is one of the values below. ``Untyped`` stands for a schema that has no type
in the profile: it is not an error until an expression reads a value of it (``PGX217``).
``Error`` is the type of a subexpression that already has an error: no rule reports it again.
"""

from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.schema.composition import Composer, compose
from processgrid.core.schema.types import NoSchemaError, Type


@dataclass(frozen=True, slots=True)
class Scalar:
    """``bool``, ``int``, ``double``, ``string``, ``null_type``, ``timestamp`` or ``duration``."""

    name: str


BOOL = Scalar("bool")
INT = Scalar("int")
DOUBLE = Scalar("double")
STRING = Scalar("string")
NULL = Scalar("null")
TIMESTAMP = Scalar("timestamp")
DURATION = Scalar("duration")


@dataclass(frozen=True, slots=True)
class Enum:
    """A string enumeration: the strings of a fixed set, in the order the schema lists them."""

    values: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ListOf:
    """``list(T)``."""

    element: "PType"


@dataclass(frozen=True, slots=True)
class EmptyList:
    """The empty list only: the type of ``[]``, without an element type."""


@dataclass(frozen=True, slots=True)
class MapOf:
    """``map(string, T)``."""

    value: "PType"


@dataclass(frozen=True, slots=True)
class Field:
    """A field of an object: its type and whether it is required."""

    type: "PType"
    required: bool


@dataclass(frozen=True, slots=True)
class Object:
    """An object: named fields in order; an ``open`` object may have members it does not declare."""

    fields: tuple[tuple[str, Field], ...]
    open: bool = False

    def get(self, name: str) -> Field | None:
        """Return the field ``name``, or ``None``."""
        return dict(self.fields).get(name)

    def names(self) -> list[str]:
        """Return the names of the fields, sorted."""
        return sorted(name for name, _ in self.fields)


@dataclass(frozen=True, slots=True)
class Union:
    """Objects told apart by the string field ``tag``: the variants by their tag, in order.

    A union narrowed by a test of its tag keeps all its ``variants`` and names the ``possible``
    ones, so that a field of a variant that the test has ruled out is told from a field of none.
    """

    tag: str
    variants: tuple[tuple[str, Object], ...]
    possible: frozenset[str] | None = None

    def live(self) -> tuple[tuple[str, Object], ...]:
        """Return the variants that are possible."""
        return tuple(
            (tag, variant)
            for tag, variant in self.variants
            if self.possible is None or tag in self.possible
        )

    def tags(self) -> tuple[str, ...]:
        """Return the tags of the variants that are possible."""
        return tuple(tag for tag, _ in self.live())

    def narrowed(self, tags: frozenset[str]) -> "Union":
        """Return this union with only the variants of ``tags`` possible."""
        return Union(self.tag, self.variants, frozenset(self.tags()) & tags)


@dataclass(frozen=True, slots=True)
class Nullable:
    """``T?``: the values of ``inner`` and ``null``."""

    inner: "PType"


@dataclass(frozen=True, slots=True)
class Untyped:
    """A schema with no type in this profile, at its ``position``."""

    position: Type


@dataclass(frozen=True, slots=True)
class Error:
    """The type of a subexpression that already has an error."""


ERROR = Error()

type PType = (
    Scalar | Enum | ListOf | EmptyList | MapOf | Object | Union | Nullable | Untyped | Error
)
"""A type of the profile."""

_ANNOTATIONS = frozenset(
    {
        "title",
        "description",
        "examples",
        "default",
        "$comment",
        "deprecated",
        "readOnly",
        "writeOnly",
    }
)


def is_string(found: PType) -> bool:
    """Whether ``found`` is ``string`` or a string enumeration."""
    return found == STRING or isinstance(found, Enum)


def is_embeddable(found: PType) -> bool:
    """Whether a template can embed a value of ``found``."""
    return is_string(found) or found in {INT, DOUBLE, BOOL}


def is_list(found: PType) -> bool:
    """Whether ``found`` is a list type, the empty list included."""
    return isinstance(found, ListOf | EmptyList)


def nullable(found: PType) -> PType:
    """Return ``found?``; a type that already includes ``null`` is returned as it is."""
    return found if isinstance(found, Nullable) or found == NULL else Nullable(found)


def describe(found: PType) -> str:  # noqa: PLR0911 - one return for each case
    """Write ``found`` as the profile writes types in diagnostics."""
    match found:
        case Scalar(name=name):
            return name
        case Enum():
            return "string"
        case ListOf(element=element):
            return f"list({describe(element)})"
        case EmptyList():
            return "list()"
        case MapOf(value=value):
            return f"map(string, {describe(value)})"
        case Object():
            return "object"
        case Union(tag=tag):
            return f"union({tag})"
        case Nullable(inner=inner):
            return f"{describe(inner)}?"
        case Untyped():
            return "untyped"
        case Error():
            return "error"


# --- From JSON Schema to profile types -----------------------------------------------------------


def from_schema(position: Type) -> PType:
    """Return the profile type of the schema at ``position``: ``Untyped`` when it has none."""
    return _Mapper().map(position)


class _Mapper:
    """Maps schemas to types; a reference back to a schema being mapped has no type."""

    def __init__(self) -> None:
        self.open: set[str] = set()

    def map(self, position: Type) -> PType:
        try:
            target = position.follow()
        except NoSchemaError:
            return Untyped(position)
        if target.pointer in self.open:
            return Untyped(position)
        self.open.add(target.pointer)
        try:
            return self._schema(target)
        finally:
            self.open.discard(target.pointer)

    def _schema(self, position: Type) -> PType:
        schema = position.schema
        if not isinstance(schema, dict):
            return Untyped(position)
        if "anyOf" in schema and "oneOf" in schema:
            return Untyped(position)
        kind = schema.get("type")
        if isinstance(kind, list):
            return self._type_list(position, schema, kind)
        for keyword in ("anyOf", "oneOf"):
            branches = schema.get(keyword)
            if isinstance(branches, list):
                return self._alternatives(position, keyword, branches)
            if keyword in schema:
                return Untyped(position)
        return self._single(position, schema, kind, _listed(schema))

    def _type_list(self, position: Type, schema: JsonObject, kinds: list[JsonValue]) -> PType:
        others = [kind for kind in kinds if kind != "null"]
        if len(kinds) != 2 or len(others) != 1 or not isinstance(others[0], str):
            return Untyped(position)
        # A schema without a type has none with null beside it either: read, it is PGX217.
        listed = _listed(schema)
        if listed is None:
            single = self._single(position, schema, others[0], None)
            return single if isinstance(single, Untyped) else nullable(single)
        values: list[JsonValue] = [value for value in listed if value is not None]
        if not values:
            return NULL
        single = self._single(position, schema, others[0], values)
        if isinstance(single, Untyped) or len(values) == len(listed):
            return single
        return nullable(single)

    def _alternatives(self, position: Type, keyword: str, branches: list[JsonValue]) -> PType:
        nulls = [i for i, branch in enumerate(branches) if _is_null_branch(branch)]
        others = [position.child(keyword, i) for i in range(len(branches)) if i not in nulls]
        if len(nulls) > 1 or not others:
            return Untyped(position)
        if len(others) == 1 and nulls:
            inner = self.map(others[0])
            return Untyped(position) if isinstance(inner, Untyped) else nullable(inner)
        union = self._union(others)
        if union is None:
            return Untyped(position)
        return nullable(union) if nulls else union

    def _union(self, branches: list[Type]) -> Union | None:
        variants: list[Object] = []
        schemas: list[JsonObject] = []
        for branch in branches:
            try:
                target = branch.follow()
            except NoSchemaError:
                return None
            mapped = self.map(branch)
            if not isinstance(mapped, Object) or not isinstance(target.schema, dict):
                return None
            variants.append(mapped)
            schemas.append(target.schema)
        for tag, _ in variants[0].fields:
            tags = [_tag_value(schema, tag) for schema in schemas]
            strings = [value for value in tags if value is not None]
            if len(strings) == len(tags) and len(set(strings)) == len(strings):
                return Union(tag, tuple(map(_pair, strings, variants)))
        return None

    def _single(  # noqa: PLR0911 - one return for each case
        self,
        position: Type,
        schema: JsonObject,
        kind: JsonValue,
        values: list[JsonValue] | None,
    ) -> PType:
        """Map a schema of one ``kind``; ``values`` are those its ``enum`` or ``const`` allow."""
        match kind:
            case "string":
                if values is not None:
                    return Enum(tuple(value for value in values if isinstance(value, str)))
                return STRING
            case "integer":
                return INT
            case "number":
                return DOUBLE
            case "boolean":
                return BOOL
            case "null":
                return NULL
            case "array":
                return self._array(position, schema)
            case "object":
                return self._object(position, schema)
            case _:
                return Untyped(position)

    def _array(self, position: Type, schema: JsonObject) -> PType:
        # A tuple, with prefixItems, has no type: items says nothing of the positions before it.
        if "prefixItems" in schema:
            return Untyped(position)
        if "items" in schema:
            return ListOf(self.map(position.child("items")))
        if schema.get("maxItems") == 0:
            return EmptyList()
        return Untyped(position)

    def _object(self, position: Type, schema: JsonObject) -> PType:
        additional = schema.get("additionalProperties", True)
        properties = schema.get("properties")
        if isinstance(properties, dict):
            if not isinstance(additional, bool):
                return Untyped(position)
            required = schema.get("required")
            names = required if isinstance(required, list) else []
            required_names = {name for name in names if isinstance(name, str)}
            fields = tuple(
                (name, Field(self.map(position.child("properties", name)), name in required_names))
                for name in properties
            )
            return Object(fields, open=additional)
        if isinstance(additional, dict):
            return MapOf(self.map(position.child("additionalProperties")))
        return Untyped(position)


def _listed(schema: JsonObject) -> list[JsonValue] | None:
    """Return the values that ``enum`` or ``const`` allow, or ``None`` when neither is given."""
    enum = schema.get("enum")
    if isinstance(enum, list):
        return enum
    if "const" in schema:
        return [schema["const"]]
    return None


def _is_null_branch(branch: JsonValue) -> bool:
    return (
        isinstance(branch, dict)
        and branch.get("type") == "null"
        and all(key == "type" or key in _ANNOTATIONS for key in branch)
    )


def _tag_value(schema: JsonObject, tag: str) -> str | None:
    """Return the string to which the object schema ``schema`` fixes its required ``tag``."""
    required = schema.get("required")
    properties = schema.get("properties")
    if not (isinstance(required, list) and tag in required and isinstance(properties, dict)):
        return None
    member = properties.get(tag)
    if not isinstance(member, dict):
        return None
    enum = member.get("enum")
    if "const" in member:
        value = member["const"]
    elif isinstance(enum, list) and len(enum) == 1:
        value = enum[0]
    else:
        return None
    return value if isinstance(value, str) else None


# --- From profile types back to JSON Schema ------------------------------------------------------


def _followed(position: Type) -> Type:
    """Return the schema that the reference at ``position`` leads to, or itself without one."""
    try:
        return position.follow()
    except NoSchemaError:
        return position


def export(position: Type) -> JsonValue:
    """Return the schema at ``position`` as a document of its own.

    A top-level reference is resolved; when the schema refers to definitions of its document, the
    ``$defs`` of the document are carried with it, so that its references still resolve.
    """
    target = _followed(position)
    schema = target.schema
    root = target.document
    if isinstance(schema, dict) and isinstance(root, dict) and "$defs" in root and refers(schema):
        return {**schema, "$defs": root["$defs"]}
    return schema


def refers(value: JsonValue) -> bool:
    """Whether ``value`` holds a reference, ``$ref``, anywhere within it."""
    if isinstance(value, dict):
        return "$ref" in value or any(refers(member) for member in value.values())
    if isinstance(value, list):
        return any(refers(item) for item in value)
    return False


_SCALAR_SCHEMAS: dict[str, JsonObject] = {
    "bool": {"type": "boolean"},
    "int": {"type": "integer"},
    "double": {"type": "number"},
    "string": {"type": "string"},
    "null": {"type": "null"},
    "timestamp": {"type": "string", "format": "date-time"},
    "duration": {"type": "string"},
}


def to_schema(found: PType) -> JsonValue:
    """Return the JSON Schema of ``found``, without bounds, as the profile converts types.

    It is a document of its own: the definitions that an ``Untyped`` part refers to are its own,
    wherever the part lies.
    """
    if isinstance(found, Untyped):
        return export(found.position)
    return compose(lambda composer: _converted(found, composer)).document


def _converted(found: PType, composer: Composer) -> JsonValue:  # noqa: PLR0911 - one for each case
    """Return the schema of ``found`` as a part of the document that ``composer`` writes."""
    match found:
        case Scalar(name=name):
            return dict(_SCALAR_SCHEMAS[name])
        case Enum(values=values):
            return {"type": "string", "enum": list(values)}
        case ListOf(element=element):
            return {"type": "array", "items": _converted(element, composer)}
        case EmptyList():
            return {"type": "array", "maxItems": 0}
        case MapOf(value=value):
            return {"type": "object", "additionalProperties": _converted(value, composer)}
        case Object():
            return _object_schema(found, composer)
        case Union(tag=tag):
            schemas: list[JsonValue] = [
                _variant_schema(tag, value, variant, composer) for value, variant in found.live()
            ]
            return schemas[0] if len(schemas) == 1 else {"oneOf": schemas}
        case Nullable(inner=inner):
            return _nullable_schema(inner, composer)
        case Untyped(position=position):
            part = _followed(position)
            return composer.embed(part) if refers(part.schema) else part.schema
        case Error():
            return {}


def _object_schema(found: Object, composer: Composer) -> JsonObject:
    properties: JsonObject = {
        name: _converted(field.type, composer) for name, field in found.fields
    }
    schema: JsonObject = {"type": "object", "properties": properties}
    required: list[JsonValue] = [name for name, field in found.fields if field.required]
    if required:
        schema["required"] = required
    schema["additionalProperties"] = found.open
    return schema


def _variant_schema(tag: str, value: str, variant: Object, composer: Composer) -> JsonObject:
    schema = _object_schema(variant, composer)
    properties = schema["properties"]
    assert isinstance(properties, dict)  # noqa: S101 - written just above
    properties[tag] = {"type": "string", "const": value}
    return schema


def _nullable_schema(inner: PType, composer: Composer) -> JsonValue:
    if isinstance(inner, Enum):
        return {"type": ["string", "null"], "enum": [*inner.values, None]}
    schema = _converted(inner, composer)
    assert isinstance(schema, dict)  # noqa: S101 - every type but a nullable one has an object schema
    if isinstance(inner, Union) and len(inner.live()) > 1:
        branches = schema["oneOf"]
        assert isinstance(branches, list)  # noqa: S101 - written by _converted
        return {"oneOf": [*branches, {"type": "null"}]}
    kind = schema.get("type")
    return {**schema, "type": [kind, "null"]}


# --- Common types -------------------------------------------------------------------------------


def same(first: PType, second: PType) -> bool:  # noqa: PLR0911 - one return for each case
    """Whether two types are equal, whatever the order their schemas list them in.

    An object is its fields by name, an enumeration the set of its strings, and a union the
    mapping of its tags to its variants.
    """
    if isinstance(first, Enum) and isinstance(second, Enum):
        return set(first.values) == set(second.values)
    if isinstance(first, Object) and isinstance(second, Object):
        mine, theirs = dict(first.fields), dict(second.fields)
        return (
            first.open == second.open
            and mine.keys() == theirs.keys()
            and all(
                mine[name].required == theirs[name].required
                and same(mine[name].type, theirs[name].type)
                for name in mine
            )
        )
    if isinstance(first, Union) and isinstance(second, Union):
        variants, others = dict(first.live()), dict(second.live())
        return (
            first.tag == second.tag
            and variants.keys() == others.keys()
            and all(same(variants[tag], others[tag]) for tag in variants)
        )
    if isinstance(first, ListOf) and isinstance(second, ListOf):
        return same(first.element, second.element)
    if isinstance(first, MapOf) and isinstance(second, MapOf):
        return same(first.value, second.value)
    if isinstance(first, Nullable) and isinstance(second, Nullable):
        return same(first.inner, second.inner)
    return first == second


def common(first: PType, second: PType) -> PType | None:  # noqa: PLR0911 - one return for each case
    """Return the common type of two types, as the profile's Operators and calls define it."""
    if same(first, second):
        return first
    if isinstance(first, Error) or isinstance(second, Error):
        return ERROR
    if first == NULL:
        return nullable(second)
    if second == NULL:
        return nullable(first)
    if isinstance(first, Nullable) or isinstance(second, Nullable):
        inner = common(_strip(first), _strip(second))
        return None if inner is None else nullable(inner)
    if isinstance(first, Union) and isinstance(second, Union):
        return _joined(first, second)
    if isinstance(first, Enum) and isinstance(second, Enum):
        return Enum(first.values + tuple(v for v in second.values if v not in first.values))
    if is_string(first) and is_string(second):
        return STRING
    if isinstance(first, EmptyList) and isinstance(second, ListOf):
        return second
    if isinstance(second, EmptyList) and isinstance(first, ListOf):
        return first
    if isinstance(first, ListOf) and isinstance(second, ListOf):
        element = common(first.element, second.element)
        return None if element is None else ListOf(element)
    return None


def _joined(first: Union, second: Union) -> Union | None:
    """Return the common type of two readings of one union, narrowed to different variants."""
    if not same(Union(first.tag, first.variants), Union(second.tag, second.variants)):
        return None
    if first.possible is None or second.possible is None:
        return Union(first.tag, first.variants)
    return Union(first.tag, first.variants, first.possible | second.possible)


def _pair(tag: str, variant: Object) -> tuple[str, Object]:
    return tag, variant


def _strip(found: PType) -> PType:
    return found.inner if isinstance(found, Nullable) else found
