"""Every ``given`` has a result or is refused with ``ValueError``: nothing else escapes.

``processgrid.checking`` promises a result for every ``given`` its case format accepts and
``ValueError`` for every other. The ``given``s are generated near the formats, so that many are
accepted and the others miss them by a member: a misspelt key, a value of the wrong type, a file of
the wrong name, a context without a member it requires. Their contents are wrong in other ways: a
number of too many digits to write, a descriptor given as a file that cannot be read, a type
outside the profile.
"""

from collections.abc import Callable
from decimal import Decimal

from hypothesis import HealthCheck, event, given, settings
from hypothesis import strategies as st

from processgrid import checking
from processgrid.core._json import JsonObject, JsonValue

EXAMPLES = max(500, settings().max_examples)
"""At least 500 ``given``s of each format, more where the profile asks for more."""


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
    {"type": "link", "target": "a.yaml"},
]
RIGHT_NAMES = ["processgrid.yaml", "sub/processgrid.yaml", "a.yaml", "skills/a.yaml", "b.json"]
WRONG_NAMES = ["../../etc/passwd", ".hidden/a.yaml", "A.yaml", "a//b.yaml"]


@st.composite
def near(draw: st.DrawFn, right: st.SearchStrategy[JsonValue]) -> JsonValue:
    """Return mostly a value of ``right``, and sometimes any value, which may be refused."""
    return draw(values) if draw(st.integers(0, 4)) == 0 else draw(right)


@st.composite
def names(draw: st.DrawFn) -> str:
    wrong = draw(st.integers(0, 4)) == 0
    return draw(st.sampled_from(WRONG_NAMES if wrong else RIGHT_NAMES))


@st.composite
def manifest(draw: st.DrawFn) -> JsonValue:
    kind = draw(st.sampled_from(["Package", "Skill"]))
    metadata: JsonObject = {"name": "p", "version": "1.0.0"}
    return {"apiVersion": "processgrid/v1alpha1", "kind": kind, "metadata": metadata}


@st.composite
def environment(draw: st.DrawFn) -> JsonValue:
    found: JsonObject = {"name": "dev"}
    if draw(st.booleans()):
        secrets = draw(st.lists(st.text(min_size=1, max_size=4), unique=True, max_size=2))
        found["secrets"] = list[JsonValue](secrets)
    choices: list[JsonValue] = [found, {}, {"name": "dev", "secrets": "not-a-list"}]
    return draw(st.sampled_from(choices))


@st.composite
def registry(draw: st.DrawFn) -> JsonValue:
    versions: list[JsonValue] = [
        {"manifest": draw(near(manifest())), "state": draw(st.sampled_from(["draft", "released"]))}
        for _ in range(draw(st.integers(0, 2)))
    ]
    found: JsonObject = {"versions": versions}
    if draw(st.booleans()):
        found["transition"] = {"kind": "Skill", "name": "p", "version": "1.0.0", "to": "released"}
    choices: list[JsonValue] = [found, {}, {"versions": [], "transition": {}}]
    return draw(st.sampled_from(choices))


@st.composite
def validation_given(draw: st.DrawFn) -> JsonValue:
    manifests: JsonObject = {
        draw(names()): draw(near(manifest())) for _ in range(draw(st.integers(0, 2)))
    }
    found: JsonObject = {"manifests": manifests}
    if draw(st.booleans()):
        count = draw(st.integers(0, 3))
        found["files"] = {draw(names()): draw(near(st.sampled_from(TEXTS))) for _ in range(count)}
    if draw(st.booleans()):
        found["environment"] = draw(near(environment()))
    if draw(st.booleans()):
        found["registry"] = draw(near(registry()))
    if draw(st.booleans()):
        times = st.sampled_from(["2026-03-01T10:00:00Z", "2026-13-45T99:00:00Z"])
        found["now"] = draw(near(times))
    if draw(st.integers(0, 9)) == 0:
        found["enviroment"] = {"name": "dev"}
    return draw(near(st.just(found)))


TYPES: list[JsonValue] = [
    {},
    {"type": "integer"},
    {"type": "string", "pattern": "("},
    {"$ref": "#/x"},
    {"type": "nonsense"},
    {"type": "object", "properties": {"a": {"type": "string"}}},
]


@st.composite
def variable(draw: st.DrawFn) -> JsonValue:
    found: JsonObject = {"type": draw(near(st.sampled_from(TYPES))), "value": draw(values)}
    if draw(st.booleans()):
        found["valueOutsideType"] = draw(st.booleans())
    if draw(st.integers(0, 9)) == 0:
        found["valueOutsideTyp"] = True
    return found


@st.composite
def expression_given(draw: st.DrawFn) -> JsonValue:
    found: JsonObject = {
        "language": draw(st.sampled_from(["cel", "cel", "cel", "CEL", "jsonata"])),
        "expression": draw(near(st.sampled_from(["x", "x + 1", "${ x }", "(" * 300, ""]))),
    }
    if draw(st.booleans()):
        found["form"] = draw(near(st.sampled_from(["expression", "manifest-string", "member"])))
    if draw(st.booleans()):
        count = draw(st.integers(0, 2))
        named = st.sampled_from(["x", "y"])
        found["variables"] = {draw(named): draw(variable()) for _ in range(count)}
    return draw(near(st.just(found)))


def _outcome(
    function: Callable[[JsonValue], JsonObject | list[JsonObject]], case: JsonValue
) -> None:
    try:
        found = function(case)
    except ValueError:
        event("refused")
        return
    event("a result")
    assert isinstance(found, list if function is checking.scopes else dict)


@settings(max_examples=EXAMPLES, suppress_health_check=[HealthCheck.too_slow])
@given(validation_given())
def test_a_validation_given_has_a_result_or_is_refused(case: JsonValue) -> None:
    _outcome(checking.validate, case)
    _outcome(checking.scopes, case)


@settings(max_examples=EXAMPLES, suppress_health_check=[HealthCheck.too_slow])
@given(expression_given())
def test_an_expression_given_has_a_result_or_is_refused(case: JsonValue) -> None:
    _outcome(checking.evaluate, case)
