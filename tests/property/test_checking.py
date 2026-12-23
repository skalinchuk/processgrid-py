"""A ``given`` the case format accepts has a result; one that it refuses raises ``ValueError``.

``processgrid.checking`` promises a result for every ``given`` its case format accepts and
``ValueError`` for every other. Each input is generated together with its class, decided here and
not by the engine: it is valid by construction, built from parts that the case format accepts, or
it is such an input with exactly one named rule of the format broken. A valid input must have a
result, and a broken one must be refused. The rules are those of the JSON Schema of the cases and
those that ``conformance/README.md`` of the specification adds to it: at least one embedded
manifest, a file never named as a manifest, a ``now`` that is an instant, a variable whose type is
a profile schema and whose value lies in it exactly when ``valueOutsideType`` is not true. The
contents of the valid inputs are wrong in every other way: a number of too many digits to write, a
descriptor given as a file that cannot be read, a manifest that is not even an object.
"""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal

from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from processgrid import checking
from processgrid.core._json import JsonObject, JsonValue

EXAMPLES = max(500, settings().max_examples)
"""At least 500 inputs of each format, more where the profile asks for more."""

type Labelled = tuple[JsonValue, str | None]
"""An input and the rule it breaks; ``None`` when it is valid by construction."""


def _power(digits: int) -> JsonValue:
    # A power with a natural exponent is an int, which the stubs cannot tell from its operands.
    found: int = pow(10, digits)
    return found


def _items(inner: st.SearchStrategy[JsonValue]) -> st.SearchStrategy[JsonValue]:
    return st.one_of(
        st.lists(inner, max_size=3), st.dictionaries(st.text(max_size=6), inner, max_size=3)
    )


scalars: st.SearchStrategy[JsonValue] = st.one_of(
    st.none(),
    st.booleans(),
    st.integers(),
    # Built, not listed: the strategy would be written with them, and Python refuses to write them.
    st.integers(4400, 5000).map(_power),
    st.decimals(allow_nan=False, allow_infinity=False).map(Decimal),
    st.text(max_size=8),
)
values: st.SearchStrategy[JsonValue] = st.recursive(scalars, _items, max_leaves=8)
not_objects: st.SearchStrategy[JsonValue] = st.one_of(scalars, st.lists(values, max_size=3))

DESCRIPTOR = (
    "apiVersion: processgrid/v1alpha1\nkind: Package\nmetadata: {name: p, version: 1.0.0}\n"
)
TEXTS: list[JsonValue] = [
    DESCRIPTOR,
    DESCRIPTOR + "spec: {manifests: [skills]}\n",
    DESCRIPTOR + "spec: {manifests: ['../etc']}\n",
    DESCRIPTOR + "spec: {exports: {processes: [none]}}\n",
    "kind: Package\n",
    "this is: [not yaml",
    "kind: Skill\nmaximum: 1" + "0" * 5000 + "\n",
    "a: 1e999999\n",
    "a: &x [*x]\n",
    "? [a]\n: 1\n",
    "",
    {"type": "bytes", "base64": "YTog"},
]
"""Contents of files that the case format accepts, each read as a file of manifests or not."""
LINK: JsonValue = {"type": "link", "target": "a.yaml"}
RIGHT_NAMES = ["processgrid.yaml", "sub/processgrid.yaml", "a.yaml", "skills/a.yaml", "b.json"]
WRONG_NAMES = ["../../etc/passwd", ".hidden/a.yaml", "A.yaml", "a//b.yaml", "/a.yaml"]
WRONG_CONTENTS: list[JsonValue] = [1, None, ["a"], {"type": "bytes", "base64": "!"}, {"type": "x"}]
STATES = ["draft", "validated", "verified", "released", "deprecated", "retired"]
NOT_INSTANTS = [
    "2026-02-30T10:00:00Z",
    "2025-02-29T10:00:00Z",
    "2026-13-01T10:00:00Z",
    "2026-00-10T10:00:00Z",
    "2026-03-01T24:00:00Z",
    "2026-03-01T10:60:00Z",
    "2026-03-01T10:00:61Z",
    "2026-03-01T10:00:00+24:00",
    "2026-03-01T10:00:00-01:60",
]
"""Texts of the form of ``now`` in the case format that are no RFC 3339 date and time."""


@st.composite
def instants(draw: st.DrawFn) -> str:
    """Return an RFC 3339 date and time with an offset that exists."""
    moment = draw(st.datetimes(min_value=datetime(1, 1, 2), max_value=datetime(9999, 12, 30)))
    minutes = draw(st.integers(-(23 * 60 + 59), 23 * 60 + 59))
    zone = UTC if minutes == 0 else timezone(timedelta(minutes=minutes))
    text = moment.replace(tzinfo=zone).isoformat()
    return text.replace("+00:00", "Z") if draw(st.booleans()) else text


