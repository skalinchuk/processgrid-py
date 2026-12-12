"""Run the conformance suite of an unpacked specification release and write the result.

Usage::

    conformance_runner.py SPEC_DIR RESULT_FILE [--spec-version VERSION]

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

The handlers are what the engine implements so far. Validation reads the files of a case that
cites only the reading rules (``PGV001``-``PGV003``) and gives no context beyond its manifests and
files, and reports what reading finds; every other case, and every expression and decide case, is
skipped with the reason. A handler awards a pass only when it has established the whole verdict.
The reading handler claims a case only when every file of manifests the case gives is unreadable,
so that those files take part in no other rule, and when the case embeds exactly one manifest that
is equal, as JSON, to the only manifest of a validation case of the same release that gives that
manifest and nothing else and expects validity with no diagnostic: the specification's own
statement that this manifest alone yields no diagnostic. Any other case is skipped with the reason.
"""

import argparse
import base64
import json
import sys
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from importlib import metadata
from pathlib import Path

from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012, Schema, SchemaRegistry

from conformance_compare import (
    DIAGNOSTIC_SCHEMA,
    Checks,
    DiagnosticCheck,
    compare,
    diagnostic_check,
    exact,
    json_equal,
    json_problems,
    manifest_names,
)
from conformance_schema import plain, schema_errors, schema_validator
from processgrid.core.documents import JsonObject, JsonValue, Parsed, Syntax, read_document

ROOT = Path(__file__).resolve().parent.parent
PIN = ROOT / "conformance" / "spec-release.txt"
ENGINE = "processgrid"
CASE_TYPES = ("validation", "expression", "decide")
READING_CODES = frozenset({"PGV001", "PGV002", "PGV003"})
MANIFEST_SUFFIXES = (".yaml", ".yml")
DESCRIPTOR = "processgrid.yaml"
CASE_SUFFIX = ".yaml"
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


def not_implemented(what: str) -> Handler:
    """Return a handler that skips every case because the engine lacks ``what``."""

    def handler(case: Case) -> Handled:
        del case  # every case is skipped alike
        return Skip(f"{what} is not implemented yet")

    return handler


def _is_descriptor(name: str) -> bool:
    return name == DESCRIPTOR or name.endswith("/" + DESCRIPTOR)


def reading_decides(case: Case) -> bool:
    """Tell whether a validation case is one for reading alone, by what it gives and cites.

    It cites only reading rules, gives files and no context beyond its manifests and files, and
    has no package descriptor, so that every YAML file is a file of manifests.
    """
    return (
        bool(case.rules)
        and set(case.rules) <= READING_CODES
        and set(case.given) <= {"manifests", "files"}
        and isinstance(case.given.get("files"), dict)
        and not any(_is_descriptor(name) for name in manifest_names(case.given))
    )


def _file_bytes(content: JsonValue) -> bytes | None:
    if isinstance(content, str):
        return content.encode()
    if isinstance(content, dict) and content.get("type") == "bytes":
        # The case format admits only well-formed base64 here.
        return base64.b64decode(str(content.get("base64")), validate=True)
    return None


def read_files(case: Case) -> Handled:
    """Read every file of manifests of the case and report what reading finds.

    A case is run only when every such file is unreadable: a file that reads would take part in
    rules the engine does not implement yet.
    """
    files = as_object(case.given.get("files"), "given.files")
    diagnostics: list[JsonValue] = []
    for name, content in files.items():
        if not name.endswith(MANIFEST_SUFFIXES):
            continue
        data = _file_bytes(content)
        if data is None:
            return Skip(f"the file {name} is not text or bytes, which reading alone cannot read")
        reading = read_document(data, source=name)
        if isinstance(reading, Parsed):
            return Skip(f"the file {name} reads, and validating it is not implemented yet")
        diagnostics += [diagnostic.to_json() for diagnostic in reading.diagnostics]
    if not diagnostics:
        return Skip("the case gives no file of manifests")
    errors = any(as_object(d, "a diagnostic").get("severity") == "error" for d in diagnostics)
    return Output({"outcome": "invalid" if errors else "valid", "diagnostics": diagnostics})


def valid_alone(case: Case) -> JsonValue | None:
    """Return the manifest of a validation case that states it alone yields no diagnostic.

    That is a case that gives one manifest and nothing else, and expects validity with no
    diagnostic: none listed, and no other allowed. Return ``None`` for any other case.
    """
    manifests = case.given.get("manifests")
    expect = case.expect
    if (
        case.type != "validation"
        or set(case.given) != {"manifests"}
        or not isinstance(manifests, dict)
        or len(manifests) != 1
        or expect.get("outcome") != "valid"
        or _list(expect.get("diagnostics"))
        or expect.get("additionalDiagnostics", "forbidden") != "forbidden"
    ):
        return None
    return next(iter(manifests.values()))


def valid_alone_manifests(directory: Path, validator: Draft202012Validator) -> list[JsonValue]:
    """Return the manifest of every case under ``directory/validation/`` that ``valid_alone`` takes.

    A case that cannot be read or validated gives none; it is an error entry of its own.
    """
    manifests: list[JsonValue] = []
    folder = directory / "validation"
    paths = sorted(p for p in folder.iterdir() if p.is_file()) if folder.is_dir() else []
    for path in paths:
        try:
            manifest = valid_alone(load_case(path, "validation", validator))
        except CaseError:
            continue
        if manifest is not None:
            manifests.append(manifest)
    return manifests


