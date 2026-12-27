"""Run the conformance suite of an unpacked specification release and write the result.

Usage::

    conformance_runner.py SPEC_DIR RESULT_FILE [--spec-version VERSION [--candidate]]

``SPEC_DIR`` is the release unpacked by ``conformance/check.sh fetch``. Every case under
``conformance/cases/<type>/`` is read by the engine's YAML reader, validated against the
specification's ``conformance/case.schema.json`` and handed to the handler of its type; the
handler's output is compared with the case's expectation by ``conformance_compare``, which checks
its shape first, each reported diagnostic against the release's
``schemas/common/diagnostic.schema.json``. A case that
cannot be read or validated is an ``error`` entry, never dropped. The result, one entry for every
case, is validated against ``conformance/result.schema.json`` before it is written to
``RESULT_FILE``; ``--spec-version`` defaults to the version pinned in
``conformance/spec-release.txt``.

Before the suite, the self-tests of the case format (``conformance/selftest/``) check the runner's
own reading of the format: each passes when a stub engine returns what it expects and fails with
each seeded wrong output, each of which changes one thing that the self-test states. They are
never counted in the result.

The handlers are what the engine implements so far, and a handler awards a pass only when it has
established the whole verdict.

Validation and expression cases are handed to the public API of the engine that tools use for
the same purpose (``processgrid.checking``), so the suite checks that API too.

An expression case in the language ``cel`` is type-checked against the types of its variables and,
when the checker accepts it, evaluated with their values. The type the checker gives a value is
compared with ``expect.type`` as the case format defines (``conformance_compare.type_problems``):
it must be a schema of the type profile, and each type must be assignable to the other.

A validation case is run through the engine's static validator
(``processgrid.checking.validate``) with every context it gives, and its verdict is what the
validator reports; a rule the validator does not implement yet reports nothing, so a case passes or
fails on its merits. The count of the codes of static validation that are implemented and pending
is printed before the suite.

A decide case is run through the interpreter (``processgrid.core.interpreter.decide``), which is
given the manifests with the packages the case says hold them. A case that needs a step kind the
interpreter does not have yet is skipped, and the reason names the kind. A case whose manifests the
interpreter refuses because static validation rejects them is an ``error`` with the diagnostic as
its message: the format asks for valid manifests, and no decision is defined for others. Every other
case passes or fails on its merits.

An eval case is run by ``conformance_eval``: the host side resolves the suite, its metrics and
the environment among the case's manifests and hands the core's evaluation
(``processgrid.core.evaluation``) the data the case gives; its output is the score record, the
gate result and the drift events, in the shape of the case's ``expect``.

An http case is skipped with the reason "router not available": the engine has no host that
answers the control API. The self-tests of http cases are not run, nor the independent
expectations in a directory inside the self-tests of a type, which are not self-tests of the format.

With ``--candidate``, ``SPEC_DIR`` is a release later than the pinned one, ``--spec-version`` its
version: every file of the specification that the engine reads is taken from it, as
``scripts/vendor_spec.py`` would select it, never from the vendored data. The counts of each
outcome per case type and every skipped case are printed, and the run fails when a case failed or
ended in an error. ``conformance/check.sh candidate`` checks the archive's digest and calls it.
"""

import argparse
import json
import sys
from collections import Counter
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from importlib import metadata
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012, Schema, SchemaRegistry

import conformance_eval
import vendor_spec
from conformance_compare import (
    DIAGNOSTIC_SCHEMA,
    Checks,
    DiagnosticCheck,
    assignability_problems,
    compare,
    diagnostic_check,
    exact,
    json_equal,
    json_problems,
    manifest_names,
)
from conformance_schema import plain, schema_errors, schema_validator
from processgrid import _spec, checking
from processgrid.core.documents import JsonObject, JsonValue, Parsed, Syntax, read_document
from processgrid.core.interpreter import (
    Manifests,
    PinnedManifest,
    Unbuilt,
    command_json,
    decide,
    read_history,
)
from processgrid.core.schema.validation import SchemaSet
from processgrid.core.validator import Catalogue, discover
from processgrid.core.validator.versions import Version

ROOT = Path(__file__).resolve().parent.parent
PIN = ROOT / "conformance" / "spec-release.txt"
ENGINE = "processgrid"
CASE_TYPES = ("validation", "expression", "decide")
LANGUAGE = "cel"
CASE_SUFFIX = ".yaml"
CASE_SCHEMA = "case.schema.json"
CODES = "schemas/common/diagnostic-codes.json"
STUB_MESSAGE = "Reported by the stub engine."


