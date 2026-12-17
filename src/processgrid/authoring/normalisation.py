"""Turning the JSON Schema of a native type into a profile schema.

Pydantic emits JSON Schema that is not always of the type profile. The specification's
``profiles/normalisation.md`` lists the rewrites an engine may apply, ``P-NORM-2`` to
``P-NORM-18``, and these are all that ``normalise`` applies: first the rules of the whole document,
then the others to each subschema, the innermost first and in the order of the list, until nothing
changes. A schema that is not of the profile after that has no exact form in it, and
``profile_type`` refuses it with the diagnostics of the profile check, each at its place in the
schema that was emitted (``P-NORM-PROC-4``).
"""

import re
from collections.abc import Callable, Iterator
from dataclasses import replace
from urllib.parse import unquote

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.diagnostics import Diagnostic, child, split
from processgrid.core.schema.assignability.formats import FORMATS
from processgrid.core.schema.profile import check_profile, union_problem
from processgrid.core.schema.types import NoSchemaError, Type

_PROFILE = "profiles/json-schema-profile.schema.json"
_ANNOTATIONS = frozenset(
    {
        "title",
        "description",
        "default",
        "examples",
        "deprecated",
        "readOnly",
        "writeOnly",
        "$comment",
    }
)
_AROUND = frozenset({"$schema", "$id", "$defs"})
"""What may stand at the root of any schema, and says nothing of the instances by itself."""

_MAPS = ("properties", "patternProperties", "$defs", "dependentSchemas")
_LISTS = ("allOf", "anyOf", "oneOf", "prefixItems")
_SINGLE = (
    "items",
    "additionalItems",
    "additionalProperties",
    "propertyNames",
    "contains",
    "not",
    "if",
    "then",
    "else",
    "unevaluatedItems",
    "unevaluatedProperties",
)
"""The keywords that hold schemas: by name, in a list, and alone."""

_HERE = " here"
"""A name that no emitted document has, under which a schema is looked at inside its document."""

_DEFINITION = "#/$defs/"
_NAME = re.compile(r"[A-Za-z][A-Za-z0-9_.-]*")
_EVERY_KEY = frozenset({"", ".*", "^", "^.*", "(.*)", "^(.*)"})
"""The patterns that match every key (``P-NORM-8``)."""


class _Schema(dict[str, JsonValue]):
    """A schema that knows where it stood in the schema that was emitted."""

    def __init__(self, members: JsonObject, at: str) -> None:
        super().__init__(members)
        self.at = at


type _Rule = Callable[[JsonObject, JsonObject], JsonObject]
"""Returns the schema that takes the place of the first argument, in the document of the second;
the first argument itself where the rule does not apply."""


def _rewritten(schema: JsonValue, change: Callable[[JsonObject], JsonObject], at: str) -> JsonValue:
    """Return a copy of ``schema`` with ``change`` applied to every subschema, innermost first."""
    if not isinstance(schema, dict):
        return schema
    here = schema.at if isinstance(schema, _Schema) else at
    found: JsonObject = {}
    for keyword, value in schema.items():
        place = child(here, keyword)
        if keyword in _MAPS and isinstance(value, dict):
            found[keyword] = {
                name: _rewritten(item, change, child(place, name)) for name, item in value.items()
            }
        elif (keyword in _LISTS or keyword == "items") and isinstance(value, list):
            found[keyword] = [
                _rewritten(item, change, child(place, index)) for index, item in enumerate(value)
            ]
        elif keyword in _SINGLE:
            found[keyword] = _rewritten(value, change, place)
        else:
            found[keyword] = value
    changed = change(found)
    # A rule that puts a schema in the place of the one around it says where that schema stood.
    return changed if isinstance(changed, _Schema) else _Schema(changed, here)


def _renamed(schema: JsonValue, rename: Callable[[str], str]) -> JsonValue:
    """Return a copy of ``schema`` with every reference replaced by ``rename`` of it."""

    def change(each: JsonObject) -> JsonObject:
        reference = each.get("$ref")
        return {**each, "$ref": rename(reference)} if isinstance(reference, str) else each

    return _rewritten(schema, change, "")


