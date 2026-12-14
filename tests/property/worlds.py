"""Hypothesis strategies for worlds of static validation: manifests, files and contexts.

``manifests(kind)`` draws a manifest of ``kind`` by walking the specification's schema of that
kind, as vendored with the engine: every object gets its required members and some of its others,
every ``anyOf`` one of its branches, every string a value that the schema's pattern accepts. The
values are often wrong on purpose:

- at any node, with a small probability, the value is replaced by one of another type or shape,
  or a required member is left out, or a member that is not declared is added;
- every name, step identifier, version and reference is drawn from a few short pools, so that a
  reference often finds its target and often does not, a step's ``next`` often leads back to a
  step before it (a cycle), and two packages often depend on each other;
- an expression is drawn from a pool of well-typed and ill-typed expressions and of text of any
  shape between ``${`` and ``}``;
- a type position holds a type of the profile drawn by ``profile_documents``, a reference to a
  schema file, or a value drawn from the profile's own meta-schema, which is often not a type.

``worlds()`` draws a ``World`` of such manifests, by the names a package gives its documents,
with or without the files of the packages, an environment, a registry, the time and what the
engine supports.
``json_worlds()`` draws a ``World`` of documents of arbitrary JSON values (and sometimes of bytes),
some of them shaped like a manifest only at the top.
"""

import functools
import re
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urldefrag, urljoin

from hypothesis import strategies as st
from tests.property.strategies import TEXT, arbitrary_expressions, profile_documents

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.canonical import Canonical, canonical
from processgrid.core.documents import Parsed
from processgrid.core.validator import (
    Document,
    Engine,
    Environment,
    Link,
    RegisteredVersion,
    Registry,
    Transition,
    World,
)

API = "processgrid/v1alpha1"
SCHEMA_OF_KIND = {
    "Package": "schemas/package.schema.json",
    "Process": "schemas/process.schema.json",
    "Skill": "schemas/skill.schema.json",
    "Agent": "schemas/agent.schema.json",
    "Connection": "schemas/connection.schema.json",
    "Trigger": "schemas/trigger.schema.json",
    "Environment": "schemas/environment.schema.json",
    "EvalSuite": "schemas/eval-suite.schema.json",
    "Policy": "schemas/policy.schema.json",
}
"""The schema of every kind of manifest."""
KINDS = tuple(SCHEMA_OF_KIND)
LOCKFILE_SCHEMA = "schemas/lockfile.schema.json"
META_SCHEMA = "profiles/json-schema-profile.schema.json"
DEPTH = 6
"""Below this depth an object gets only its required members and an array only its least items."""

NAMES = ["intake", "weigh", "lab-records", "units", "a", "prod"]
STEP_IDS = ["start", "weigh", "review", "done", "a"]
VERSIONS = ["1.0.0", "1.2.0", "2.0.0", "0.1.0-rc.1"]
RANGES = ["^1.0", "^1", "~1.2", "1.0.0", ">=1.0.0 <2.0.0", "^2", "^3.1"]
WELL_TYPED = [
    "${ input }",
    "${ input.sampleIds }",
    "${ state.rechecks + 1 }",
    "${ steps.weigh.output }",
    "${ steps.done.output.accepted }",
    "${ item }",
    "${ size(input.sampleIds) > 0 }",
    "${ secrets.password }",
    "${ error.code }",
    "${ true }",
]
ILL_TYPED = [
    "${ input. }",
    "${ 1 + 'a' }",
    "${ steps.nowhere.output }",
    "${ state.rechecks.size() }",
    "${ unknown }",
    "${ input.sampleIds[0] + 1 }",
    "${ ${ input } }",
]
EXPRESSIONS = WELL_TYPED + ILL_TYPED
PATHS = [
    "types/request.schema.json",
    "types/request.schema.json#/$defs/Reply",
    "../types/request.schema.json#/$defs/Reply",
    "prompts/classify.md",
    "src/main.js",
    "skills",
    "missing/file.yaml",
    "../outside.js",
]
POOL = (
    NAMES
    + STEP_IDS
    + VERSIONS
    + RANGES
    + EXPRESSIONS
    + PATHS
    + [f"{name}@{version}" for name in NAMES[:4] for version in ("^1.0", "^2", "1.0.0")]
    + ["lab-records/request.register", "model.invoke", "lab-records/lims", "units/weigh"]
    + ["PT1M", "PT30S", "P1D", "PT0S", "1h", "sha256:" + "0" * 64, "sha256:" + "ab" * 32]
    + ["password", "user", "token", "reviewers", "ops", "Hello {{ input.x }}", "", " ", "x"]
    + ["draft", "validated", "verified", "released", "deprecated", "retired", "stable"]
    + ["string", "integer", "object", "error", "warning", "info", "USD", "EUR"]
)
"""Strings that the walk draws from first, where a schema accepts them."""
STATES = ["draft", "validated", "verified", "released", "deprecated", "retired", "nonsense"]
NOW = [datetime(2026, 1, 1, tzinfo=UTC), datetime(2030, 6, 30, 12, tzinfo=UTC)]