class CaseError(Exception):
    """A case cannot be run: it cannot be read, or the case format rejects it."""


class RunnerError(Exception):
    """The run cannot produce a valid result; the message says why."""


@dataclass(frozen=True)
class Case:
    """A case that the case format accepts."""

    id: str
    type: str
    given: JsonObject
    expect: JsonObject
    rules: tuple[str, ...] = ()


@dataclass(frozen=True)
class Output:
    """What the engine produced for a case, in the shape of the case's ``expect``."""

    actual: JsonObject


@dataclass(frozen=True)
class Skip:
    """The case was not run, and why."""

    reason: str


type Handled = Output | Skip
type Handler = Callable[[Case], Handled]
type Engine = Callable[[Case], JsonObject]


@dataclass(frozen=True)
class Entry:
    """The entry of one case in the result."""

    id: str
    outcome: str
    detail: JsonObject = field(default_factory=dict[str, JsonValue])

    def to_json(self) -> JsonObject:
        """Return the entry in the result format."""
        return {"id": self.id, "outcome": self.outcome, **self.detail}


# --- JSON data -------------------------------------------------------------------------------


def as_object(value: JsonValue, what: str) -> JsonObject:
    """Return ``value`` as an object; raise CaseError naming ``what`` otherwise."""
    if not isinstance(value, dict):
        raise CaseError(f"{what} is not an object")
    return value


def dump_json(value: JsonValue) -> str:
    """Write JSON data as JSON text; a number keeps its exact value."""
    if isinstance(value, dict):
        members = (f"{dump_json(name)}: {dump_json(item)}" for name, item in value.items())
        return "{" + ", ".join(members) + "}"
    if isinstance(value, list):
        return "[" + ", ".join(dump_json(item) for item in value) + "]"
    if isinstance(value, Decimal):
        return str(value)
    # null, booleans, integers and strings, as JSON writes them.
    return json.dumps(value, ensure_ascii=False)


# --- the case format -------------------------------------------------------------------------


def schema_registry(spec: Path) -> SchemaRegistry:
    """Return every schema of the specification by its ``$id``; nothing is ever retrieved."""
    resources: list[tuple[str, Resource[Schema]]] = []
    for path in sorted(spec.rglob("*.schema.json")):
        schema = plain(read_json_file(path), schema=True)
        if isinstance(schema, dict) and isinstance(schema.get("$id"), str):
            resource = DRAFT202012.create_resource(schema)
            resources.append((str(schema["$id"]), resource))
    return Registry[Schema]().with_resources(resources)


def read_json_file(path: Path) -> JsonValue:
    """Read a JSON or YAML file by the engine's reader; raise CaseError when it cannot."""
    try:
        data = path.read_bytes()
    except OSError as error:
        raise CaseError(f"cannot read {path.name}: {error}") from error
    syntax: Syntax = "json" if path.suffix == ".json" else "yaml"
    reading = read_document(data, syntax, source=path.name)
    if not isinstance(reading, Parsed):
        causes = "; ".join(f"{d.code} at {d.pointer!r}: {d.message}" for d in reading.diagnostics)
        raise CaseError(f"cannot read {path.name}: {causes}")
    return reading.value


def load_case(path: Path, case_type: str, validator: Draft202012Validator) -> Case:
    """Read and validate the case at ``path``, which lies under ``cases/<case_type>/``."""
    data = as_object(read_json_file(path), "the case")
    problems = schema_errors(validator, data)
    if problems:
        raise CaseError("the case format rejects the case: " + "; ".join(problems[:5]))
    case = Case(
        id=str(data["id"]),
        type=str(data["type"]),
        given=as_object(data["given"], "given"),
        expect=as_object(data["expect"], "expect"),
        rules=tuple(str(rule) for rule in _list(data.get("rules"))),
    )
    if case.type != case_type or case.id != path.stem:
        raise CaseError(f"the case {case.id} of type {case.type} lies at {case_type}/{path.name}")
    return case


def _list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


# --- handlers --------------------------------------------------------------------------------


def expression(case: Case) -> Handled:
    """Check the expression of ``case`` against the types of its variables, then evaluate it."""
    language = case.given.get("language")
    if language != LANGUAGE:
        return Skip(f"the expression language {language!r} is not implemented")
    try:
        return Output(checking.evaluate(case.given))
    except ValueError as problem:
        raise CaseError(str(problem)) from problem


