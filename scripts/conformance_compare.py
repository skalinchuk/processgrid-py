"""Compare what an engine produced for a conformance case with what the case expects.

The rules are those of the specification's ``conformance/README.md``: equality of JSON values
("Comparing JSON values"), the three rules of a ``validation`` case and the paragraph after them,
the outcomes of an ``expression`` case, with the equivalence of two types it defines, the
commands of a ``decide`` case, and the score record, the verdicts, the gate result and the drift
events of an ``eval`` case. Every function here
is pure: it is handed the case's ``given`` and ``expect`` and the engine's output, as JSON data,
and returns a verdict. Reading cases, running the engine and writing the result are elsewhere
(``conformance_runner.py``).

The output of the engine has the shape of the ``actual`` of a failed entry of a result file: for
``validation`` an object with the ``outcome`` and the reported ``diagnostics``, each a diagnostic
valid under the specification's ``schemas/common/diagnostic.schema.json``; for ``expression`` the
``outcome`` with the ``value`` and ``type``, or with the ``code`` of the error or a list
``diagnostics`` of the diagnostics reported at that stage, each with its ``code``; for ``decide``
the emitted ``commands``, each an object with a non-empty ``type``; for ``eval`` the ``passed``
of the run of the suite and, when it has a score record, its ``metrics`` and the other members of
the ``record``, with the ``verdict``, ``windows``, ``gate`` and ``breaches`` it decided and the
``observations`` it passed to the metrics when the case gives histories. The output is checked
against that shape first: an output of another shape is never a pass. It fails, because the
engine ran and produced something other than what the case expects; the result format keeps
``error`` for a case that gave no output to compare.
"""

import functools
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from fractions import Fraction
from typing import cast

from jsonschema import Draft202012Validator

from conformance_schema import schema_errors, schema_validator
from processgrid import _spec
from processgrid.core.documents import JsonObject, JsonValue
from processgrid.core.schema.assignability import assignable
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.types import NoSchemaError, Type
from processgrid.core.schema.verdict import Assignable
from processgrid.core.validator.instants import instant

type Data = bool | int | float | Decimal | str | Sequence[Data] | Mapping[str, Data] | None
"""JSON data as an engine may give it: exact numbers, or floats from a parser that is not exact."""

type TypeComparison = Callable[[JsonValue, JsonValue], list[str]]
"""Return every reason why a reported type is not equivalent to an expected one; none if it is."""

type DiagnosticCheck = Callable[[JsonValue], list[str]]
"""Return every way a reported diagnostic breaks the diagnostic schema; none when it is valid."""

DIAGNOSTIC_SCHEMA = "schemas/common/diagnostic.schema.json"
"""The schema of a diagnostic, by its path from the root of the specification."""

PROFILE_SCHEMA = "profiles/json-schema-profile.schema.json"
"""The meta-schema of the type profile, by its path from the root of the specification."""

VALIDATION_OUTCOMES = ("valid", "invalid")
EXPRESSION_OUTCOMES = ("value", "absent", "type-error", "evaluation-error")
VERDICTS = ("promote", "abort", "wait")
"""The verdicts of the analysis of a window of a canary."""

SEVERITIES_COUNTED = ("error", "warning")
"""The severities that rule 3 of a validation case counts; ``info`` is never a reason to fail."""


@dataclass(frozen=True)
class Verdict:
    """Whether the output matches the expectation and, when it does not, where it differs."""

    passed: bool
    message: str = ""


PASS = Verdict(passed=True)


def _fail(*problems: str) -> Verdict:
    return Verdict(passed=False, message="; ".join(problem for problem in problems if problem))