@functools.cache
def _files() -> dict[str, JsonValue]:
    """Every vendored file of the specification, by its ``$id`` and by its path."""
    found: dict[str, JsonValue] = {}
    for path in _spec.files():
        if path.endswith(".json"):
            value = _spec.read(path)
            found[path] = value
            if isinstance(value, dict) and isinstance(value.get("$id"), str):
                found[str(value["$id"])] = value
    return found


def _base(path: str) -> str:
    """Return the ``$id`` of the vendored file ``path``."""
    value = _files()[path]
    assert isinstance(value, dict)
    return str(value["$id"])


def _resolve(reference: str, base: str) -> tuple[JsonValue, str]:
    """Return the schema ``reference`` names from the schema whose ``$id`` is ``base``."""
    uri, fragment = urldefrag(urljoin(base, reference))
    target = _files()[uri]
    for part in fragment.split("/")[1:]:
        key = part.replace("~1", "/").replace("~0", "~")
        assert isinstance(target, dict)
        target = target[key]
    return target, uri


@functools.cache
def _pool(pattern: str | None, least: int, most: int) -> tuple[str, ...]:
    """The strings of ``POOL`` that ``pattern`` and the bounds of length accept."""
    compiled = re.compile(pattern) if pattern is not None else None
    return tuple(
        text
        for text in POOL
        if least <= len(text) <= most and (compiled is None or compiled.search(text))
    )


small_json: st.SearchStrategy[JsonValue] = st.recursive(
    st.none()
    | st.booleans()
    | st.integers(min_value=-(2**70), max_value=2**70)
    | st.decimals(allow_nan=False, allow_infinity=False, places=3)
    | st.sampled_from(POOL)
    | st.text(TEXT, max_size=6),
    lambda inner: (
        st.lists(inner, max_size=3)
        | st.dictionaries(st.sampled_from(POOL) | st.text(TEXT, max_size=4), inner, max_size=3)
    ),
    max_leaves=6,
)
"""Any JSON value, small, its strings often taken from the pools."""

expression_text: st.SearchStrategy[str] = st.sampled_from(EXPRESSIONS) | arbitrary_expressions.map(
    lambda text: "${ " + text + " }"
)
"""An expression of the pools, or text of any shape written as one."""


def _merge(schema: JsonObject, other: JsonValue) -> JsonObject:
    """Return ``other`` with the keywords of ``schema`` that apply beside it added."""
    if not isinstance(other, dict):
        return dict(schema)
    merged: JsonObject = {**other}
    for keyword, value in schema.items():
        if keyword == "properties" and isinstance(value, dict):
            known = merged.get("properties")
            merged["properties"] = {**(known if isinstance(known, dict) else {}), **value}
        elif keyword == "required" and isinstance(value, list):
            known = merged.get("required")
            merged["required"] = [*(known if isinstance(known, list) else []), *value]
        else:
            merged.setdefault(keyword, value)
    return merged