@st.composite
def manifest(draw: st.DrawFn) -> JsonValue:
    """Return a manifest or any other value: the case format accepts any as a manifest."""
    kind = draw(st.sampled_from(["Package", "Skill"]))
    metadata: JsonObject = {"name": "p", "version": "1.0.0"}
    found: JsonObject = {"apiVersion": "processgrid/v1alpha1", "kind": kind, "metadata": metadata}
    return draw(st.one_of(st.just(found), values))


@st.composite
def environment(draw: st.DrawFn) -> JsonValue:
    found: JsonObject = {"name": draw(st.sampled_from(["dev", "p"]))}
    if draw(st.booleans()):
        secrets = draw(st.lists(st.text(min_size=1, max_size=4), unique=True, max_size=2))
        found["secrets"] = list[JsonValue](secrets)
    if draw(st.booleans()):
        principals = draw(st.lists(st.sampled_from(["user:a", "group:b"]), unique=True))
        found["principals"] = list[JsonValue](principals)
    return found


@st.composite
def registry(draw: st.DrawFn) -> JsonValue:
    versions: list[JsonValue] = [
        {"manifest": draw(manifest()), "state": draw(st.sampled_from(STATES))}
        for _ in range(draw(st.integers(0, 2)))
    ]
    found: JsonObject = {"versions": versions}
    if draw(st.booleans()):
        kind = draw(st.sampled_from(["Skill", "Agent", "Process", "Package"]))
        found["transition"] = {
            "kind": kind,
            "name": "p",
            "version": "1.0.0",
            "to": draw(st.sampled_from(STATES)),
        }
    return found


@st.composite
def contexts(draw: st.DrawFn) -> JsonObject:
    """Return the contexts beyond manifests and files, each given or not, each valid."""
    found: JsonObject = {}
    if draw(st.booleans()):
        found["environment"] = draw(environment())
    if draw(st.booleans()):
        found["registry"] = draw(registry())
    if draw(st.booleans()):
        found["now"] = draw(instants())
    return found


def _broken_context(draw: st.DrawFn, found: JsonObject) -> str:
    """Break one rule of the contexts of ``found`` and return its name."""
    rule = draw(st.sampled_from(["environment", "registry", "now-form", "now-instant", "member"]))
    if rule == "environment":
        wrong: list[JsonValue] = [{}, {"name": "dev", "secrets": "a"}, {"name": ""}, "dev"]
        found["environment"] = draw(st.sampled_from(wrong))
    elif rule == "registry":
        wrong = [{}, {"versions": [], "transition": {}}, {"versions": [{"state": "draft"}]}]
        found["registry"] = draw(st.sampled_from(wrong))
    elif rule == "now-form":
        found["now"] = draw(st.sampled_from(["not a time", "2026-03-01 10:00:00Z", "2026-03-01"]))
    elif rule == "now-instant":
        found["now"] = draw(st.sampled_from(NOT_INSTANTS))
    else:
        found["enviroment"] = {"name": "dev"}
    return rule


def _broken_names(draw: st.DrawFn, found: JsonObject, rule: str, manifest: str) -> str:
    """Break a rule of the names or contents of ``found`` and return its name."""
    if rule == "names":
        where = draw(st.sampled_from(["manifests", "files"]))
        held = found.setdefault(where, {})
        assert isinstance(held, dict)
        held[draw(st.sampled_from(WRONG_NAMES))] = "a: 1\n"
        return f"a name of {where} of the wrong form"
    files = found.setdefault("files", {})
    assert isinstance(files, dict)
    if draw(st.booleans()):
        files[manifest] = "a: 1\n"
        return "a file named as a manifest"
    files["c.yaml"] = draw(st.sampled_from(WRONG_CONTENTS))
    return "a file of the wrong content"


@st.composite
def validation_given(draw: st.DrawFn) -> Labelled:
    names = draw(st.lists(st.sampled_from(RIGHT_NAMES), min_size=1, max_size=4, unique=True))
    split = draw(st.integers(1, len(names)))
    found: JsonObject = {"manifests": {name: draw(manifest()) for name in names[:split]}}
    if draw(st.booleans()):
        found["files"] = {name: draw(st.sampled_from([*TEXTS, LINK])) for name in names[split:]}
    found |= draw(contexts())
    rule = draw(
        st.sampled_from([None, None, None, "object", "manifests", "names", "files", "contexts"])
    )
    if rule is None:
        return found, None
    if rule == "object":
        return draw(not_objects), "not an object"
    if rule == "manifests":
        broken = draw(st.sampled_from(["missing", "empty", "not-an-object"]))
        if broken == "missing":
            del found["manifests"]
        else:
            found["manifests"] = {} if broken == "empty" else draw(not_objects)
        return found, f"manifests {broken}"
    if rule in ("names", "files"):
        return found, _broken_names(draw, found, rule, names[0])
    return found, _broken_context(draw, found)


