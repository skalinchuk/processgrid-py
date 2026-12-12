"""Compare what an engine produced for a conformance case with what the case expects.

The rules are those of the specification's ``conformance/README.md``: equality of JSON values
("Comparing JSON values"), the three rules of a ``validation`` case and the paragraph after them,
the outcomes of an ``expression`` case, and the commands of a ``decide`` case. Every function here
is pure: it is handed the case's ``given`` and ``expect`` and the engine's output, as JSON data,
and returns a verdict. Reading cases, running the engine and writing the result are elsewhere
(``conformance_runner.py``).

The output of the engine has the shape of the ``actual`` of a failed entry of a result file: for
``validation`` an object with the reported ``diagnostics``; for ``expression`` the ``outcome`` with
the ``value`` and ``type``, or with the ``code`` of the error or a list ``diagnostics`` of the
diagnostics reported at that stage, each with its ``code``; for ``decide`` the emitted
``commands``.
"""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass
from decimal import Decimal

from processgrid.core.documents import JsonObject, JsonValue

type TypesEquivalent = Callable[[JsonValue, JsonValue], bool]
"""Tell whether two types (JSON Schemas of the type profile) are each assignable to the other."""

SEVERITIES_COUNTED = ("error", "warning")
"""The severities that rule 3 of a validation case counts; ``info`` is never a reason to fail."""


@dataclass(frozen=True)
class Verdict:
    """Whether the output matches the expectation and, when it does not, where it differs."""

    passed: bool
    message: str = ""


PASS = Verdict(passed=True)


def _fail(*problems: str) -> Verdict:
    return Verdict(passed=False, message="; ".join(problems))


def _is_number(value: JsonValue) -> bool:
    return isinstance(value, int | Decimal) and not isinstance(value, bool)


def json_equal(left: JsonValue, right: JsonValue) -> bool:
    """Tell whether two JSON values are equal as JSON data.

    Numbers are equal when they are mathematically equal (``1`` and ``1.0``), never equal to a
    boolean; strings when they are the same code points, with no normalisation; arrays item by
    item; objects member by member, whatever the order of the members.
    """
    if _is_number(left) or _is_number(right):
        return _is_number(left) and _is_number(right) and left == right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    # null, booleans and strings: equal when identical. A list or an object is never equal to a
    # value of another type, and type() tells a boolean from the others.
    return type(left) is type(right) and not isinstance(left, list | dict) and left == right


def contains(emitted: JsonValue, expected: JsonValue) -> bool:
    """Tell whether ``emitted`` contains ``expected``, as ``match: subset`` of a decide case says.

    Objects contain an object whose every member they have with a containing value; arrays of the
    same length contain an array item by item; any other values contain each other when equal.
    """
    if isinstance(expected, dict):
        return isinstance(emitted, dict) and all(
            name in emitted and contains(emitted[name], value) for name, value in expected.items()
        )
    if isinstance(expected, list):
        return (
            isinstance(emitted, list)
            and len(emitted) == len(expected)
            and all(contains(e, x) for e, x in zip(emitted, expected, strict=True))
        )
    return not isinstance(emitted, dict | list) and json_equal(emitted, expected)


def _objects(value: JsonValue) -> list[JsonObject]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _describe(diagnostic: JsonObject) -> str:
    place = f"{diagnostic.get('code')} at {diagnostic.get('pointer')!r}"
    source = diagnostic.get("source")
    severity = diagnostic.get("severity")
    return (
        place
        + (f" in {source}" if source is not None else "")
        + (f" ({severity})" if severity is not None else "")
    )


# --- validation ------------------------------------------------------------------------------


def _source(diagnostic: JsonObject, names: Collection[str]) -> str | None:
    """Return the manifest a diagnostic is about; without ``source``, the only one, if one."""
    source = diagnostic.get("source")
    if isinstance(source, str):
        return source
    return next(iter(names)) if len(names) == 1 else None


def matches(expected: JsonObject, reported: JsonObject, names: Collection[str]) -> bool:
    """Tell whether a reported diagnostic matches an expected one by rule 2 of a validation case.

    The same ``code``, ``pointer`` and ``source`` (compared as strings), the same ``severity``
    where the expected diagnostic states one, and an equal ``expected`` member where it states
    one. ``names`` are the names of the manifests and files of the case: a diagnostic without
    ``source`` is about the only one, and matches nothing when there are several.
    """
    source = _source(reported, names)
    return (
        source is not None
        and source == _source(expected, names)
        and isinstance(reported.get("code"), str)
        and reported.get("code") == expected.get("code")
        and isinstance(reported.get("pointer"), str)
        and reported.get("pointer") == expected.get("pointer")
        and ("severity" not in expected or reported.get("severity") == expected["severity"])
        and (
            "expected" not in expected
            or ("expected" in reported and json_equal(reported["expected"], expected["expected"]))
        )
    )