def _shape(draw: st.DrawFn, schema: JsonObject, base: str) -> tuple[JsonObject, str]:
    """Follow the references of ``schema`` and pick a branch of each union; merge what remains."""
    for _ in range(8):
        if "$ref" in schema:
            rest = {key: value for key, value in schema.items() if key != "$ref"}
            target, base = _resolve(str(schema["$ref"]), base)
            schema = _merge(rest, target)
            continue
        union = next((key for key in ("anyOf", "oneOf") if key in schema), None)
        if union is not None:
            branches = schema[union]
            assert isinstance(branches, list)
            rest = {key: value for key, value in schema.items() if key != union}
            options: list[JsonValue] = branches
            schema = _merge(rest, draw(st.sampled_from(options)))
            continue
        break
    return schema, base


def _type_position(schema: JsonObject, base: str) -> bool:
    """Whether ``schema`` is, through references alone, the profile's meta-schema: a type."""
    while isinstance(schema.get("$ref"), str):
        uri = urljoin(base, str(schema["$ref"]))
        if uri.endswith(META_SCHEMA):
            return True
        target, base = _resolve(str(schema["$ref"]), base)
        if not isinstance(target, dict):
            return False
        schema = target
    return False


def _kind_of(schema: JsonObject) -> str | None:
    declared = schema.get("type")
    if isinstance(declared, str):
        return declared
    if isinstance(declared, list) and declared:
        return str(declared[0])
    if {"properties", "required", "additionalProperties", "propertyNames"} & schema.keys():
        return "object"
    if {"items", "prefixItems"} & schema.keys():
        return "array"
    if {"pattern", "minLength", "maxLength"} & schema.keys():
        return "string"
    return None


def _wrong(draw: st.DrawFn, rate: int) -> bool:
    """Whether to give a wrong value here: one node in ``rate``, none when ``rate`` is 0."""
    return rate > 0 and draw(st.integers(min_value=1, max_value=rate)) == 1


@st.composite
def from_schema(
    draw: st.DrawFn, schema: JsonValue, base: str, depth: int = 0, rate: int = 0
) -> JsonValue:
    """Draw a value of ``schema``, often a wrong one (see the module), its ``$id`` ``base``."""
    if depth > 0 and _wrong(draw, rate):
        return draw(small_json)
    if not isinstance(schema, dict):
        return draw(small_json)
    if _type_position(schema, base):
        return draw(_types(depth, rate))
    schema, base = _shape(draw, schema, base)
    if "const" in schema:
        return schema["const"]
    enum = schema.get("enum")
    if isinstance(enum, list) and enum:
        return draw(st.sampled_from(enum))
    return draw(_of_kind(draw, schema, base, depth, rate))


def _of_kind(
    draw: st.DrawFn, schema: JsonObject, base: str, depth: int, rate: int
) -> st.SearchStrategy[JsonValue]:
    """Return the strategy for a value of the type ``schema`` declares or implies."""
    choices = schema.get("type")
    if isinstance(choices, list):
        schema = {**schema, "type": draw(st.sampled_from(choices))}
    kind = _kind_of(schema)
    if kind == "object":
        return _object(schema, base, depth, rate)
    if kind == "array":
        return _array(schema, base, depth, rate)
    by_kind: dict[str | None, st.SearchStrategy[JsonValue]] = {
        "string": _string(schema),
        "integer": _number(schema, integer=True),
        "number": _number(schema, integer=False),
        "boolean": st.booleans(),
        "null": st.none(),
    }
    return by_kind.get(kind, small_json | expression_text)


@st.composite
def _types(draw: st.DrawFn, depth: int, rate: int) -> JsonValue:
    """Draw what a type position holds: a profile type, a reference to a file, or a wrong one."""
    choice = draw(st.integers(min_value=0, max_value=3))
    if choice == 0:
        return draw(profile_documents())
    if choice == 1:
        return {"$ref": draw(st.sampled_from([path for path in PATHS if ".schema.json" in path]))}
    return draw(from_schema(_files()[META_SCHEMA], _base(META_SCHEMA), depth + 2, rate))