def _references(schema: JsonValue) -> list[str]:
    found: list[str] = []

    def keep(reference: str) -> str:
        found.append(reference)
        return reference

    _renamed(schema, keep)
    return found


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _unique(name: str, taken: JsonObject) -> str:
    found, count = name, 1
    while found in taken:
        count += 1
        found = f"{name}_{count}"
    return found


def _annotations(schema: JsonObject) -> JsonObject:
    return {name: value for name, value in schema.items() if name in _ANNOTATIONS | _AROUND}


def _only(schema: JsonObject, *keywords: str) -> bool:
    """Whether ``schema`` has all ``keywords``, and nothing else but annotations."""
    return all(keyword in schema for keyword in keywords) and all(
        keyword in _ANNOTATIONS | _AROUND or keyword in keywords for keyword in schema
    )


def _one_type(schema: JsonObject) -> str | None:
    """Return the one type of ``schema``, written as a string or as a list of one."""
    match schema.get("type"):
        case str() as name:
            return name
        case [str() as name]:
            return name
        case _:
            return None


def _is_object(schema: JsonObject) -> bool:
    declared = schema.get("type")
    return declared == "object" or (isinstance(declared, list) and "object" in declared)


# --- The whole document --------------------------------------------------------------------------


def _root_reference(document: JsonObject) -> JsonObject:
    """Apply ``P-NORM-2``: the root that refers to itself becomes a definition."""
    if "#" not in _references(document):
        return document
    definitions = _object(document.get("$defs"))
    title = document.get("title")
    name = _unique(title if isinstance(title, str) and title else "Root", definitions)
    root: JsonObject = {key: value for key, value in document.items() if key not in _AROUND}
    kept: JsonObject = {key: document[key] for key in ("$schema", "$id") if key in document}
    reference = _DEFINITION + child("", name).removeprefix("/")
    found: JsonObject = {
        **kept,
        "$ref": reference,
        "$defs": {**definitions, name: _Schema(root, _place(document))},
    }
    return _object(_renamed(found, lambda each: reference if each == "#" else each))


def _identified(document: JsonObject) -> JsonObject:
    """Apply ``P-NORM-3``: a definition that is named by its ``$id``."""
    definitions = _object(document.get("$defs"))
    used = set(_references(document))
    names = {
        str(definition["$id"]): name
        for name, definition in definitions.items()
        if isinstance(definition, dict) and definition.get("$id") in used
    }
    if not names:
        return document
    without: JsonObject = {
        name: _Schema({key: each[key] for key in each if key != "$id"}, _place(each))
        if isinstance(each, dict) and name in names.values()
        else each
        for name, each in definitions.items()
    }

    def rename(reference: str) -> str:
        name = names.get(reference)
        return reference if name is None else _DEFINITION + child("", name).removeprefix("/")

    return _object(_renamed({**document, "$defs": without}, rename))


def _named(document: JsonObject) -> JsonObject:
    """Apply ``P-NORM-4``: names of definitions that the profile admits."""
    definitions = _object(document.get("$defs"))
    if all(_NAME.fullmatch(name) for name in definitions):
        return document
    names: dict[str, str] = {}
    taken: JsonObject = {name: None for name in definitions if _NAME.fullmatch(name)}
    for name in definitions:
        new = name
        if not _NAME.fullmatch(name):
            new = re.sub(r"[^A-Za-z0-9_.-]", "_", name)
            new = _unique(new if re.match(r"[A-Za-z]", new) else f"D{new}", taken)
            taken[new] = None
        names[name] = new

    def rename(reference: str) -> str:
        if not reference.startswith(_DEFINITION):
            return reference
        token, slash, rest = reference.removeprefix(_DEFINITION).partition("/")
        name = split(f"/{unquote(token)}")[0]
        return f"{_DEFINITION}{names.get(name, token)}{slash}{rest}"

    renamed: JsonObject = {names[name]: each for name, each in definitions.items()}
    return _object(_renamed({**document, "$defs": renamed}, rename))