@st.composite
def files_given(draw: st.DrawFn) -> tuple[JsonValue, JsonValue, str | None]:
    """Return files, the given beside them, and the rule they break; ``None`` for none."""
    others = draw(st.lists(st.sampled_from(RIGHT_NAMES[1:]), max_size=3, unique=True))
    files: JsonObject = {name: draw(st.sampled_from([*TEXTS, LINK])) for name in others}
    # A descriptor named so, a regular file that is not hidden, is read wherever it lies.
    files["processgrid.yaml"] = draw(st.sampled_from(TEXTS))
    beside: JsonObject | None = draw(st.one_of(st.none(), contexts()))
    rule = draw(
        st.sampled_from([None, None, None, "nothing", "names", "contents", "beside", "contexts"])
    )
    if rule is None:
        return files, beside, None
    if rule == "nothing":
        nothing: list[JsonValue] = [{}, {"readme.md": "a"}, {"processgrid.yaml": LINK}, []]
        return draw(st.sampled_from(nothing)), beside, "no file of manifests"
    if rule == "names":
        files[draw(st.sampled_from(WRONG_NAMES))] = "a: 1\n"
        return files, beside, "a name of the wrong form"
    if rule == "contents":
        files["c.yaml"] = draw(st.sampled_from(WRONG_CONTENTS))
        return files, beside, "a file of the wrong content"
    if rule == "beside":
        wrong: list[JsonValue] = [{"manifests": {}}, {"files": {}}, [], "now"]
        return files, draw(st.sampled_from(wrong)), "a given beside the files it cannot be"
    found: JsonObject = {} if beside is None else beside
    return files, found, _broken_context(draw, found)


def _json(value: JsonValue) -> JsonValue:
    """Return ``value`` as JSON data, to make a strategy of one kind a strategy of JSON."""
    return value


def _array(items: list[str] | list[int]) -> JsonValue:
    return list[JsonValue](items)


def _record(members: dict[str, str] | dict[str, int]) -> JsonValue:
    return dict[str, JsonValue](members)


type Sampled = tuple[JsonValue, st.SearchStrategy[JsonValue], st.SearchStrategy[JsonValue]]

VARIABLE_TYPES: list[Sampled] = [
    (
        {"type": "integer"},
        st.integers().map(_json),
        st.one_of(st.text(), st.booleans(), st.none()).map(_json),
    ),
    (
        {"type": "string"},
        st.text().map(_json),
        st.one_of(st.integers().map(_json), st.lists(st.text(), max_size=2).map(_array)),
    ),
    (
        {"type": "string", "maxLength": 3},
        st.text(max_size=3).map(_json),
        st.text(min_size=4).map(_json),
    ),
    ({"type": "boolean"}, st.booleans().map(_json), st.one_of(st.integers(), st.text()).map(_json)),
    (
        {"type": "number"},
        st.one_of(st.integers(), st.decimals(allow_nan=False, allow_infinity=False)).map(_json),
        st.text().map(_json),
    ),
    (
        {"type": "array", "items": {"type": "integer"}},
        st.lists(st.integers(), max_size=3).map(_array),
        st.lists(st.text(), min_size=1, max_size=3).map(_array),
    ),
    (
        {"type": "object", "properties": {"a": {"type": "string"}}, "additionalProperties": False},
        st.fixed_dictionaries({}, optional={"a": st.text()}).map(_record),
        st.one_of(
            st.fixed_dictionaries({"a": st.integers()}).map(_record),
            st.just({"b": "c"}).map(_record),
        ),
    ),
    (
        {"type": "string", "format": "date-time"},
        instants().map(_json),
        st.sampled_from(NOT_INSTANTS).map(_json),
    ),
    ({}, values, st.nothing()),
]
"""Schemas of the type profile, each with values inside it and outside it."""
NOT_PROFILE: list[JsonValue] = [
    {"type": "string", "pattern": "("},
    {"$ref": "#/x"},
    {"type": "nonsense"},
    {"type": "object", "properties": {"a": {"type": "string"}}},
    {"type": "object"},
]
"""Schemas that the type profile refuses: a pattern outside the subset, an open object."""