def _keys(schema: JsonObject) -> st.SearchStrategy[str]:
    names = schema.get("propertyNames")
    if isinstance(names, dict):
        enum = names.get("enum")
        if isinstance(enum, list) and enum:
            return st.sampled_from([str(item) for item in enum])
        return _string(names)
    return st.sampled_from(POOL)


@st.composite
def _object(draw: st.DrawFn, schema: JsonObject, base: str, depth: int, rate: int) -> JsonValue:
    members = schema.get("properties")
    declared: JsonObject = members if isinstance(members, dict) else {}
    required = schema.get("required")
    needed = [str(name) for name in required] if isinstance(required, list) else []
    result: JsonObject = {}
    for name in sorted(declared.keys() | set(needed)):
        wanted = name in needed or (depth < DEPTH and draw(st.booleans()))
        # A required member is sometimes left out, an optional one is often given.
        if wanted and not (name in needed and _wrong(draw, rate)):
            result[name] = draw(from_schema(declared.get(name, True), base, depth + 1, rate))
    extra = schema.get("additionalProperties")
    if depth < DEPTH and isinstance(extra, dict):
        for name in draw(st.lists(_keys(schema), max_size=3, unique=True)):
            result.setdefault(name, draw(from_schema(extra, base, depth + 1, rate)))
    if _wrong(draw, rate):
        result[draw(st.sampled_from(POOL))] = draw(small_json)
    return result


@st.composite
def _array(draw: st.DrawFn, schema: JsonObject, base: str, depth: int, rate: int) -> JsonValue:
    prefix = schema.get("prefixItems")
    result: list[JsonValue] = [
        draw(from_schema(item, base, depth + 1, rate))
        for item in (prefix if isinstance(prefix, list) else [])
    ]
    least = schema.get("minItems")
    count = least if isinstance(least, int) else 0
    if depth < DEPTH:
        count += draw(st.integers(min_value=0, max_value=2))
    items = schema.get("items", True)
    result += [draw(from_schema(items, base, depth + 1, rate)) for _ in range(count)]
    if schema.get("uniqueItems") is True and not _wrong(draw, rate):
        # Equal items are dropped, which may leave fewer than ``minItems``: rarely, and wrong too.
        result = [item for index, item in enumerate(result) if item not in result[:index]]
    return result


def _string(schema: JsonObject) -> st.SearchStrategy[str]:
    pattern = schema.get("pattern")
    least = schema.get("minLength")
    most = schema.get("maxLength")
    bounds = (least if isinstance(least, int) else 0, most if isinstance(most, int) else 10**6)
    text = str(pattern) if pattern is not None else None
    pool = _pool(text, *bounds)
    if text is not None and "\\$\\{" in text:
        return expression_text
    if pool:
        return st.sampled_from(pool)
    if text is not None:
        return st.from_regex(text, fullmatch=True)
    return st.text(TEXT, min_size=bounds[0], max_size=min(bounds[1], bounds[0] + 8))


def _bound(schema: JsonObject, inclusive: str, exclusive: str, step: int) -> int | None:
    """Return the least or greatest whole number a numeric schema admits; ``None`` if unbounded."""
    for keyword, shift in ((inclusive, 0), (exclusive, step)):
        value = schema.get(keyword)
        if isinstance(value, int | Decimal) and not isinstance(value, bool):
            return int(value) + shift
    return None


def _number(schema: JsonObject, *, integer: bool) -> st.SearchStrategy[JsonValue]:
    least = _bound(schema, "minimum", "exclusiveMinimum", 1)
    least = -5 if least is None else least
    most = _bound(schema, "maximum", "exclusiveMaximum", -1)
    most = least + 100 if most is None else max(least, most)
    whole = st.integers(min_value=least, max_value=most)
    if integer:
        return whole.map(int)
    halves = whole.filter(lambda n: n < most).map(lambda n: Decimal(n) + Decimal("0.5"))
    return whole.map(int) | halves


RATES = st.sampled_from([0, 0, 0, 200, 40])
"""How often a node of one manifest is wrong: never in most, so that most pass their schema and
reach the rules, where references, cycles and expressions are wrong; one node in 200 or 40 in the
others."""