def validation(case: Case) -> Handled:
    """Validate the manifests and files of ``case`` with the engine's validator."""
    try:
        return Output(checking.validate(case.given))
    except ValueError as problem:
        raise CaseError(str(problem)) from problem


def _pinned(given: JsonObject, history: Sequence[JsonObject]) -> list[PinnedManifest]:
    """Return the manifests of a decide case, each with the package that holds it.

    Without ``packages``, one package holds them all: that of the process of ``run.started``.
    """
    manifests = as_object(given["manifests"], "given.manifests")
    started = as_object(history[0].get("process"), "the process of run.started")
    alone: JsonObject = {str(started.get("package")): list[JsonValue](manifests)}
    return [
        PinnedManifest(package, as_object(manifests[str(name)], f"the manifest {name}"))
        for package, names in as_object(given.get("packages", alone), "given.packages").items()
        for name in _list(names)
    ]


def decision_handler(schemas: SchemaSet) -> Handler:
    """Return the handler of decide cases: the interpreter decides on the case's history."""

    def decision(case: Case) -> Handled:
        history = [as_object(event, "an event") for event in _list(case.given["history"])]
        # Without a run there is nothing that a manifest could be pinned for.
        pinned = _pinned(case.given, history) if history else []
        found = decide(Manifests(pinned, schemas), read_history(history))
        if isinstance(found, Unbuilt):
            return Skip(found.describe())
        return Output({"commands": [command_json(command) for command in found]})

    return decision


ROUTER_MISSING = "router not available"
"""Why every http case is skipped: the engine has no host that answers the control API."""


def http(case: Case) -> Handled:
    """Skip an http case: the engine has no router of the control API to send its requests to."""
    del case  # every http case is skipped alike
    return Skip(ROUTER_MISSING)


def engine_handlers(schemas: SchemaSet) -> dict[str, Handler]:
    """Return the engine's handler of every case type; ``schemas`` as for ``validation_handler``."""
    return {
        "validation": validation,
        "expression": expression,
        "decide": decision_handler(schemas),
        "eval": evaluation_handler(schemas),
        "http": http,
    }


def evaluation_handler(schemas: SchemaSet) -> Handler:
    """Return the handler of eval cases: the host runs the suite on the case's data."""

    def evaluation(case: Case) -> Handled:
        try:
            return Output(conformance_eval.run_case(case.given, schemas))
        except conformance_eval.EvalError as problem:
            raise CaseError(str(problem)) from problem

    return evaluation


def case_format(engine: Engine) -> Handler:
    """Return a handler that hands every case to ``engine`` and reports its output."""

    def handler(case: Case) -> Handled:
        return Output(engine(case))

    return handler


def stub_engine(case: Case) -> JsonObject:
    """Return exactly what the case expects, in the shape of an engine's output.

    An expected diagnostic without a severity is reported as an error when the case expects
    invalidity and as a warning when it expects validity; each reported diagnostic has a message,
    which the diagnostic schema requires and the comparison ignores.
    """
    expect = case.expect
    if case.type == "validation":
        unstated = "error" if expect.get("outcome") == "invalid" else "warning"
        diagnostics: list[JsonValue] = [
            {
                "severity": unstated,
                "message": STUB_MESSAGE,
                **as_object(item, "an expected diagnostic"),
            }
            for item in _list(expect.get("diagnostics"))
        ]
        return {"outcome": expect.get("outcome"), "diagnostics": diagnostics}
    if case.type == "decide":
        return {"commands": expect.get("commands")}
    if case.type == "eval" and "histories" in case.given:
        return {**expect, "observations": case.given.get("observations")}
    return dict(expect)


type Seed = tuple[str, JsonObject]
"""A seeded wrong output, with what is wrong in it."""


def seeded_wrong_outputs(case: Case) -> list[Seed]:
    """Return the stub's output with each seeded fault that the case must catch, one at a time.

    Each fault changes exactly one thing that the case's expectation states, so that a comparison
    that ignores that one thing passes it: for every expected diagnostic, its absence and each of
    its stated members changed (``code``, ``pointer``, ``source``, ``severity``, ``expected``) or,
    for ``expected``, left out; for an expression, the outcome, the code, the type and the value;
    for a decision, a command added or not emitted, each command's type changed, a member added
    under exact matching and the order reversed under ordered matching.
    """
    output = stub_engine(case)
    if case.type == "validation":
        return _seeded_validation(case, output)
    if case.type == "decide":
        return _seeded_decide(case, output)
    if case.type == "eval":
        return _seeded_eval(output)
    return _seeded_expression(case, output)