def embedded_manifests_known(case: Case, known: Sequence[JsonValue]) -> Skip | None:
    """Return why the embedded manifests of ``case`` are not known to yield no diagnostic.

    They are known when the case embeds exactly one manifest, equal as JSON to one of ``known``.
    """
    manifests = case.given.get("manifests")
    if not isinstance(manifests, dict) or len(manifests) != 1:
        count = len(manifests) if isinstance(manifests, dict) else 0
        return Skip(
            f"the case embeds {count} manifests, and reading alone decides only a case that"
            " embeds one manifest that a valid case of the release gives on its own"
        )
    name, manifest = next(iter(manifests.items()))
    if any(json_equal(manifest, other) for other in known):
        return None
    return Skip(
        f"the manifest {name} is not one that a valid case of the release gives on its own,"
        " and validating it is not implemented yet"
    )


def validation_handler(known: Sequence[JsonValue]) -> Handler:
    """Return the handler of validation cases; ``known`` are manifests that yield no diagnostic.

    It runs a case that reading alone decides, whose embedded manifest is one of ``known``, and
    skips every other one.
    """

    def validation(case: Case) -> Handled:
        if not reading_decides(case):
            return Skip("static validation beyond reading is not implemented yet")
        handled = read_files(case)
        if isinstance(handled, Skip):
            return handled
        return embedded_manifests_known(case, known) or handled

    return validation


def engine_handlers(known: Sequence[JsonValue]) -> dict[str, Handler]:
    """Return the engine's handler of every case type; ``known`` as for ``validation_handler``."""
    return {
        "validation": validation_handler(known),
        "expression": not_implemented("the expression language"),
        "decide": not_implemented("the interpreter"),
    }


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
    diagnostic: DiagnosticCheck | None = None,
) -> Entry:
    """Run one case file and return its entry.

    ``diagnostic`` checks a reported diagnostic against the diagnostic schema; by default the
    schema vendored from the pinned specification.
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
    verdict = compare(case.type, case.given, case.expect, actual, Checks(diagnostic=diagnostic))
    if verdict.passed:
        return Entry(case.id, "pass")
    return Entry(case.id, "fail", {"actual": actual, "message": verdict.message})


def run_directory(
    directory: Path,
    validator: Draft202012Validator,
    handlers: Mapping[str, Handler],
    diagnostic: DiagnosticCheck | None = None,
) -> list[Entry]:
    """Run every case under ``directory/<type>/``; a file under any other directory is an error.

    Raise RunnerError, before any case runs, when a file lies anywhere but at ``<type>/<id>.yaml``:
    directly in ``directory``, deeper than a directory of a type, or with another extension.
    """
    if not directory.is_dir():
        raise RunnerError(f"there is no directory {directory}")
    misplaced = misplaced_files(directory)
    if misplaced:
        raise RunnerError(
            f"files under {directory} that are not <type>/<id>.yaml: " + ", ".join(misplaced)
        )
    entries: list[Entry] = []
    for folder in sorted(p for p in directory.iterdir() if p.is_dir()):
        handler = handlers.get(folder.name)
        for path in sorted(p for p in folder.iterdir() if p.is_file()):
            if handler is None:
                entries.append(
                    Entry(path.stem, "error", {"message": f"{folder.name} is not a case type"})
                )
            else:
                entries.append(run_case(path, folder.name, validator, handler, diagnostic))
    return entries


def misplaced_files(directory: Path) -> list[str]:
    """Return every file under ``directory`` that does not lie at ``<type>/<id>.yaml``."""
    return sorted(
        relative.as_posix()
        for relative in (path.relative_to(directory) for path in directory.rglob("*"))
        if (directory / relative).is_file()
        and (len(relative.parts) != 2 or relative.suffix != CASE_SUFFIX)
    )


def run_selftests(
    directory: Path, validator: Draft202012Validator, diagnostic: DiagnosticCheck | None = None
) -> int:
    """Check that every self-test passes with the stub engine and fails with every seeded fault.

    Return how many self-tests there are; raise RunnerError naming every one that misbehaves, and
    for a seeded fault, which one.
    """
    stub = {name: case_format(stub_engine) for name in CASE_TYPES}
    entries = run_directory(directory, validator, stub, diagnostic)
    problems = [
        f"self-test {e.id} gives {e.outcome} with the stub engine: {e.detail}"
        for e in entries
        if e.outcome != "pass"
    ]
    for path in sorted(p for p in directory.glob("*/*") if p.is_file()):
        case_type = path.parent.name
        if case_type not in CASE_TYPES:
            continue  # an error entry of the stub's run already
        try:
            seeds = seeded_wrong_outputs(load_case(path, case_type, validator))
        except CaseError:
            continue  # likewise
        for what, output in seeds:
            entry = run_case(path, case_type, validator, _giving(output), diagnostic)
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


def describe(entries: list[Entry]) -> str:
    """Return the counts of a run as one line."""
    by_type = Counter(entry.id.split("-", 1)[0] for entry in entries)
    kinds = ", ".join(f"{name} {by_type[name]}" for name in CASE_TYPES)
    counts = totals(entries)
    outcomes = ", ".join(f"{o} {counts[o]}" for o in ("pass", "fail", "skip", "error"))
    return f"{counts['cases']} cases ({kinds}): {outcomes}"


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
    cases = conformance / "cases"
    handlers = engine_handlers(valid_alone_manifests(cases, case_validator))
    entries = run_directory(cases, case_validator, handlers, diagnostic)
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
    arguments = parser.parse_args(argv)
    try:
        version = arguments.spec_version or pinned_version()
        entries = run(arguments.spec, arguments.result, version)
    except RunnerError as error:
        print(f"conformance-runner: {error}")
        return 1
    print(f"conformance-runner: {describe(entries)}; result in {arguments.result}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