def manifests(kind: str) -> st.SearchStrategy[JsonValue]:
    """Draw a manifest of ``kind`` from the schema of its kind, often wrong (see the module)."""
    path = SCHEMA_OF_KIND[kind]
    return RATES.flatmap(lambda rate: from_schema(_files()[path], _base(path), rate=rate))


def _model_provider(name: str, provider: str) -> JsonValue:
    return {
        "apiVersion": API,
        "kind": "Connection",
        "metadata": {"name": name},
        "spec": {"type": "model-provider", "configuration": {"provider": provider, "model": "m"}},
    }


@st.composite
def _agents(draw: st.DrawFn) -> JsonValue:
    """Draw an agent; its policy, where it has one, often has a cost budget."""
    agent = draw(manifests("Agent"))
    spec = agent.get("spec") if isinstance(agent, dict) else None
    policy = spec.get("policy") if isinstance(spec, dict) else None
    if isinstance(policy, dict) and draw(st.booleans()):
        currency = draw(st.sampled_from(CURRENCIES))
        policy["budget"] = {"cost": {"amount": 250, "currency": currency}}
    return agent


def _manifests_of(kind: str) -> st.SearchStrategy[JsonValue]:
    """Draw a manifest of ``kind``, a connection or an agent often with what an engine supports.

    The configuration of a connection is an open object in its schema, so a drawn one names a
    provider only by chance; one drawn here names a provider of the pool. The budget of an agent
    is optional and rarely drawn with a cost; here it often has one, in a currency of
    ``CURRENCIES``. An engine drawn by ``worlds()`` may or may not support either.
    """
    if kind == "Agent":
        return _agents()
    drawn = manifests(kind)
    if kind != "Connection":
        return drawn
    providers = st.builds(_model_provider, st.sampled_from(NAMES), st.sampled_from(NAMES))
    return drawn | providers


def lockfiles() -> st.SearchStrategy[JsonValue]:
    """Draw the data of a lockfile from its schema, often wrong."""
    return RATES.flatmap(
        lambda rate: from_schema(_files()[LOCKFILE_SCHEMA], _base(LOCKFILE_SCHEMA), rate=rate)
    )


def _bytes(value: JsonValue) -> bytes:
    """Return ``value`` written as JSON, which YAML reads too; a broken text when it cannot be."""
    written = canonical(value)
    return written.data if isinstance(written, Canonical) else b"{ broken: [\n"


ROOTS = ["", "lab", "lab/units"]
"""The directories the packages of a world are drawn at; one lies inside another."""


@st.composite
def _documents(draw: st.DrawFn) -> list[tuple[str, JsonValue]]:
    """Draw manifests of every kind, each named as a package would name it."""
    documents: list[tuple[str, JsonValue]] = []
    for index, kind in enumerate(draw(st.lists(st.sampled_from(KINDS), min_size=1, max_size=5))):
        root = draw(st.sampled_from(ROOTS))
        prefix = f"{root}/" if root else ""
        name = "processgrid.yaml" if kind == "Package" else f"{kind.lower()}s/m{index}.yaml"
        documents.append((prefix + name, draw(_manifests_of(kind))))
    return documents


@st.composite
def _package_files(draw: st.DrawFn, names: list[str]) -> dict[str, bytes | Link]:
    """Draw files of the packages: schema files, prompts, code, links and lockfiles."""
    files: dict[str, bytes | Link] = {}
    for root in ROOTS:
        prefix = f"{root}/" if root else ""
        if draw(st.booleans()):
            files[prefix + "types/request.schema.json"] = _bytes(draw(profile_documents()))
        if draw(st.booleans()):
            files[prefix + "prompts/classify.md"] = b"Classify {{ input.x }}."
        if draw(st.booleans()):
            files[prefix + "src/main.js"] = b"export function main(input) { return input; }\n"
        if draw(st.booleans()):
            files[prefix + "src/link.js"] = Link(draw(st.sampled_from(["main.js", "../../x"])))
        if draw(st.booleans()):
            files[prefix + "processgrid.lock"] = _bytes(draw(lockfiles()))
    for name in names:
        files.setdefault(name, b"{}")
    return files