def _seeded_validation(case: Case, output: JsonObject) -> list[Seed]:
    diagnostics = [as_object(d, "a diagnostic") for d in _list(output.get("diagnostics"))]
    names = manifest_names(case.given)
    if not diagnostics:
        seeded: JsonObject = {
            "code": "PGZ999",
            "pointer": "",
            "severity": "error",
            "message": STUB_MESSAGE,
            "source": names[0],
        }
        return [("an error reported", {**output, "diagnostics": [seeded]})]
    expected = [
        as_object(d, "an expected diagnostic") for d in _list(case.expect.get("diagnostics"))
    ]
    seeds: list[Seed] = []
    for index, (reported, stated) in enumerate(zip(diagnostics, expected, strict=True)):
        before, after = diagnostics[:index], diagnostics[index + 1 :]
        changed: list[tuple[str, JsonObject]] = [
            (
                "with another code",
                {**reported, "code": _other(reported.get("code"), "PGZ999", "PGZ998")},
            ),
            ("with another pointer", {**reported, "pointer": f"{reported.get('pointer')}/seeded"}),
        ]
        others = [name for name in names if name != stated.get("source")]
        if "source" in stated and others:
            changed.append(("about another document", {**reported, "source": others[0]}))
        if "severity" in stated:
            severity = _other(reported.get("severity"), "info", "warning")
            changed.append(("with another severity", {**reported, "severity": severity}))
        if "expected" in stated:
            wrong: JsonObject = {"seeded": reported.get("expected")}
            changed.append(("with another expected", {**reported, "expected": wrong}))
            left_out = {name: item for name, item in reported.items() if name != "expected"}
            changed.append(("without expected", left_out))
        seeds.append(
            _seed(f"diagnostic {index} not reported", output, "diagnostics", [*before, *after])
        )
        seeds += [
            _seed(f"diagnostic {index} {what}", output, "diagnostics", [*before, item, *after])
            for what, item in changed
        ]
    return seeds


def _seeded_expression(case: Case, output: JsonObject) -> list[Seed]:
    outcome = case.expect.get("outcome")
    wrong = "type-error" if outcome == "evaluation-error" else "evaluation-error"
    seeds: list[Seed] = [
        ("the other outcome", {"outcome": wrong, "code": case.expect.get("code", "PGZ999")})
    ]
    if outcome in ("type-error", "evaluation-error"):
        code = _other(output.get("code"), "PGZ999", "PGZ998")
        seeds.append(("another code", {**output, "code": code}))
    if "type" in output:
        other: JsonObject = {"type": "null"}
        if json_equal(output["type"], other):
            other = {"type": "string"}
        seeds.append(("another type", {**output, "type": other}))
    if outcome == "value":
        seeds.append(("another value", {**output, "value": {"seeded": output.get("value")}}))
    if outcome == "absent":
        seeds.append(("a value", {**output, "value": None}))
    return seeds


def _seeded_decide(case: Case, output: JsonObject) -> list[Seed]:
    commands = [as_object(c, "a command") for c in _list(output.get("commands"))]
    extra: JsonObject = {"type": "seeded.extra"}
    seeds = [_seed("an extra command", {}, "commands", [*commands, extra])]
    if commands:
        seeds.append(_seed("a command not emitted", {}, "commands", commands[:-1]))
    for index, command in enumerate(commands):
        before, after = commands[:index], commands[index + 1 :]
        retyped: JsonObject = {**command, "type": f"{command.get('type')}.seeded"}
        what = f"command {index} of another type"
        seeds.append(_seed(what, {}, "commands", [*before, retyped, *after]))
        if case.expect.get("match", "exact") == "exact":
            extended: JsonObject = {**command, "seeded": True}
            what = f"command {index} with a member added"
            seeds.append(_seed(what, {}, "commands", [*before, extended, *after]))
    backwards = commands[::-1]
    if case.expect.get("order") == "ordered" and not json_equal(backwards, commands):
        seeds.append(_seed("the commands in reverse order", {}, "commands", backwards))
    return seeds