@st.composite
def variable(draw: st.DrawFn) -> tuple[JsonObject, str | None]:
    schema, inside, outside = draw(st.sampled_from(VARIABLE_TYPES))
    rule = draw(st.sampled_from([None, None, "inside-flagged", "outside-unflagged", "type"]))
    if rule == "type":
        found: JsonObject = {"type": draw(st.sampled_from(NOT_PROFILE)), "value": draw(values)}
        if draw(st.booleans()):
            found["valueOutsideType"] = draw(st.booleans())
        return found, "a type outside the profile"
    if rule == "outside-unflagged" and schema == {}:
        # The empty schema admits every value: none lies outside it.
        rule = "inside-flagged"
    out = rule == "outside-unflagged" or (rule is None and draw(st.booleans()) and schema != {})
    found = {"type": schema, "value": draw(outside if out else inside)}
    if rule == "inside-flagged" or (out and rule is None):
        found["valueOutsideType"] = True
    elif draw(st.booleans()):
        found["valueOutsideType"] = False
    return found, None if rule is None else f"a value {rule}"


@st.composite
def expression_given(draw: st.DrawFn) -> Labelled:
    found: JsonObject = {
        "language": "cel",
        "expression": draw(st.sampled_from(["x", "x + 1", "${ x }", "(" * 300, "size(y)"])),
    }
    if draw(st.booleans()):
        found["form"] = draw(st.sampled_from(["expression", "manifest-string", "member"]))
    broken: list[str] = []
    if draw(st.booleans()):
        named = draw(st.lists(st.sampled_from(["x", "y"]), max_size=2, unique=True))
        variables: JsonObject = {}
        for name in named:
            variables[name], rule = draw(variable())
            broken += [] if rule is None else [rule]
        found["variables"] = variables
    rule = draw(st.sampled_from([None, None, None, "object", "language", "member", "format"]))
    if rule == "object":
        return draw(not_objects), "not an object"
    if rule == "language":
        found["language"] = draw(st.sampled_from(["CEL", "jsonata", "", 1]))
        broken.append("a language that is not cel")
    elif rule == "member":
        found[draw(st.sampled_from(["langauge", "variable"]))] = "cel"
        broken.append("a member the format does not have")
    elif rule == "format":
        which = draw(st.sampled_from(["expression", "form", "variables", "variable"]))
        wrong: dict[str, JsonValue] = {"expression": "", "form": "template", "variables": []}
        if which == "variable":
            incomplete: list[JsonValue] = [{"type": {}}, {"value": 1}, 1]
            found["variables"] = {"x": draw(st.sampled_from(incomplete))}
        else:
            found[which] = wrong[which]
        broken.append(f"a wrong {which}")
    return found, broken[0] if broken else None


def _outcome(run: Callable[[], JsonObject | list[JsonObject]], rule: str | None) -> None:
    """Assert that a valid input has a result and that one that breaks ``rule`` is refused."""
    event(rule or "valid by construction")
    if rule is not None:
        try:
            run()
        except ValueError:
            return
        raise AssertionError(f"an input that breaks the rule of {rule} was not refused")
    found = run()
    if isinstance(found, dict):
        assert found["outcome"] in (
            "valid",
            "invalid",
            "value",
            "absent",
            "type-error",
            "evaluation-error",
        )
    else:
        assert all(isinstance(place, dict) for place in found)


@settings(max_examples=EXAMPLES, suppress_health_check=[HealthCheck.too_slow])
@given(validation_given())
def test_a_validation_given_has_a_result_exactly_when_it_breaks_no_rule(case: Labelled) -> None:
    found, rule = case
    _outcome(lambda: checking.validate(found), rule)
    _outcome(lambda: checking.scopes(found), rule)


@settings(max_examples=EXAMPLES, suppress_health_check=[HealthCheck.too_slow])
@given(files_given())
def test_a_package_of_files_has_a_result_exactly_when_it_breaks_no_rule(
    case: tuple[JsonValue, JsonValue, str | None],
) -> None:
    files, beside, rule = case
    _outcome(lambda: checking.validate_files(files, given=beside), rule)
    _outcome(lambda: checking.scopes_files(files, given=beside), rule)


@settings(max_examples=EXAMPLES, suppress_health_check=[HealthCheck.too_slow])
@given(expression_given())
def test_an_expression_given_has_a_result_exactly_when_it_breaks_no_rule(case: Labelled) -> None:
    found, rule = case
    _outcome(lambda: checking.evaluate(found), rule)