def _place(schema: JsonValue) -> str:
    return schema.at if isinstance(schema, _Schema) else ""


# --- Each subschema ------------------------------------------------------------------------------


def _discriminator(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-5``."""
    return {name: value for name, value in schema.items() if name != "discriminator"}


def _format(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-6``."""
    if "format" not in schema or schema["format"] in FORMATS:
        return schema
    return {name: value for name, value in schema.items() if name != "format"}


def _tuple(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-7``."""
    if not isinstance(schema.get("items"), list):
        return schema
    found: JsonObject = {}
    for name, value in schema.items():
        found[{"items": "prefixItems", "additionalItems": "items"}.get(name, name)] = value
    return found


def _every_key(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-8``."""
    patterns = _object(schema.get("patternProperties"))
    others = {"properties", "additionalProperties", "propertyNames", "required"}
    if not _is_object(schema) or len(patterns) != 1 or others & schema.keys():
        return schema
    ((pattern, value),) = patterns.items()
    if pattern not in _EVERY_KEY:
        return schema
    found = {name: each for name, each in schema.items() if name != "patternProperties"}
    return {**found, "additionalProperties": value}


def _further_members(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-9``."""
    further = schema.get("additionalProperties")
    applies = (
        _is_object(schema)
        and ("properties" in schema or "required" in schema)
        and isinstance(further, dict)
        and all(name in _ANNOTATIONS for name in further)
    )
    return {**schema, "additionalProperties": True} if applies else schema


def _open(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-10``."""
    says = "additionalProperties" in schema or "patternProperties" in schema
    return schema if says or not _is_object(schema) else {**schema, "additionalProperties": True}


def _intersection_of_one(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-11``."""
    members = schema.get("allOf")
    if not _only(schema, "allOf") or not isinstance(members, list) or len(members) != 1:
        return schema
    member = members[0]
    if not isinstance(member, dict):
        return schema
    return _Schema({**member, **_annotations(schema)}, _place(member))


def _followed(schema: JsonValue, document: JsonObject) -> JsonValue:
    """Return the schema that ``schema`` refers to, itself when it refers to none."""
    if not isinstance(schema, dict) or not _only(schema, "$ref"):
        return schema
    try:
        return Type({**document, _HERE: schema}, f"/{_HERE}").follow().schema
    except NoSchemaError:
        return schema


def _intersection(schema: JsonObject, document: JsonObject) -> JsonObject:
    """Apply ``P-NORM-12``."""
    members = schema.get("allOf")
    if not _only(schema, "allOf") or not isinstance(members, list) or not members:
        return schema
    properties: JsonObject = {}
    required: list[JsonValue] = []
    admitted = {"type", "properties", "required", "additionalProperties"}
    for member in (_object(_followed(each, document)) for each in members):
        if (
            _one_type(member) != "object"
            or member.get("additionalProperties", True) is not True
            or any(name not in admitted | _ANNOTATIONS for name in member)
        ):
            return schema
        for name, declared in _object(member.get("properties")).items():
            if name in properties and not json_equal(properties[name], declared):
                return schema
            properties[name] = declared
        wanted = member.get("required")
        if isinstance(wanted, list):
            required += [each for each in wanted if each not in required]
    merged: JsonObject = {"type": "object"}
    if properties:
        merged["properties"] = properties
    if required:
        merged["required"] = required
    return {**_annotations(schema), **merged, "additionalProperties": True}


def _nested_union(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-13``."""
    branches = schema.get("anyOf")
    if not isinstance(branches, list):
        return schema
    found: list[JsonValue] = []
    for branch in branches:
        inner = branch.get("anyOf") if isinstance(branch, dict) and len(branch) == 1 else None
        found += inner if isinstance(inner, list) else [branch]
    return {**schema, "anyOf": found}


def _has_type(value: JsonValue, declared: JsonValue) -> bool:
    """Whether ``value`` is of the ``type`` of a schema."""
    types = declared if isinstance(declared, list) else [declared]
    match value:
        case None:
            return "null" in types
        case bool():
            return "boolean" in types
        case str():
            return "string" in types
        case list():
            return "array" in types
        case dict():
            return "object" in types
        case _:
            return "number" in types or ("integer" in types and value == int(value))


def _admitted(branch: JsonValue) -> list[JsonValue] | None:
    """Return the values of a branch of literals alone, ``None`` for any other branch."""
    if not isinstance(branch, dict) or not {"const", "enum"} & branch.keys():
        return None
    if any(name not in {"const", "enum", "type"} | _ANNOTATIONS for name in branch):
        return None
    listed = branch.get("enum", [branch.get("const")])
    values = listed if isinstance(listed, list) else []
    if "const" in branch:
        values = [value for value in values if json_equal(value, branch["const"])][:1]
    return [value for value in values if "type" not in branch or _has_type(value, branch["type"])]


def _holds(values: list[JsonValue], value: JsonValue) -> bool:
    return any(json_equal(each, value) for each in values)


def _literals(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-14``."""
    keyword = "anyOf" if "anyOf" in schema else "oneOf"
    branches = schema.get(keyword)
    if not _only(schema, keyword) or not isinstance(branches, list) or not branches:
        return schema
    admitted = [_admitted(branch) for branch in branches]
    known = [values for values in admitted if values is not None]
    if len(known) != len(admitted):
        return schema
    found: list[JsonValue] = []
    for value in (each for values in known for each in values):
        times = sum(_holds(values, value) for values in known)
        if not _holds(found, value) and (keyword == "anyOf" or times == 1):
            found.append(value)
    if not found:
        return schema
    types = {_one_type(_object(branch)) for branch in branches}
    one = next(iter(types)) if len(types) == 1 else None
    declared: JsonObject = {} if one is None else {"type": one}
    return {**_annotations(schema), **declared, "enum": found}


def _nullable(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-15``."""
    branches = schema.get("anyOf")
    if not _only(schema, "anyOf") or not isinstance(branches, list) or len(branches) != 2:
        return schema
    null: JsonObject = {"type": "null"}
    others = [branch for branch in branches if branch != null]
    other = _object(others[0]) if len(others) == 1 else {}
    name = _one_type(other)
    if name in (None, "null"):
        return schema
    found: JsonObject = {**other, **_annotations(schema), "type": [name, "null"]}
    listed = found.get("enum")
    if isinstance(listed, list):
        found["enum"] = listed if _holds(listed, None) else [*listed, None]
    if "const" in found:
        value = found.pop("const")
        # Beside an enumeration, the literal is what both admit.
        found["enum"] = [value, None]
    return _Schema(found, _place(other))


def _disjoint(schema: JsonObject, document: JsonObject) -> JsonObject:
    """Apply ``P-NORM-16``."""
    branches = schema.get("oneOf")
    if "anyOf" in schema or not isinstance(branches, list) or len(branches) < 2:
        return schema
    if union_problem(Type({**document, _HERE: branches}, f"/{_HERE}")) is not None:
        return schema
    return {("anyOf" if name == "oneOf" else name): value for name, value in schema.items()}


def _literal_in_enumeration(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-17``."""
    listed = schema.get("enum")
    if "const" not in schema or not isinstance(listed, list):
        return schema
    if not _holds(listed, schema["const"]):
        return schema
    return {name: value for name, value in schema.items() if name != "enum"}


def _enumeration_of_one(schema: JsonObject, _: JsonObject) -> JsonObject:
    """Apply ``P-NORM-18``."""
    listed = schema.get("enum")
    if "const" in schema or not isinstance(listed, list) or len(listed) != 1:
        return schema
    return {
        ("const" if k == "enum" else k): listed[0] if k == "enum" else v for k, v in schema.items()
    }


_RULES: tuple[_Rule, ...] = (
    _discriminator,
    _format,
    _tuple,
    _every_key,
    _further_members,
    _open,
    _intersection_of_one,
    _intersection,
    _nested_union,
    _literals,
    _nullable,
    _disjoint,
    _literal_in_enumeration,
    _enumeration_of_one,
)
"""``P-NORM-5`` to ``P-NORM-18``, in their order."""


def _once(document: JsonObject) -> JsonObject:
    for rule in (_root_reference, _identified, _named):
        document = rule(document)

    def change(schema: JsonObject) -> JsonObject:
        for rule in _RULES:
            schema = rule(schema, document)
        return schema

    return _object(_rewritten(document, change, ""))


def _normalised(emitted: JsonObject) -> JsonObject:
    before = _object(_rewritten(emitted, lambda schema: schema, ""))
    found = _once(before)
    while not json_equal(found, before):
        found, before = _once(found), found
    return found


def normalise(emitted: JsonObject) -> JsonObject:
    """Return ``emitted`` after every rewrite that applies; it may still not be of the profile."""
    found = _plain(_normalised(emitted))
    # What is made of an object is an object.
    assert isinstance(found, dict)  # noqa: S101 - see above
    return found


def _plain(value: JsonValue) -> JsonValue:
    if isinstance(value, dict):
        return {name: _plain(item) for name, item in value.items()}
    return [_plain(item) for item in value] if isinstance(value, list) else value


def _walk(schema: JsonValue, tokens: tuple[str, ...]) -> Iterator[tuple[JsonValue, int]]:
    """Yield each value on the way along ``tokens``, and how many of them led to it."""
    value = schema
    yield value, 0
    for count, token in enumerate(tokens, start=1):
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif isinstance(value, list) and token.isdigit() and int(token) < len(value):
            value = value[int(token)]
        else:
            return
        yield value, count


def _origin(pointer: str, found: JsonObject, emitted: JsonObject) -> str:
    """Return the place in ``emitted`` of what is at ``pointer`` in ``found``, made of it."""
    tokens = tuple(split(pointer))
    at, used = "", 0
    for value, count in _walk(found, tokens):
        if isinstance(value, _Schema):
            at, used = value.at, count
    rest = tokens[used:]
    place = at
    for token in rest:
        place = child(place, token)
    try:
        Type(emitted, place)
    except NoSchemaError:
        return at
    return place


def _subschemas(schema: JsonObject, at: str) -> Iterator[tuple[JsonObject, str]]:
    """Yield the schemas that ``schema`` holds directly, each with its place."""
    for keyword, value in schema.items():
        place = child(at, keyword)
        inner: list[tuple[JsonValue, str]] = []
        if keyword in _MAPS and isinstance(value, dict):
            inner = [(item, child(place, name)) for name, item in value.items()]
        elif (keyword in _LISTS or keyword == "items") and isinstance(value, list):
            inner = [(item, child(place, index)) for index, item in enumerate(value)]
        elif keyword in _SINGLE:
            inner = [(value, place)]
        for item, where in inner:
            if isinstance(item, dict):
                yield item, where


def _not_of_the_profile(schema: JsonObject, at: str) -> Iterator[Diagnostic]:
    """Yield what the meta-schema says of the innermost schemas that it rejects.

    It says of a schema that holds one of no kind that it is of no kind itself.
    """
    problems = _spec.schema_set().validate(schema, _PROFILE)
    if not problems:
        return
    deeper = [
        found
        for inner, where in _subschemas(schema, at)
        for found in _not_of_the_profile(inner, where)
    ]
    yield from deeper or (replace(each, pointer=at + each.pointer) for each in problems)


def profile_type(emitted: JsonObject) -> tuple[JsonObject, tuple[Diagnostic, ...]]:
    """Return the profile schema of ``emitted``, and why it is none: empty when it is one.

    The pointer of each diagnostic is a place in ``emitted``.
    """
    found = _normalised(emitted)
    plain = _object(_plain(found))
    problems = tuple(_not_of_the_profile(plain, "")) or check_profile(Type(plain))
    return plain, tuple(
        replace(problem, pointer=_origin(problem.pointer, found, emitted)) for problem in problems
    )