def _seeded_eval(output: JsonObject) -> list[Seed]:
    """Return the eval faults: each stated member of the expectation changed, one at a time."""
    seeds: list[Seed] = [
        ("the other verdict of the suite", {**output, "passed": not output["passed"]})
    ]
    if "metrics" not in output:
        seeded: JsonObject = {"metrics": {}, "record": {}}
        seeds.append(("a score record kept", {**output, **seeded}))
    else:
        seeds.append(("no score record", _without(output, "metrics", "record")))
        metrics = as_object(output["metrics"], "the metrics")
        for name, metric in metrics.items():
            for member, value in as_object(metric, f"the metric {name}").items():
                changed = {**as_object(metric, name), member: _changed(value)}
                seeds.append(
                    (
                        f"the {member} of {name} changed",
                        {**output, "metrics": {**metrics, name: changed}},
                    )
                )
        record = as_object(output.get("record", {}), "the record")
        for member, value in record.items():
            seeds.append(
                (
                    f"the {member} of the record changed",
                    {**output, "record": {**record, member: _changed(value)}},
                )
            )
    for member in ("verdict", "gate", "windows", "breaches"):
        if member in output:
            seeds.append((f"the {member} changed", {**output, member: _changed(output[member])}))
    observations = output.get("observations")
    if isinstance(observations, dict):
        for record_id, observation in observations.items():
            changed_observations = {**observations, record_id: _changed(observation)}
            seeds.append(
                (
                    f"another observation of {record_id}",
                    {**output, "observations": changed_observations},
                )
            )
    return seeds


def _changed(value: JsonValue) -> JsonValue:
    """Return a value that is not equal to ``value`` as JSON data."""
    if isinstance(value, list):
        return value[:-1] if value else [{"seeded": True}]
    if isinstance(value, bool):
        return not value
    if isinstance(value, str) and value in ("promote", "abort", "wait"):
        return "wait" if value != "wait" else "abort"
    return {"seeded": value}


def _without(output: JsonObject, *members: str) -> JsonObject:
    return {name: value for name, value in output.items() if name not in members}


def _seed(what: str, output: JsonObject, member: str, items: Sequence[JsonValue]) -> Seed:
    """Return the seed ``what``: ``output`` with the list ``items`` as its ``member``."""
    listed: list[JsonValue] = [*items]
    return what, {**output, member: listed}


def _other(value: JsonValue, first: str, second: str) -> str:
    """Return ``first``, or ``second`` when ``value`` is ``first``."""
    return second if value == first else first


# --- running ---------------------------------------------------------------------------------


def run_case(
    path: Path,
    case_type: str,
    validator: Draft202012Validator,
    handler: Handler,
    checks: Checks | None = None,
) -> Entry:
    """Run one case file and return its entry.

    ``checks`` are handed to the comparison; by default those of ``Checks()``: a reported
    diagnostic is checked against the diagnostic schema vendored from the pinned specification,
    and a reported type compared with the expected one as the case format defines.
    """
    try:
        case = load_case(path, case_type, validator)
    except CaseError as error:
        return Entry(path.stem, "error", {"message": str(error)})
    try:
        handled = handler(case)
    except Exception as error:  # any failure of the engine is the case's error entry
        return Entry(case.id, "error", {"message": f"the engine failed: {error!r}"})
    if isinstance(handled, Skip):
        return Entry(case.id, "skip", {"reason": handled.reason})
    # An output that is not JSON data cannot be recorded as the actual of a fail entry: there is
    # no output to compare. A float stands for its exact value.
    problems = json_problems(handled.actual)
    if problems:
        message = "the engine's output is not JSON data: " + "; ".join(problems)
        return Entry(case.id, "error", {"message": message})
    actual = as_object(exact(handled.actual), "the output")
    verdict = compare(case.type, case.given, case.expect, actual, checks)
    if verdict.passed:
        return Entry(case.id, "pass")
    return Entry(case.id, "fail", {"actual": actual, "message": verdict.message})


def run_directory(
    directory: Path,
    validator: Draft202012Validator,
    handlers: Mapping[str, Handler],
    checks: Checks | None = None,
    left_out: Collection[str] = (),
) -> list[Entry]:
    """Run every case under ``directory/<type>/``; a file under any other directory is an error.

    Raise RunnerError, before any case runs, when a file lies anywhere but at ``<type>/<id>.yaml``:
    directly in ``directory``, deeper than a directory of a type, or with another extension.
    ``left_out`` names directories, relative to ``directory``, whose files are neither run nor
    misplaced.
    """
    if not directory.is_dir():
        raise RunnerError(f"there is no directory {directory}")
    misplaced = [
        path
        for path in misplaced_files(directory)
        if not any(path.startswith(f"{folder}/") for folder in left_out)
    ]
    if misplaced:
        raise RunnerError(
            f"files under {directory} that are not <type>/<id>.yaml: " + ", ".join(misplaced)
        )
    entries: list[Entry] = []
    for folder in sorted(p for p in directory.iterdir() if p.is_dir()):
        if folder.name in left_out:
            continue
        handler = handlers.get(folder.name)
        for path in sorted(p for p in folder.iterdir() if p.is_file()):
            if handler is None:
                entries.append(
                    Entry(path.stem, "error", {"message": f"{folder.name} is not a case type"})
                )
            else:
                entries.append(run_case(path, folder.name, validator, handler, checks))
    return entries