def compare_validation(names: Collection[str], expect: JsonObject, actual: JsonObject) -> Verdict:
    """Compare the diagnostics an engine reported with the ``expect`` of a validation case."""
    reported = _objects(actual.get("diagnostics"))
    wanted = _objects(expect.get("diagnostics"))
    problems: list[str] = []
    errors = [d for d in reported if d.get("severity") == "error"]
    if expect.get("outcome") == "valid" and errors:
        problems.append(
            "the case expects validity and an error was reported: "
            + ", ".join(_describe(d) for d in errors)
        )
    if expect.get("outcome") == "invalid" and not errors:
        problems.append("the case expects invalidity and no error was reported")
    missing = [e for e in wanted if not any(matches(e, r, names) for r in reported)]
    if missing:
        problems.append("not reported: " + ", ".join(_describe(e) for e in missing))
    if expect.get("additionalDiagnostics", "forbidden") == "forbidden":
        others = [
            r
            for r in reported
            if r.get("severity") in SEVERITIES_COUNTED
            and not any(matches(e, r, names) for e in wanted)
        ]
        if others:
            problems.append("reported and not expected: " + ", ".join(_describe(r) for r in others))
    return _fail(*problems) if problems else PASS


# --- expression ------------------------------------------------------------------------------


def _codes(actual: JsonObject) -> list[JsonValue]:
    if "code" in actual:
        return [actual["code"]]
    return [d.get("code") for d in _objects(actual.get("diagnostics"))]


def compare_expression(
    expect: JsonObject, actual: JsonObject, types_equivalent: TypesEquivalent
) -> Verdict:
    """Compare the outcome of an expression with the ``expect`` of an expression case.

    An error passes when one of the diagnostics reported at the expected stage has the expected
    code; a value when its type is equivalent and the value equal; an absent value when its type
    is equivalent and there is no value.
    """
    outcome = expect.get("outcome")
    if actual.get("outcome") != outcome:
        return _fail(f"the outcome is {actual.get('outcome')!r}, the case expects {outcome!r}")
    if outcome in ("type-error", "evaluation-error"):
        codes = _codes(actual)
        if not any(isinstance(c, str) and c == expect.get("code") for c in codes):
            return _fail(f"no diagnostic with the code {expect.get('code')!r}, only {codes!r}")
        return PASS
    problems: list[str] = []
    if "type" not in actual or not types_equivalent(actual["type"], expect.get("type")):
        problems.append(
            f"the type {actual.get('type')!r} is not equivalent to {expect.get('type')!r}"
        )
    if outcome == "value" and (
        "value" not in actual or not json_equal(actual["value"], expect.get("value"))
    ):
        problems.append(f"the value {actual.get('value')!r} is not {expect.get('value')!r}")
    if outcome == "absent" and "value" in actual:
        problems.append(f"the value {actual['value']!r} is present, the case expects none")
    return _fail(*problems) if problems else PASS


# --- decide ----------------------------------------------------------------------------------


def _pairing(
    emitted: Sequence[JsonValue],
    expected: Sequence[JsonValue],
    match: Callable[[JsonValue, JsonValue], bool],
) -> bool:
    """Tell whether every emitted command pairs with exactly one expected command that it matches.

    A maximum bipartite matching by augmenting paths: trying the commands in order is not enough
    when one emitted command matches several expected ones.
    """
    fits = [[j for j, x in enumerate(expected) if match(e, x)] for e in emitted]
    paired: dict[int, int] = {}

    def assign(i: int, seen: set[int]) -> bool:
        for j in fits[i]:
            if j not in seen:
                seen.add(j)
                if j not in paired or assign(paired[j], seen):
                    paired[j] = i
                    return True
        return False

    return all(assign(i, set()) for i in range(len(emitted)))


def compare_decide(expect: JsonObject, actual: JsonObject) -> Verdict:
    """Compare the emitted commands with the ``expect`` of a decide case."""
    expected = expect.get("commands")
    emitted = actual.get("commands")
    if not isinstance(expected, list) or not isinstance(emitted, list):
        return _fail("the commands are not a list")
    if len(emitted) != len(expected):
        return _fail(f"{len(emitted)} command(s) emitted, the case expects {len(expected)}")
    match = contains if expect.get("match", "exact") == "subset" else json_equal
    if expect.get("order") == "ordered":
        for position, (e, x) in enumerate(zip(emitted, expected, strict=True)):
            if not match(e, x):
                return _fail(f"the command at position {position} does not match")
        return PASS
    if not _pairing(emitted, expected, match):
        return _fail("no pairing of the emitted commands with the expected ones matches")
    return PASS


# --- any case --------------------------------------------------------------------------------


def manifest_names(given: JsonObject) -> list[str]:
    """Return the names of the manifests and files of a case, which ``source`` may name."""
    names: list[str] = []
    for member in ("manifests", "files"):
        documents = given.get(member)
        if isinstance(documents, dict):
            names += documents
    return names


def compare(
    case_type: str,
    given: JsonObject,
    expect: JsonObject,
    actual: JsonObject,
    types_equivalent: TypesEquivalent = json_equal,
) -> Verdict:
    """Compare the engine's output for a case of ``case_type`` with the case's ``expect``.

    ``types_equivalent`` decides the equivalence of two types for an expression case. Its
    default, equality as JSON data, is sound but incomplete: equal types are equivalent, but two
    equivalent types written differently are not recognised, so it can fail a case that should
    pass and never passes one that should fail.
    """
    if case_type == "validation":
        return compare_validation(manifest_names(given), expect, actual)
    if case_type == "expression":
        return compare_expression(expect, actual, types_equivalent)
    if case_type == "decide":
        return compare_decide(expect, actual)
    raise ValueError(f"unknown case type {case_type!r}")