@st.composite
def _environments(draw: st.DrawFn) -> Environment:
    return Environment(
        draw(st.sampled_from(NAMES)),
        frozenset(draw(st.lists(st.sampled_from(["password", "user", "token"]), max_size=3))),
        frozenset(draw(st.lists(st.sampled_from(["reviewers", "ops"]), max_size=2))),
    )


@st.composite
def _registries(draw: st.DrawFn) -> Registry:
    versions = draw(
        st.lists(
            st.builds(
                RegisteredVersion,
                st.sampled_from(KINDS).flatmap(manifests),
                st.sampled_from(STATES),
            ),
            max_size=2,
        )
    )
    transition = draw(
        st.none()
        | st.builds(
            Transition,
            st.sampled_from(KINDS),
            st.sampled_from(NAMES),
            st.sampled_from(VERSIONS),
            st.sampled_from(STATES),
        )
    )
    return Registry(tuple(versions), transition)


RUNTIMES = ["python", "typescript", "dotnet", "java"]
"""The runtimes of code implementations, as the schema of a skill lists them."""
CURRENCIES = ["USD", "EUR", "GBP"]
"""Currencies an engine accounts in: two of the pool's, which budgets often name, and one more."""


@st.composite
def _engines(draw: st.DrawFn) -> Engine:
    """Draw what an engine supports: some runtimes, providers named from the pool, currencies."""
    return Engine(
        frozenset(draw(st.lists(st.sampled_from(RUNTIMES), max_size=3))),
        frozenset(draw(st.lists(st.sampled_from(NAMES), max_size=3))),
        frozenset(draw(st.lists(st.sampled_from(CURRENCIES), max_size=2))),
    )


@st.composite
def worlds(draw: st.DrawFn) -> World:
    """Draw a world of manifests of every kind, with or without each context."""
    documents = draw(_documents())
    # Two documents of one name: the later is the one kept.
    named = dict(documents)
    files = draw(st.none() | _package_files(list(named)))
    # The files of the documents are their bytes, as a package directory read from disk has them.
    if files is not None:
        files.update({name: _bytes(value) for name, value in named.items()})
    return World(
        tuple(Document(name, Parsed(value)) for name, value in named.items()),
        files,
        draw(st.none() | _environments()),
        draw(st.none() | _registries()),
        draw(st.none() | st.sampled_from(NOW)),
        draw(st.none() | _engines()),
    )


def _as_json(members: dict[str, str]) -> JsonValue:
    return dict[str, JsonValue](members)


@st.composite
def _shaped(draw: st.DrawFn) -> JsonValue:
    """Draw an object with the members of a manifest at the top and anything below them."""
    metadata: st.SearchStrategy[JsonValue] = st.fixed_dictionaries(
        {"name": st.sampled_from(NAMES)}, optional={"version": st.sampled_from(VERSIONS)}
    ).map(_as_json)
    shaped: JsonObject = {
        "apiVersion": draw(st.just(API) | small_json),
        "kind": draw(st.sampled_from(KINDS) | small_json),
        "metadata": draw(metadata | small_json),
        "spec": draw(small_json),
    }
    return shaped


@st.composite
def json_worlds(draw: st.DrawFn) -> World:
    """Draw a world of documents of arbitrary JSON values, and sometimes of bytes."""
    contents = draw(
        st.lists(
            st.builds(Parsed, small_json | _shaped())
            | st.binary(max_size=40)
            | st.sampled_from([b"a: [", b"kind: Package\n", b"\xff\xfe", b"{}"]),
            min_size=1,
            max_size=4,
        )
    )
    documents: list[Document] = []
    for index, content in enumerate(contents):
        suffix = draw(st.sampled_from([".yaml", ".json"]))
        root = draw(st.sampled_from(ROOTS))
        prefix = f"{root}/" if root else ""
        name = prefix + ("processgrid.yaml" if index == 0 else f"d{index}{suffix}")
        documents.append(Document(name, content))
    return World(tuple(documents))