def misplaced_files(directory: Path) -> list[str]:
    """Return every file under ``directory`` that does not lie at ``<type>/<id>.yaml``."""
    return sorted(
        relative.as_posix()
        for relative in (path.relative_to(directory) for path in directory.rglob("*"))
        if (directory / relative).is_file()
        and (len(relative.parts) != 2 or relative.suffix != CASE_SUFFIX)
    )


SELFTEST_TYPES = ("validation", "expression", "decide", "eval")
"""The case types whose self-tests the stub engine runs: those whose output the runner compares."""


def left_out_selftests(directory: Path) -> dict[str, str]:
    """Return the directories of self-tests that are not run, relative to ``directory``, and why.

    Those of a case type the runner compares no output of (``http``), and every directory inside
    the directory of a type, which holds independent expectations rather than self-tests of the
    format.
    """
    left: dict[str, str] = {}
    if not directory.is_dir():
        return left
    for folder in sorted(p for p in directory.iterdir() if p.is_dir()):
        if folder.name == "http":
            left[folder.name] = "the runner compares no output of an http case"
            continue
        for inner in sorted(p for p in folder.iterdir() if p.is_dir()):
            left[f"{folder.name}/{inner.name}"] = "independent expectations, not self-tests"
    return left


def run_selftests(
    directory: Path, validator: Draft202012Validator, diagnostic: DiagnosticCheck | None = None
) -> int:
    """Check that every self-test passes with the stub engine and fails with every seeded fault.

    Return how many self-tests there are; raise RunnerError naming every one that misbehaves, and
    for a seeded fault, which one.

    The types of a self-test are compared by assignability in both directions alone, without the
    check that each is a schema of the type profile that the cases of the suite get: a self-test
    exercises the runner's reading of the case format, not the profile, and the released
    self-tests state a type outside it (``{type: object}`` without ``additionalProperties``).
    """
    stub = {name: case_format(stub_engine) for name in SELFTEST_TYPES}
    checks = Checks(compare_types=assignability_problems, diagnostic=diagnostic)
    left_out = left_out_selftests(directory)
    entries = run_directory(directory, validator, stub, checks, left_out)
    problems = [
        f"self-test {e.id} gives {e.outcome} with the stub engine: {e.detail}"
        for e in entries
        if e.outcome != "pass"
    ]
    for path in sorted(p for p in directory.glob("*/*") if p.is_file()):
        case_type = path.parent.name
        if case_type not in SELFTEST_TYPES:
            continue  # left out, or an error entry of the stub's run already
        try:
            seeds = seeded_wrong_outputs(load_case(path, case_type, validator))
        except CaseError:
            continue  # likewise
        for what, output in seeds:
            entry = run_case(path, case_type, validator, _giving(output), checks)
            if entry.outcome != "fail":
                problems.append(
                    f"self-test {entry.id} gives {entry.outcome} with a seeded wrong output"
                    f" ({what})"
                )
    if not entries:
        problems.append(f"no self-test under {directory}")
    if problems:
        raise RunnerError("; ".join(problems))
    return len(entries)


def _giving(output: JsonObject) -> Handler:
    """Return a handler whose output is always ``output``."""

    def handler(case: Case) -> Handled:
        del case  # every case is given the same output
        return Output(output)

    return handler


def totals(entries: list[Entry]) -> dict[str, int]:
    """Return the totals of the result: the entries and the number with each outcome."""
    counts = Counter(entry.outcome for entry in entries)
    return {"cases": len(entries), **{o: counts[o] for o in ("pass", "fail", "skip", "error")}}


def build_result(entries: list[Entry], spec_version: str, engine_version: str) -> JsonObject:
    """Return the result file's data for ``entries``."""
    counted: dict[str, JsonValue] = dict(totals(entries))
    return {
        "formatVersion": 1,
        "engine": {"name": ENGINE, "version": engine_version},
        "specVersion": spec_version,
        "cases": [entry.to_json() for entry in entries],
        "totals": counted,
    }