def _exact_number(value: Data) -> Decimal | None:
    """Return the exact value of a finite number, a float included; ``None`` for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float | Decimal):
        return None
    number = Decimal(value)
    return number if number.is_finite() else None


def _is_numeric(value: Data) -> bool:
    return isinstance(value, int | float | Decimal) and not isinstance(value, bool)


def json_equal(left: Data, right: Data) -> bool:
    """Tell whether two JSON values are equal as JSON data.

    Numbers are equal when they are mathematically equal (``1`` and ``1.0``), never equal to a
    boolean; a float stands for its exact binary value, so the float ``0.1`` is not ``0.1``. NaN
    and infinity are not JSON numbers and equal nothing, themselves included. Strings are equal
    when they are the same code points, with no normalisation; arrays item by item; objects
    member by member, whatever the order of the members.
    """
    if _is_numeric(left) or _is_numeric(right):
        exact_left, exact_right = _exact_number(left), _exact_number(right)
        return exact_left is not None and exact_left == exact_right
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            json_equal(a, b) for a, b in zip(left, right, strict=True)
        )
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(json_equal(left[k], right[k]) for k in left)
    # null, booleans and strings: equal when identical. A list or an object is never equal to a
    # value of another type, and type() tells a boolean from the others.
    return (
        (left is None or isinstance(left, bool | str))
        and type(left) is type(right)
        and (left == right)
    )


def json_problems(value: object, where: str = "$") -> list[str]:
    """Return every place where ``value`` is not JSON data: NaN, infinity, or what JSON lacks."""
    if value is None or isinstance(value, bool | str | int):
        return []
    if isinstance(value, float | Decimal):
        return (
            [] if _exact_number(value) is not None else [f"{where}: {value!r} is not a JSON number"]
        )
    if isinstance(value, list):
        # isinstance gives a list or a dict no type of item: each is checked as any object.
        items = cast("list[object]", value)
        return [p for i, item in enumerate(items) for p in json_problems(item, f"{where}[{i}]")]
    if isinstance(value, dict):
        members = cast("dict[object, object]", value)
        problems: list[str] = []
        for name, item in members.items():
            if not isinstance(name, str):
                problems.append(f"{where}: the member name {name!r} is not a string")
            else:
                problems += json_problems(item, f"{where}.{name}")
        return problems
    return [f"{where}: {value!r} is not JSON data"]


def exact(value: Data) -> JsonValue:
    """Return JSON data with every float as the ``Decimal`` of its exact value.

    Raise ValueError when ``value`` is not JSON data (``json_problems``).
    """
    problems = json_problems(value)
    if problems:
        raise ValueError(problems[0])
    return _exact(value)


def _exact(value: Data) -> JsonValue:
    if isinstance(value, float):
        return Decimal(value)
    if value is None or isinstance(value, bool | int | str | Decimal):
        return value
    if isinstance(value, list):
        return [_exact(item) for item in value]
    if isinstance(value, dict):
        return {name: _exact(item) for name, item in value.items()}
    raise ValueError(f"{value!r} is not JSON data")  # pragma: no cover - json_problems names it


def contains(emitted: Data, expected: Data) -> bool:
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
    expect: JsonObject, actual: JsonObject, compare_types: TypeComparison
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
    if "type" not in actual:
        problems.append(f"there is no type, the case expects {expect.get('type')!r}")
    else:
        unlike = compare_types(actual["type"], expect.get("type"))
        if unlike:
            problems.append(
                f"the type {actual['type']!r} is not equivalent to {expect.get('type')!r}: "
                + "; ".join(unlike)
            )
    if outcome == "value" and (
        "value" not in actual or not json_equal(actual["value"], expect.get("value"))
    ):
        problems.append(f"the value {actual.get('value')!r} is not {expect.get('value')!r}")
    if outcome == "absent" and "value" in actual:
        problems.append(f"the value {actual['value']!r} is present, the case expects none")
    return _fail(*problems) if problems else PASS


def _profile_validator() -> Draft202012Validator:
    """Return the validator of the profile's meta-schema vendored from the pinned specification.

    Under ``_spec.candidate``, that of the candidate release; each is made once.
    """
    return _release_profile_validator(_spec.current())


@functools.cache
def _release_profile_validator(release: _spec.Release | None) -> Draft202012Validator:
    del release  # the key of the cache: ``_spec.read`` reads the release that is current
    schema = _spec.read(PROFILE_SCHEMA)
    if not isinstance(schema, dict):  # pragma: no cover - the vendored data is checked
        raise TypeError(f"{PROFILE_SCHEMA} is not an object")
    return schema_validator(schema)


def profile_problems(schema: JsonValue) -> list[str]:
    """Return every way ``schema`` is not a schema of the type profile; none when it is one.

    A schema is in the profile when it passes the profile's meta-schema and the rules the profile
    checks by code (``check_profile``); the second are looked at only once the first holds, as
    they assume it.
    """
    errors = schema_errors(_profile_validator(), schema)
    if errors:
        return [f"the meta-schema of the profile rejects it: {error}" for error in errors]
    return [f"{d.code} at {d.pointer!r}: {d.message}" for d in check_profile(Type(schema))]


def _assignable(source: JsonValue, target: JsonValue) -> str | None:
    """Return why ``source`` is not assignable to ``target``, or None when it is."""
    try:
        verdict = assignable(Type(source), Type(target))
    except NoSchemaError as error:
        return f"a reference cannot be followed: {error}"
    return None if isinstance(verdict, Assignable) else verdict.reason


def type_problems(actual: JsonValue, expected: JsonValue) -> list[str]:
    """Return every reason why the reported type ``actual`` is not equivalent to ``expected``.

    The case format's equivalence: each type is assignable to the other under the type profile
    ("Expression" of ``conformance/README.md``). Assignability is defined for profile schemas
    only, so each type must first be one: a reported type outside the profile is never
    equivalent, whatever it is written like, and an expected type outside it is a defect of the
    case. There is no shortcut by equality as JSON: the profile's algorithm is conservative, and
    a schema it does not find assignable to itself is not equivalent to itself.
    """
    problems = [f"the type is not a profile schema: {p}" for p in profile_problems(actual)]
    problems += [
        f"the expected type is not a profile schema: {p}" for p in profile_problems(expected)
    ]
    return problems or assignability_problems(actual, expected)


def assignability_problems(actual: JsonValue, expected: JsonValue) -> list[str]:
    """Return why ``actual`` and ``expected`` are not each assignable to the other; none if so.

    This is the second half of ``type_problems`` alone, which assumes both are profile schemas.
    """
    problems: list[str] = []
    there = _assignable(actual, expected)
    if there is not None:
        problems.append(f"the type is not assignable to the expected type: {there}")
    back = _assignable(expected, actual)
    if back is not None:
        problems.append(f"the expected type is not assignable to the type: {back}")
    return problems


def types_equivalent(actual: JsonValue, expected: JsonValue) -> bool:
    """Tell whether two types are equivalent as the case format defines it (``type_problems``)."""
    return not type_problems(actual, expected)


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


# --- eval ------------------------------------------------------------------------------------


def _instant(text: JsonValue) -> Fraction | None:
    """Return the instant of a timestamp of a case, or ``None`` when it is not one."""
    if not isinstance(text, str):
        return None
    try:
        return instant(text)
    except ValueError:
        return None


def same_instant(left: JsonValue, right: JsonValue) -> bool:
    """Tell whether two timestamps are the same instant, as an eval case compares bounds."""
    first = _instant(left)
    return first is not None and first == _instant(right)


def _window_problems(where: str, actual: JsonValue, expected: JsonValue) -> list[str]:
    """Return how the bounds ``start`` and ``end`` of ``actual`` differ from ``expected``."""
    got, want = _members(actual), _members(expected)
    return [
        f"{where} {bound} is {got.get(bound)!r}, the case expects {want.get(bound)!r}"
        for bound in ("start", "end")
        if not same_instant(got.get(bound), want.get(bound))
    ]


def _members(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _windows_problems(actual: JsonValue, expected: JsonValue) -> list[str]:
    """Return how the analysed windows of a canary history differ from the expected ones."""
    got, want = _objects(actual), _objects(expected)
    if len(got) != len(want):
        return [f"{len(got)} window(s) analysed, the case expects {len(want)}"]
    problems: list[str] = []
    for index, (window, wanted) in enumerate(zip(got, want, strict=True)):
        where = f"window {index}"
        problems += _window_problems(where, window.get("window"), wanted.get("window"))
        for member in ("runs", "verdict"):
            if not json_equal(window.get(member), wanted.get(member)):
                problems.append(
                    f"{where} {member} is {window.get(member)!r}, the case expects"
                    f" {wanted.get(member)!r}"
                )
    return problems


def _breaches_problems(actual: JsonValue, expected: JsonValue) -> list[str]:
    """Return how the recorded events ``drift.breached`` differ from the expected ones."""
    got, want = _objects(actual), _objects(expected)
    if len(got) != len(want):
        return [f"{len(got)} breach(es) recorded, the case expects {len(want)}"]
    problems: list[str] = []
    for index, (breach, wanted) in enumerate(zip(got, want, strict=True)):
        where = f"breach {index}"
        problems += _window_problems(where, breach.get("window"), wanted.get("window"))
        for member in ("source", "runs", "metrics", "measures"):
            if not json_equal(breach.get(member), wanted.get(member)):
                problems.append(
                    f"{where} {member} is {breach.get(member)!r}, the case expects"
                    f" {wanted.get(member)!r}"
                )
        if "baseline" in breach or "baseline" in wanted:
            baseline, wanted_baseline = (
                _members(breach.get("baseline")),
                _members(wanted.get("baseline")),
            )
            problems += _window_problems(f"{where} baseline", baseline, wanted_baseline)
            if not json_equal(baseline.get("runs"), wanted_baseline.get("runs")):
                problems.append(f"{where} baseline runs differ")
    return problems


def _result_list_problems(member: str, actual: JsonObject) -> list[str]:
    """Return how the result list ``member`` of ``actual`` falls short of a list of objects.

    A case that expects the list, empty or not, needs it in the output: an absent list, or an
    item that is no object, is never read as nothing analysed or recorded.
    """
    if member not in actual:
        return [f"there are no {member}, the case expects a list"]
    items = actual[member]
    if not isinstance(items, list):
        return [f"the {member} are not a list"]
    return [
        f"item {index} of the {member} is not an object"
        for index, item in enumerate(items)
        if not isinstance(item, dict)
    ]


def _observation_problems(given: JsonObject, actual: JsonObject) -> list[str]:
    """Return the records whose history gives another observation than ``observations`` does."""
    histories = _members(given.get("histories"))
    observations = _members(given.get("observations"))
    passed = _members(actual.get("observations"))
    return [
        f"the observation of {record} passed to the metrics is {passed.get(record)!r}, not the"
        f" one the case gives"
        for record in histories
        if record not in passed or not json_equal(passed[record], observations.get(record))
    ]


def compare_eval(given: JsonObject, expect: JsonObject, actual: JsonObject) -> Verdict:
    """Compare what the host made of the run of a suite with the ``expect`` of an eval case.

    Without ``expect.metrics`` the run of the suite fails and has no score record. Otherwise its
    ``passed`` and ``metrics`` are equal to the expected ones and each member of ``expect.record``
    to the member of the score record; the verdict of a canary window, the analysed windows of a
    canary history, the stored result of a gate and the recorded drift events are compared
    whenever the case expects them, bounds of windows as instants.
    """
    problems: list[str] = []
    if not json_equal(actual.get("passed"), expect.get("passed")):
        problems.append(
            f"passed is {actual.get('passed')!r}, the case expects {expect['passed']!r}"
        )
    if "metrics" not in expect:
        if "metrics" in actual or "record" in actual:
            problems.append("the run of the suite has a score record, the case expects none")
    elif "metrics" not in actual:
        problems.append("the run of the suite has no score record, the case expects one")
    else:
        if not json_equal(actual["metrics"], expect["metrics"]):
            problems.append(f"the metrics are {actual['metrics']!r}")
        record = _members(actual.get("record"))
        for member, value in _members(expect.get("record")).items():
            if member not in record or not json_equal(record[member], value):
                problems.append(f"the {member} of the score record is {record.get(member)!r}")
    for member in ("verdict", "gate"):
        if member in expect and not json_equal(actual.get(member), expect[member]):
            problems.append(
                f"the {member} is {actual.get(member)!r}, the case expects {expect[member]!r}"
            )
    for member, compare_items in (("windows", _windows_problems), ("breaches", _breaches_problems)):
        if member not in expect:
            continue
        malformed = _result_list_problems(member, actual)
        problems += malformed or compare_items(actual[member], expect[member])
    problems += _observation_problems(given, actual)
    return _fail(*problems) if problems else PASS


# --- the shape of the output ----------------------------------------------------------------


def diagnostic_check(schema: JsonObject) -> DiagnosticCheck:
    """Return the check of a reported diagnostic against ``schema``, the diagnostic schema."""
    validator = schema_validator(schema)
    return lambda diagnostic: schema_errors(validator, diagnostic)


@functools.cache
def vendored_diagnostic_check() -> DiagnosticCheck:
    """Return the check against the diagnostic schema vendored from the pinned specification."""
    schema = _spec.read(DIAGNOSTIC_SCHEMA)
    if not isinstance(schema, dict):  # pragma: no cover - the vendored data is checked
        raise TypeError(f"{DIAGNOSTIC_SCHEMA} is not an object")
    return diagnostic_check(schema)


def _validation_shape(actual: JsonObject, diagnostic: DiagnosticCheck) -> list[str]:
    problems: list[str] = []
    if actual.get("outcome") not in VALIDATION_OUTCOMES:
        problems.append(f"the outcome {actual.get('outcome')!r} is not 'valid' or 'invalid'")
    reported = actual.get("diagnostics")
    if not isinstance(reported, list):
        return [*problems, "the diagnostics are not a list"]
    for index, item in enumerate(reported):
        problems += [f"diagnostic {index}: {problem}" for problem in diagnostic(item)]
    return problems


def _expression_shape(actual: JsonObject) -> list[str]:
    outcome = actual.get("outcome")
    if outcome not in EXPRESSION_OUTCOMES:
        return [f"the outcome {outcome!r} is not one of {', '.join(EXPRESSION_OUTCOMES)}"]
    problems: list[str] = []
    if outcome in ("value", "absent"):
        if not isinstance(actual.get("type"), dict | bool):
            problems.append("the type is not a schema")
        if outcome == "value" and "value" not in actual:
            problems.append("there is no value")
        return problems
    if "code" not in actual and "diagnostics" not in actual:
        return ["the error has neither a code nor a list of diagnostics"]
    if "code" in actual and not isinstance(actual["code"], str):
        problems.append(f"the code {actual['code']!r} is not a string")
    if "diagnostics" in actual:
        reported = actual["diagnostics"]
        if not isinstance(reported, list):
            return [*problems, "the diagnostics are not a list"]
        for index, item in enumerate(reported):
            if not isinstance(item, dict):
                problems.append(f"diagnostic {index} is not an object")
            elif not isinstance(item.get("code"), str):
                problems.append(f"diagnostic {index} has no code")
    return problems


def _decide_shape(actual: JsonObject) -> list[str]:
    emitted = actual.get("commands")
    if not isinstance(emitted, list):
        return ["the commands are not a list"]
    problems: list[str] = []
    for index, command in enumerate(emitted):
        if not isinstance(command, dict):
            problems.append(f"command {index} is not an object")
        elif not isinstance(command.get("type"), str) or not command["type"]:
            problems.append(f"command {index} has no type")
    return problems


EVAL_LISTS = ("windows", "breaches")
EVAL_OBJECTS = ("metrics", "record", "gate", "observations")


def _eval_shape(actual: JsonObject) -> list[str]:
    problems: list[str] = []
    if not isinstance(actual.get("passed"), bool):
        problems.append("passed is not a boolean")
    if ("metrics" in actual) != ("record" in actual):
        problems.append("a score record has both metrics and its other members, or neither")
    problems += [
        f"{m} is not an object"
        for m in EVAL_OBJECTS
        if m in actual and not isinstance(actual[m], dict)
    ]
    problems += [
        f"{m} is not a list" for m in EVAL_LISTS if m in actual and not isinstance(actual[m], list)
    ]
    if "verdict" in actual and actual["verdict"] not in VERDICTS:
        problems.append(f"the verdict {actual['verdict']!r} is not one of {', '.join(VERDICTS)}")
    return problems


def output_problems(
    case_type: str, actual: JsonObject, diagnostic: DiagnosticCheck | None = None
) -> list[str]:
    """Return every way the engine's output for a case of ``case_type`` departs from its shape.

    ``diagnostic`` checks a reported diagnostic of a validation case; by default against the
    diagnostic schema vendored from the pinned specification.
    """
    if case_type == "validation":
        return _validation_shape(actual, diagnostic or vendored_diagnostic_check())
    if case_type == "expression":
        return _expression_shape(actual)
    if case_type == "eval":
        return _eval_shape(actual)
    return _decide_shape(actual)


# --- any case --------------------------------------------------------------------------------


def manifest_names(given: JsonObject) -> list[str]:
    """Return the names of the manifests and files of a case, which ``source`` may name."""
    names: list[str] = []
    for member in ("manifests", "files"):
        documents = given.get(member)
        if isinstance(documents, dict):
            names += documents
    return names


@dataclass(frozen=True)
class Checks:
    """What a comparison is handed beyond the case and the output.

    ``compare_types`` compares the type an engine reports for an expression case with the
    expected one; by default by the equivalence the case format defines (``type_problems``).
    ``diagnostic`` checks a reported diagnostic of a
    validation case, as for ``output_problems``.
    """

    compare_types: TypeComparison = type_problems
    diagnostic: DiagnosticCheck | None = None


def compare(
    case_type: str,
    given: JsonObject,
    expect: JsonObject,
    actual: JsonObject,
    checks: Checks | None = None,
) -> Verdict:
    """Compare the engine's output for a case of ``case_type`` with the case's ``expect``.

    An output that is not of the shape of its case type fails, whatever the rules say of it; the
    message names what is malformed, then what the rules find. ``checks`` default to those of
    ``Checks()``.
    """
    checks = checks or Checks()
    if case_type == "validation":
        verdict = compare_validation(manifest_names(given), expect, actual)
    elif case_type == "expression":
        verdict = compare_expression(expect, actual, checks.compare_types)
    elif case_type == "decide":
        verdict = compare_decide(expect, actual)
    elif case_type == "eval":
        verdict = compare_eval(given, expect, actual)
    else:
        raise ValueError(f"unknown case type {case_type!r}")
    malformed = json_problems(actual) + output_problems(case_type, actual, checks.diagnostic)
    if not malformed:
        return verdict
    return _fail("the output is malformed: " + "; ".join(malformed), verdict.message)