def result_problems(
    result: JsonObject, entries: list[Entry], validator: Draft202012Validator
) -> list[str]:
    """Return why ``result`` is not a valid result with exactly one entry for every case."""
    problems = schema_errors(validator, result)
    written = result.get("totals")
    want = totals(entries)
    if not isinstance(written, dict) or any(
        not json_equal(written.get(key), value) for key, value in want.items()
    ):
        problems.append(f"the totals {written!r} are not those of the entries, {want!r}")
    cases = result.get("cases")
    if not isinstance(cases, list) or len(cases) != len(entries):
        problems.append("the result does not hold one entry for every case")
    ids = Counter(entry.id for entry in entries)
    problems += [f"case {i} has {n} entries" for i, n in sorted(ids.items()) if n > 1]
    if not entries:
        problems.append("the suite has no case")
    return problems


def pinned_version(pin: Path = PIN) -> str:
    """Return the version of the specification pinned in ``conformance/spec-release.txt``."""
    for line in pin.read_text(encoding="utf-8").splitlines():
        if line.startswith("version=") and line.removeprefix("version="):
            return line.removeprefix("version=")
    raise RunnerError(f"{pin.name} pins no version")


def _type_of(entry: Entry) -> str:
    return entry.id.split("-", 1)[0]


def _types(entries: list[Entry]) -> list[str]:
    """Return the case types of a run: the three of every release, then any other, by name."""
    others = sorted({_type_of(entry) for entry in entries} - set(CASE_TYPES))
    return [*CASE_TYPES, *others]


def describe(entries: list[Entry]) -> str:
    """Return the counts of a run as one line."""
    by_type = Counter(_type_of(entry) for entry in entries)
    kinds = ", ".join(f"{name} {by_type[name]}" for name in _types(entries))
    counts = totals(entries)
    outcomes = ", ".join(f"{o} {counts[o]}" for o in ("pass", "fail", "skip", "error"))
    return f"{counts['cases']} cases ({kinds}): {outcomes}"


def describe_by_type(entries: list[Entry], types: Sequence[str] = CASE_TYPES) -> list[str]:
    """Return the counts of each outcome for each case type, then every skipped case and why.

    Every type of ``types`` has its line, also with no case, then every other type of a case.
    """
    others = sorted({_type_of(entry) for entry in entries} - set(types))
    lines: list[str] = []
    for name in [*types, *others]:
        counts = totals([entry for entry in entries if _type_of(entry) == name])
        outcomes = ", ".join(f"{o} {counts[o]}" for o in ("pass", "fail", "skip", "error"))
        lines.append(f"{name}: {counts['cases']} cases: {outcomes}")
    lines += [
        f"skip {entry.id}: {entry.detail.get('reason')}"
        for entry in entries
        if entry.outcome == "skip"
    ]
    return lines


def case_types(case_schema: JsonValue) -> list[str]:
    """Return the case types the case format lists: the ``type`` of each branch of its union.

    A branch is a reference to a definition of the schema whose ``type`` is a constant.
    """
    schema = as_object(case_schema, "the case schema")
    definitions = schema.get("$defs", {})
    branches = schema.get("anyOf", [])
    found: list[str] = []
    for branch in branches if isinstance(branches, list) else []:
        reference = branch.get("$ref") if isinstance(branch, dict) else None
        name = str(reference).removeprefix("#/$defs/")
        definition = definitions.get(name) if isinstance(definitions, dict) else None
        properties = definition.get("properties") if isinstance(definition, dict) else None
        kind = properties.get("type") if isinstance(properties, dict) else None
        constant = kind.get("const") if isinstance(kind, dict) else None
        if not isinstance(constant, str):
            raise RunnerError(f"a branch of the case schema has no type: {dump_json(branch)}")
        found.append(constant)
    if not found:
        raise RunnerError("the case schema lists no case type")
    return found


ENGINE_LEAVES_OUT = ("http",)
"""The case types a claim as an engine leaves out: an engine has no HTTP interface."""


def candidate_problems(entries: list[Entry], types: Sequence[str]) -> list[str]:
    """Return why a run of a later release is not that of a claim as an engine.

    Every case type the case format lists has a case, and every case passes but those of the
    types a claim as an engine leaves out, which may be skipped.
    """
    by_type = Counter(_type_of(entry) for entry in entries)
    problems = [f"the case type {name} has no case" for name in types if not by_type[name]]
    for entry in entries:
        allowed = ("pass", "skip") if _type_of(entry) in ENGINE_LEAVES_OUT else ("pass",)
        if entry.outcome not in allowed:
            problems.append(f"the case {entry.id} is {entry.outcome}")
    return problems


def candidate_release(spec: Path, version: str, pin: Path = PIN) -> _spec.Release:
    """Return the data the engine reads at run time from the release unpacked in ``spec``.

    The files are those that ``scripts/vendor_spec.py`` would vendor from it. The version must be
    later than the pinned one: the pinned release is run with the vendored data alone.
    """
    pinned = Version.parse(pinned_version(pin))
    later = Version.parse(version)
    if pinned is None or later is None or later.key() <= pinned.key():
        raise RunnerError(
            f"the candidate {version} is not a version later than the pinned {pinned_version(pin)}"
        )
    members = {
        path.relative_to(spec).as_posix(): path.read_bytes()
        for path in sorted(spec.rglob("*"))
        if path.is_file()
    }
    try:
        return _spec.Release(version, vendor_spec.select(members))
    except vendor_spec.VendorError as error:
        raise RunnerError(f"the candidate release cannot be read: {error}") from error


def run_candidate(spec: Path, output: Path, version: str) -> list[Entry]:
    """Run the suite of the later release ``version`` unpacked in ``spec``, with its own data.

    Every schema and every other file of the specification the engine reads is that of the
    release, never the vendored one; the result is written to ``output`` as by ``run``.
    """
    with _spec.candidate(candidate_release(spec, version)):
        return run(spec, output, version)


def run(spec: Path, output: Path, spec_version: str) -> list[Entry]:
    """Run the self-tests and the suite of ``spec``; write the result to ``output``."""
    conformance = spec / "conformance"
    try:
        case_schema = as_object(read_json_file(conformance / "case.schema.json"), "case schema")
        result_schema = as_object(
            read_json_file(conformance / "result.schema.json"), "result schema"
        )
        diagnostic_schema = as_object(read_json_file(spec / DIAGNOSTIC_SCHEMA), "diagnostic schema")
    except CaseError as error:
        raise RunnerError(str(error)) from error
    registry = schema_registry(spec)
    case_validator = schema_validator(case_schema, registry)
    diagnostic = diagnostic_check(diagnostic_schema)
    selftests = run_selftests(conformance / "selftest", case_validator, diagnostic)
    print(f"self-tests: {selftests} pass with the stub engine and fail with every seeded fault")
    for folder, why in left_out_selftests(conformance / "selftest").items():
        print(f"self-tests not run: selftest/{folder}/ ({why})")
    cases = conformance / "cases"
    catalogue = Catalogue.of(_spec.read(CODES), discover())
    print(catalogue.describe())
    handlers = engine_handlers(_spec.schema_set())
    entries = run_directory(cases, case_validator, handlers, Checks(diagnostic=diagnostic))
    text = dump_json(build_result(entries, spec_version, metadata.version(ENGINE))) + "\n"
    # What is validated is the text to be written, read back as a reader of the file reads it.
    written = read_document(text.encode(), "json", source=output.name)
    if not isinstance(written, Parsed) or not isinstance(written.value, dict):
        raise RunnerError(f"the result is not JSON: {text[:200]}")
    problems = result_problems(written.value, entries, schema_validator(result_schema, registry))
    if problems:
        raise RunnerError("the result is not valid: " + "; ".join(problems[:10]))
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(text, encoding="utf-8")
    return entries


def main(argv: list[str] | None = None) -> int:
    """Run the command line; return the exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("spec", type=Path, help="the unpacked specification release")
    parser.add_argument("result", type=Path, help="the result file to write")
    parser.add_argument("--spec-version", help="the version of the specification (default: pin)")
    parser.add_argument(
        "--candidate",
        action="store_true",
        help="run a release later than the pinned one, given by --spec-version, with its own data",
    )
    arguments = parser.parse_args(argv)
    if arguments.candidate and not arguments.spec_version:
        print("conformance-runner: --candidate needs the version of the release (--spec-version)")
        return 1
    types: list[str] = []
    try:
        version = arguments.spec_version or pinned_version()
        if arguments.candidate:
            types = case_types(read_json_file(arguments.spec / "conformance" / CASE_SCHEMA))
            entries = run_candidate(arguments.spec, arguments.result, version)
        else:
            entries = run(arguments.spec, arguments.result, version)
    except (RunnerError, CaseError) as error:
        print(f"conformance-runner: {error}")
        return 1
    print(f"conformance-runner: {describe(entries)}; result in {arguments.result}")
    if not arguments.candidate:
        return 0
    for line in describe_by_type(entries, types):
        print(f"candidate {version}: {line}")
    problems = candidate_problems(entries, types)
    for problem in problems:
        print(f"candidate {version}: {problem}")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main())
