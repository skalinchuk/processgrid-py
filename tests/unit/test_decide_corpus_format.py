"""Checks of the decide corpus in tests/corpus/decide: its entries are well formed.

The corpus pairs the manifests and the history of a run with the commands that the semantics of the
specification give for them. These tests check the corpus itself and nothing else: they decide
nothing, and they use the published schemas and no code of the engine. The rules that an entry may
cite are compared with those that the pinned release of the specification defines, for which the
environment variable ``PROCESSGRID_SPEC_ARCHIVE`` names its archive; that test fails without it.
"""

import copy
import hashlib
import json
import os
import re
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from functools import cache
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from pydantic import BaseModel, ConfigDict, JsonValue, ValidationError
from referencing import Registry, Resource
from referencing.jsonschema import Schema, SchemaRegistry
from tests.unit.release import ENVIRONMENT, unpack

ROOT = Path(__file__).resolve().parents[2]
CORPUS_DIR = ROOT / "tests" / "corpus" / "decide"
SCHEMA_DIR = ROOT / "src" / "processgrid" / "_spec"

type Object = dict[str, JsonValue]

# The rules of the semantics: the number of rules of each area, which are counted from 1.
# `test_rules_are_those_of_the_release` compares them with the text of the pinned release.
EVENT_AREAS = {"E-HIST": 10, "E-ORD": 2, "E-ID": 10, "E-KEY": 4, "E-RED": 5, "E-ERR": 1}
COMMAND_AREAS = {"C-APPLY": 11}
INTERPRETER_AREAS = {
    "I-DECIDE": 8,
    "I-REACT": 6,
    "I-STATE": 8,
    "I-RUN": 5,
    "I-ENTER": 3,
    "I-ROUTE": 1,
    "I-SCOPE": 3,
    "I-ERROR": 3,
    "I-RETRY": 4,
    "I-TIMEOUT": 2,
    "I-SUSPEND": 2,
    "I-CANCEL": 3,
    "I-FINAL": 1,
}
STEP_AREAS = {
    "I-SKILL": 5,
    "I-AGENT": 16,
    "I-BRANCH": 3,
    "I-MAP": 8,
    "I-PARALLEL": 6,
    "I-SUB": 6,
    "I-WAIT": 10,
    "I-HUMAN": 7,
    "I-SET": 3,
    "I-END": 4,
}
RULES = frozenset(
    f"{area}-{number}"
    for areas in (EVENT_AREAS, COMMAND_AREAS, INTERPRETER_AREAS, STEP_AREAS)
    for area, count in areas.items()
    for number in range(1, count + 1)
)

# The definition of a rule: a paragraph that begins with its identifier in bold, as `**I-ROUTE-1.**`
# or `**I-STATE-1. The run.**`.
DEFINITION = re.compile(r"^\*\*([A-Z]+-[A-Z]+-[0-9]+)\.", re.MULTILINE)

# The events recorded from outside only, and those that a command can record too (E-HIST-6).
EXTERNAL = frozenset(
    {
        "run.started",
        "run.cancel-requested",
        "step.started",
        "timer.fired",
        "signal.received",
        "human-task.claimed",
        "human-task.delegated",
        "human-task.answered",
        "agent.model-call-completed",
        "agent.model-call-failed",
        "agent.tool-call-completed",
        "agent.guardrail-completed",
        "agent.guardrail-failed",
        "agent.approval-granted",
        "agent.approval-denied",
        "subprocess.completed",
        "subprocess.failed",
    }
)
EITHER = frozenset({"step.completed", "step.failed", "agent.tool-call-failed"})
FINAL = frozenset({"run.completed", "run.failed", "run.cancelled"})

ID_PATTERN = re.compile(r"^decide(-[a-z0-9]+)+$")
# One line that ends in a full stop and has no other before a capital letter.
ONE_SENTENCE = re.compile(r"(?!.*\. +[A-Z])\S.*\.")
NAME_PATTERN = re.compile(r"^[a-z0-9][a-z0-9._-]*(/[a-z0-9][a-z0-9._-]*)*$")

# What YAML 1.1 reads as something else than a string, and what the core schema of YAML 1.2 does.
YAML_1_1 = re.compile(
    r"~|null|Null|NULL|[yYnN]|yes|Yes|YES|no|No|NO|true|True|TRUE|false|False|FALSE"
    r"|on|On|ON|off|Off|OFF|<<|="
    r"|[-+]?(0b[01_]+|0x[0-9a-fA-F_]+|[0-9][0-9_]*(:[0-5]?[0-9])*(\.[0-9_]*)?|\.[0-9][0-9_]*)"
    r"([eE][-+]?[0-9]+)?|[-+]?\.(inf|Inf|INF)|\.(nan|NaN|NAN)"
    r"|[0-9]{4}-[0-9]{1,2}-[0-9]{1,2}([Tt \t].*)?|"
)
YAML_1_2 = re.compile(
    r"~|null|Null|NULL|true|True|TRUE|false|False|FALSE|0o[0-7]+|0x[0-9a-fA-F]+"
    r"|[-+]?(\.[0-9]+|[0-9]+(\.[0-9]*)?)([eE][-+]?[0-9]+)?|[-+]?\.(inf|Inf|INF)|\.(nan|NaN|NAN)|"
)
# The plain scalars other than strings that both versions read as the same value.
SAME_VALUE = re.compile(r"null|true|false|-?(0|[1-9][0-9]*)(\.[0-9]+)?")

MIN_ENTRIES = 60
MIN_PER_STEP_KIND = 3
MIN_PER_AREA = 1


class CorpusError(Exception):
    """The corpus is not well formed; the message names every cause."""


class Strict(BaseModel):
    """A closed, strict, frozen model."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True)


class Given(Strict):
    """The manifests and the history, in the shape of the `given` of a decide case."""

    manifests: dict[str, Object]
    history: list[Object]


class Expect(Strict):
    """Every command that must be emitted, in order."""

    commands: list[Object]


class Entry(Strict):
    """One entry: a run so far, the commands that follow, and the rules that decide them."""

    id: str
    rules: list[str]
    reason: str
    given: Given
    expect: Expect


class CorpusFile(Strict):
    """One file of the corpus: a list of entries."""

    entries: list[Entry]


@dataclass(frozen=True)
class Minimums:
    """The least the corpus must hold."""

    entries: int = MIN_ENTRIES
    per_step_kind: int = MIN_PER_STEP_KIND
    per_area: int = MIN_PER_AREA


@dataclass(frozen=True)
class Counts:
    """What the check counted; `areas` counts the entries that cite a rule of each area."""

    files: int
    entries: int
    events: int
    commands: int
    areas: Mapping[str, int]

    def describe(self) -> str:
        """Return the counts as one line."""
        kinds = ", ".join(f"{area} {self.areas.get(area, 0)}" for area in STEP_AREAS)
        return (
            f"{self.files} files, {self.entries} entries, {self.events} events,"
            f" {self.commands} commands; entries by step kind: {kinds}"
        )


# --- The schemas --------------------------------------------------------------------------------


@cache
def schema_registry() -> SchemaRegistry:
    """Return every published schema, by its `$id`."""
    schemas: list[Schema] = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted(SCHEMA_DIR.glob("**/*.schema.json"))
    ]
    return Registry[Schema]().with_resources(
        (str(schema["$id"]), Resource[Schema].from_contents(schema))
        for schema in schemas
        if isinstance(schema, Mapping)
    )


BASE = "https://processgrid.ai/spec/schemas/"


@cache
def types_of(schema: str) -> frozenset[str]:
    """Return the names of the definitions of a schema: the types of events or of commands."""
    contents = schema_registry().contents(BASE + schema)
    assert isinstance(contents, Mapping)
    return frozenset(contents["$defs"])


@cache
def validator(reference: str) -> Draft202012Validator:
    """Return the validator of one published schema or definition."""
    return Draft202012Validator({"$ref": BASE + reference}, registry=schema_registry())


def violations(value: JsonValue, reference: str) -> Iterator[str]:
    """Yield every violation of a schema, with the place in the value."""
    for error in validator(reference).iter_errors(value):  # pyright: ignore[reportUnknownMemberType] - jsonschema types the instance loosely
        yield f"{error.json_path}: {error.message}"


# --- The checks ---------------------------------------------------------------------------------


def scalars(node: yaml.Node | None) -> Iterator[yaml.ScalarNode]:
    """Yield every scalar of a YAML document, keys included."""
    if isinstance(node, yaml.ScalarNode):
        yield node
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            yield from scalars(item)
    elif isinstance(node, yaml.MappingNode):
        for key, value in node.value:
            yield from scalars(key)
            yield from scalars(value)


def check_yaml(document: yaml.Node | None) -> Iterator[str]:
    """Yield every plain scalar that YAML 1.1 and YAML 1.2 can read as different data."""
    for node in scalars(document):
        value: str = node.value
        special = YAML_1_1.fullmatch(value) or YAML_1_2.fullmatch(value)
        if node.style is None and special and not SAME_VALUE.fullmatch(value):
            line = node.start_mark.line + 1
            yield f"line {line}: YAML 1.1 and 1.2 can read {value!r} differently; quote it"


def parse_file(name: str, text: str) -> list[Entry]:
    """Read one corpus file; raise CorpusError naming the file and the cause."""
    try:
        data: object = yaml.safe_load(text)
        problems = list(check_yaml(yaml.compose(text, Loader=yaml.SafeLoader)))
    except yaml.YAMLError as error:
        raise CorpusError(f"{name}: not readable as YAML: {error}") from error
    if problems:
        raise CorpusError("\n".join(f"{name}: {problem}" for problem in problems))
    try:
        corpus = CorpusFile.model_validate(data)
    except ValidationError as error:
        causes = "; ".join(
            f"{'.'.join(str(part) for part in detail['loc']) or '<file>'}: {detail['msg']}"
            for detail in error.errors()
        )
        raise CorpusError(f"{name}: {causes}") from error
    if not corpus.entries:
        raise CorpusError(f"{name}: the file holds no entries")
    return corpus.entries


def manifest_digest(manifest: Object) -> str:
    """Return the digest of a manifest that refers to no file.

    The names in the manifests of the corpus are ASCII and their fractions are short decimals, for
    which this is the canonical JSON; `check_manifests` refuses the numbers for which it is not.
    """
    document = {"files": {}, "manifest": manifest}
    text = json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return f"sha256:{hashlib.sha256(text.encode()).hexdigest()}"


def walk(value: JsonValue) -> Iterator[JsonValue]:
    """Yield a JSON value and every value inside it."""
    yield value
    if isinstance(value, dict):
        for item in value.values():
            yield from walk(item)
    elif isinstance(value, list):
        for item in value:
            yield from walk(item)


def identity(manifest: Object) -> Object:
    """Return the kind, name, version and digest of a manifest, as a pin gives them."""
    metadata = manifest.get("metadata")
    assert isinstance(metadata, dict)
    return {
        "kind": manifest["kind"],
        "name": metadata["name"],
        "version": metadata["version"],
        "digest": manifest_digest(manifest),
    }


def check_manifests(manifests: Mapping[str, Object]) -> Iterator[str]:
    """Yield what is wrong with the manifests of an entry."""
    if not manifests:
        yield "the entry gives no manifest"
    for name, manifest in manifests.items():
        if not NAME_PATTERN.fullmatch(name):
            yield f"manifest name {name!r} is not a lower-case relative path"
        kind = manifest.get("kind")
        if kind not in ("Process", "Skill", "Agent"):
            yield f"{name}: kind {kind!r} is not a kind that a run can pin"
            continue
        yield from (f"{name}: {v}" for v in violations(manifest, f"{kind.lower()}.schema.json"))
        for value in walk(manifest):
            if isinstance(value, float) and (value.is_integer() or not 1e-3 < abs(value) < 1e6):
                yield f"{name}: the number {value!r} is not in its canonical form"
            if isinstance(value, dict) and not all(key.isascii() for key in value):
                yield f"{name}: a member name is not ASCII"


def check_object(where: str, value: Object, schema: str) -> Iterator[str]:
    """Yield what is wrong with one event or command by the schema of its type."""
    kind = value.get("type")
    if not isinstance(kind, str) or kind not in types_of(schema):
        yield f"{where}: unknown type {kind!r}"
        return
    yield from (f"{where} ({kind}): {v}" for v in violations(value, f"{schema}#/$defs/{kind}"))


def check_history(history: Sequence[Object]) -> Iterator[str]:
    """Yield what is wrong with the order, the causes and the sources of the events."""
    trigger = 0  # the sequence of the last external event
    for sequence, event in enumerate(history, start=1):
        where = f"event {sequence}"
        yield from check_object(where, event, "semantics/event.schema.json")
        kind = event.get("type")
        if event.get("sequence") != sequence:
            yield f"{where}: the sequence is {event.get('sequence')}, not {sequence}"
        if (kind == "run.started") != (sequence == 1):
            yield f"{where}: run.started is the first event and no other"
        if sequence > 1 and history[sequence - 2].get("type") in FINAL:
            yield f"{where}: follows the final event of the run"
        cause = event.get("cause")
        if cause is None:
            trigger = sequence
            if kind not in EXTERNAL | EITHER:
                yield f"{where}: {kind} is recorded by a command and needs a cause"
        elif kind in EXTERNAL:
            yield f"{where}: {kind} comes from outside and has no cause"
        elif not isinstance(cause, int) or not trigger <= cause < sequence:
            yield f"{where}: the cause {cause} is not an event of the reaction it belongs to"


def check_commands(history: Sequence[Object], commands: Sequence[Object]) -> Iterator[str]:
    """Yield what is wrong with the expected commands."""
    if commands and (not history or "cause" in history[-1]):
        yield "commands are expected although the last event is not an external event"
    for number, command in enumerate(commands, start=1):
        where = f"command {number}"
        yield from check_object(where, command, "semantics/command.schema.json")
        cause = command.get("cause")
        last = len(history) + number - 1
        if not isinstance(cause, int) or not len(history) <= cause <= last:
            yield f"{where}: the cause {cause} is not between {len(history)} and {last}"


def without(value: Object, *members: str) -> Object:
    """Return an object without some of its members."""
    return {name: item for name, item in value.items() if name not in members}


def check_pins(given: Given, commands: Sequence[Object]) -> Iterator[str]:
    """Yield every pin that is not that of a manifest of the entry, or not a pin of the run."""
    if not given.history:
        return
    started = given.history[0]
    known = [identity(manifest) for manifest in given.manifests.values()]
    process, pins = started.get("process"), started.get("pins")
    if not isinstance(process, dict) or not isinstance(pins, list):
        return  # reported by the schema
    if without(process, "package") | {"kind": "Process"} not in known:
        yield f"event 1: the process {process.get('name')} is pinned with another digest or version"
    run_pins: list[Object] = []
    for pin in pins:
        if not isinstance(pin, dict):
            continue  # reported by the schema
        run_pins.append(without(pin, "from", "reference"))
        if without(pin, "from", "reference", "package") not in known:
            yield f"event 1: {pin.get('reference')} is pinned with another digest or version"
    for where, objects in (("event", given.history[1:]), ("command", commands)):
        for number, value in enumerate(objects, start=2 if where == "event" else 1):
            for member in ("uses", "skill", "process"):
                if member in value and value[member] not in run_pins:
                    yield f"{where} {number}: {member} is not a pin of the run"


def check_entry(entry: Entry) -> Iterator[str]:
    """Yield what is wrong with one entry."""
    if not ID_PATTERN.fullmatch(entry.id):
        yield "id is not kebab-case beginning with `decide-`"
    if not entry.rules:
        yield "the entry cites no rule"
    if len(set(entry.rules)) != len(entry.rules):
        yield "a rule is cited twice"
    yield from (f"rule {r!r} is not a rule of the semantics" for r in entry.rules if r not in RULES)
    if not ONE_SENTENCE.fullmatch(entry.reason):
        yield "reason is not one sentence on one line"
    problems = list(check_manifests(entry.given.manifests))
    yield from problems
    yield from check_history(entry.given.history)
    yield from check_commands(entry.given.history, entry.expect.commands)
    if not problems:
        yield from check_pins(entry.given, entry.expect.commands)


def check_corpus(files: Sequence[tuple[str, str]], minimums: Minimums | None = None) -> Counts:
    """Check every file of the corpus and its totals; raise CorpusError naming every cause."""
    least = minimums or Minimums()
    if not files:
        raise CorpusError("the corpus holds no files")
    problems: list[str] = []
    first_file: dict[str, str] = {}
    entries = events = commands = 0
    areas: Counter[str] = Counter()
    for name, text in files:
        for entry in parse_file(name, text):
            problems += [f"{name}: {entry.id}: {problem}" for problem in check_entry(entry)]
            if entry.id in first_file:
                problems.append(
                    f"{name}: {entry.id}: duplicate id, first in {first_file[entry.id]}"
                )
            first_file.setdefault(entry.id, name)
            entries += 1
            events += len(entry.given.history)
            commands += len(entry.expect.commands)
            areas.update({rule.rpartition("-")[0] for rule in entry.rules})
    counts = Counts(len(files), entries, events, commands, areas)
    if entries < least.entries:
        problems.append(f"{entries} entries, fewer than {least.entries}")
    for wanted, minimum in (
        (STEP_AREAS, least.per_step_kind),
        (INTERPRETER_AREAS, least.per_area),
    ):
        problems += [
            f"{areas[area]} entries cite a rule of {area}, fewer than {minimum}"
            for area in wanted
            if areas[area] < minimum
        ]
    if problems:
        raise CorpusError(f"{counts.describe()}:\n" + "\n".join(problems))
    return counts


def read_corpus(directory: Path) -> list[tuple[str, str]]:
    """Return the name and text of every corpus file in the directory."""
    return [
        (path.name, path.read_text(encoding="utf-8")) for path in sorted(directory.glob("*.yaml"))
    ]


def test_corpus_is_well_formed() -> None:
    counts = check_corpus(read_corpus(CORPUS_DIR))
    print(f"decide corpus: {counts.describe()}")
    assert counts.entries >= MIN_ENTRIES
    assert counts.commands > 0


# --- The rules of the pinned release -------------------------------------------------------------


def defined_rules(chapters: Mapping[str, str]) -> frozenset[str]:
    """Return the rules that the chapters of the semantics define; raise CorpusError for none."""
    if not chapters:
        raise CorpusError("the specification has no chapter of the semantics")
    places: dict[str, list[str]] = {}
    for name, text in chapters.items():
        for rule in DEFINITION.findall(text):
            places.setdefault(rule, []).append(name)
    if not places:
        raise CorpusError(f"{len(chapters)} chapters of the semantics define no rule")
    twice = [f"{rule} is defined twice: {', '.join(at)}" for rule, at in places.items() if at[1:]]
    if twice:
        raise CorpusError("\n".join(twice))
    return frozenset(places)


def check_rules(table: frozenset[str], defined: frozenset[str]) -> None:
    """Raise CorpusError naming every rule that only the table or only the specification has."""
    problems = [
        f"{rule} is defined by the specification and missing here"
        for rule in sorted(defined - table)
    ]
    problems += [
        f"{rule} is listed here and not defined by the specification"
        for rule in sorted(table - defined)
    ]
    if problems:
        raise CorpusError(
            f"{len(table)} rules here, {len(defined)} in the specification:\n" + "\n".join(problems)
        )


def test_rules_are_those_of_the_release(tmp_path: Path) -> None:
    directory = unpack("semantics", tmp_path)
    digest = hashlib.sha256(Path(os.environ[ENVIRONMENT]).read_bytes()).hexdigest()
    pinned = json.loads((SCHEMA_DIR / "MANIFEST.json").read_text(encoding="utf-8"))
    assert digest == pinned["archiveSha256"], "the archive is not the pinned release"
    chapters = {
        path.relative_to(directory).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(directory.rglob("*.md"))
    }
    defined = defined_rules(chapters)
    print(f"rules of the semantics: {len(defined)} in {len(chapters)} chapters")
    check_rules(RULES, defined)


def test_a_rule_on_one_side_only_is_rejected() -> None:
    text = "**I-SCOPE-1.** When *X* ends.\n\n**I-STATE-1. The run.** As **I-END-9.** says.\n"
    defined = defined_rules({"interpreter.md": text})
    assert defined == {"I-SCOPE-1", "I-STATE-1"}
    check_rules(defined, defined)
    with pytest.raises(CorpusError, match=r"I-STATE-1 is defined .* and missing here"):
        check_rules(frozenset({"I-SCOPE-1"}), defined)
    with pytest.raises(CorpusError, match=r"I-SCOPE-2 is listed here and not defined"):
        check_rules(defined | {"I-SCOPE-2"}, defined)


@pytest.mark.parametrize(
    ("chapters", "message"),
    [
        ({}, r"no chapter of the semantics"),
        ({"a.md": "See I-SCOPE-1.\n"}, r"1 chapters of the semantics define no rule"),
        (
            {"a.md": "**I-END-1.** One.\n", "b.md": "**I-END-1.** Two.\n"},
            r"I-END-1 is defined twice: a\.md, b\.md",
        ),
    ],
)
def test_unusable_semantics_are_rejected(chapters: dict[str, str], message: str) -> None:
    with pytest.raises(CorpusError, match=message):
        defined_rules(chapters)


# --- Seeded violations: each must be rejected with a message that names its cause. ---------------

NONE = Minimums(0, 0, 0)
TIME = "2026-05-04T08:00:00Z"
CLOSED: Object = {"type": "object", "additionalProperties": False}


def _manifest(kind: str, name: str, spec: Object) -> Object:
    return {
        "apiVersion": "processgrid/v1alpha1",
        "kind": kind,
        "metadata": {"name": name, "version": "1.0.0"},
        "spec": spec,
    }


TARE = _manifest(
    "Skill",
    "tare",
    {
        "description": "Tares the balance.",
        "output": {"type": "boolean"},
        "effects": [],
        "implementation": {
            "kind": "code",
            "runtime": "python",
            "function": "tare",
            "source": {"file": "tare.py"},
        },
    },
)
PROCESS = _manifest(
    "Process",
    "taring",
    {
        "input": CLOSED,
        "output": CLOSED,
        "start": "tare",
        "steps": {
            "tare": {"kind": "skill", "uses": "tare@^1.0", "next": "done"},
            "done": {"kind": "end", "output": {}},
        },
    },
)
PIN: Object = identity(TARE) | {"package": "lab"}


def _given() -> dict[str, dict[str, Object]]:
    return {"manifests": {"processes/taring.yaml": PROCESS, "skills/tare.yaml": TARE}}


def _scheduled() -> Object:
    return {
        "activation": "tare#1",
        "attempt": 1,
        "kind": "skill",
        "uses": copy.deepcopy(PIN),
        "input": {},
        "invocation": {"idempotencyKey": "run-1/tare#1"},
    }


def _started() -> Object:
    return {
        "type": "run.started",
        "sequence": 1,
        "time": TIME,
        "runId": "run-1",
        "process": without(identity(PROCESS), "kind") | {"package": "lab"},
        "input": {},
        "pins": [PIN | {"from": "lab", "reference": "tare@^1.0"}],
        "environment": "bench",
    }


def _event(sequence: int, type_: str, /, **members: JsonValue) -> Object:
    return {"type": type_, "sequence": sequence, "time": TIME, **members}


@dataclass
class Seed:
    """The parts of a well-formed entry, for a test to spoil."""

    id: str
    rules: list[JsonValue]
    reason: str
    manifests: dict[str, Object]
    history: list[Object]
    commands: list[Object]

    def entry(self) -> dict[str, object]:
        """Return the entry as data."""
        return {
            "id": self.id,
            "rules": self.rules,
            "reason": self.reason,
            "given": {"manifests": self.manifests, "history": self.history},
            "expect": {"commands": self.commands},
        }


def _seed() -> Seed:
    """Return an entry whose last event asks for the first command of the run."""
    return Seed(
        id="decide-seed",
        rules=["I-SKILL-1"],
        reason="A seeded entry.",
        manifests=copy.deepcopy(_given()["manifests"]),
        history=[_started()],
        commands=[{"type": "schedule-step", "cause": 1, **_scheduled()}],
    )


def _later() -> Seed:
    """Return an entry whose history holds a command's event and a stale external one."""
    seed = _seed()
    seed.history += [
        _event(2, "step.scheduled", cause=1, **_scheduled()),
        _event(3, "step.started", activation="tare#1", attempt=1),
    ]
    seed.commands = []
    return seed


def _file(*entries: dict[str, object]) -> str:
    # JSON text is YAML text too, and json is typed where the YAML writer is not.
    return json.dumps({"entries": list(entries)}, indent=2)


def _check(seed: Seed) -> Counts:
    return check_corpus([("seed.yaml", _file(seed.entry()))], NONE)


def test_seed_entries_are_accepted() -> None:
    empty = _seed()
    empty.id, empty.history, empty.commands = "decide-empty", [], []
    later = _later()
    later.id = "decide-later"
    text = _file(_seed().entry(), later.entry(), empty.entry())
    counts = check_corpus([("seed.yaml", text)], NONE)
    assert (counts.entries, counts.events, counts.commands) == (3, 4, 1)
    assert counts.areas == {"I-SKILL": 3}


@pytest.mark.parametrize("member", ["id", "rules", "reason", "given", "expect"])
def test_missing_member_is_rejected(member: str) -> None:
    entry = _seed().entry()
    del entry[member]
    with pytest.raises(CorpusError, match=rf"entries\.0\.{member}: Field required"):
        check_corpus([("seed.yaml", _file(entry))], NONE)


@pytest.mark.parametrize(("place", "name"), [("", "order"), ("given", "now"), ("expect", "match")])
def test_unknown_member_is_rejected(place: str, name: str) -> None:
    text = _file(_seed().entry())
    opening = f'"{place}": {{' if place else '"entries": [\n    {'
    assert text.count(opening) == 1
    spoiled = text.replace(opening, f'{opening}"{name}": "x", ')
    path = rf"{place}\.{name}" if place else name
    with pytest.raises(CorpusError, match=rf"{path}: Extra inputs are not permitted"):
        check_corpus([("seed.yaml", spoiled)], NONE)


@pytest.mark.parametrize("entry_id", ["seed", "decide", "decide-", "decide-Seed", "static-seed"])
def test_bad_id_is_rejected(entry_id: str) -> None:
    seed = _seed()
    seed.id = entry_id
    with pytest.raises(CorpusError, match=r"id is not kebab-case beginning with `decide-`"):
        _check(seed)


def test_duplicate_id_is_rejected() -> None:
    files = [("a.yaml", _file(_seed().entry())), ("b.yaml", _file(_seed().entry()))]
    with pytest.raises(CorpusError, match=r"b\.yaml: decide-seed: duplicate id, first in a\.yaml"):
        check_corpus(files, NONE)


@pytest.mark.parametrize("rule", ["I-SKILL-0", "I-SKILL-6", "I-SKILL", "i-skill-1", "I-LOOP-1"])
def test_unknown_rule_is_rejected(rule: str) -> None:
    seed = _seed()
    seed.rules = ["I-SKILL-1", rule]
    with pytest.raises(CorpusError, match=rf"rule '{rule}' is not a rule of the semantics"):
        _check(seed)


def test_missing_and_repeated_rules_are_rejected() -> None:
    seed = _seed()
    seed.rules = []
    with pytest.raises(CorpusError, match=r"the entry cites no rule"):
        _check(seed)
    seed.rules = ["I-SKILL-1", "I-SKILL-1"]
    with pytest.raises(CorpusError, match=r"a rule is cited twice"):
        _check(seed)


@pytest.mark.parametrize(
    "reason", ["", "No full stop", "Two lines.\nOf reason.", "Two. Sentences."]
)
def test_reason_not_one_sentence_is_rejected(reason: str) -> None:
    seed = _seed()
    seed.reason = reason
    with pytest.raises(CorpusError, match=r"reason is not one sentence on one line"):
        _check(seed)


def _no_manifest(seed: Seed) -> None:
    seed.manifests = {}


def _bad_name(seed: Seed) -> None:
    seed.manifests["/Skills/tare.yaml"] = TARE


def _other_kind(seed: Seed) -> None:
    seed.manifests["other.yaml"] = _manifest("Policy", "strict", {})


def _invalid_manifest(seed: Seed) -> None:
    del seed.manifests["skills/tare.yaml"]["apiVersion"]


def _number_not_canonical(seed: Seed) -> None:
    seed.manifests["skills/tare.yaml"]["spec"] = {"limit": 2.0}


def _name_not_ascii(seed: Seed) -> None:
    seed.manifests["skills/tare.yaml"]["spec"] = {"größe": 2}


def _changed_process(seed: Seed) -> None:
    seed.manifests["processes/taring.yaml"]["metadata"] = {
        "name": "taring",
        "version": "1.0.0",
        "description": "Changed.",
    }


def _changed_skill(seed: Seed) -> None:
    seed.manifests["skills/tare.yaml"]["metadata"] = {"name": "tare", "version": "1.0.1"}


def _foreign_pin_in_command(seed: Seed) -> None:
    seed.commands[0]["uses"] = PIN | {"version": "1.0.1"}


def _unknown_command(seed: Seed) -> None:
    seed.commands[0]["type"] = "begin-step"


def _invalid_command(seed: Seed) -> None:
    del seed.commands[0]["attempt"]


def _event_for_command(seed: Seed) -> None:
    seed.commands[0]["sequence"] = 2


def _early_cause(seed: Seed) -> None:
    seed.commands[0]["cause"] = 2


def _no_trigger(seed: Seed) -> None:
    seed.history = []


@pytest.mark.parametrize(
    ("spoil", "message"),
    [
        (_no_manifest, r"the entry gives no manifest"),
        (_bad_name, r"manifest name '/Skills/tare\.yaml' is not a lower-case relative path"),
        (_other_kind, r"other\.yaml: kind 'Policy' is not a kind that a run can pin"),
        (_invalid_manifest, r"skills/tare\.yaml: \$: 'apiVersion' is a required property"),
        (_number_not_canonical, r"the number 2\.0 is not in its canonical form"),
        (_name_not_ascii, r"a member name is not ASCII"),
        (_changed_process, r"the process taring is pinned with another digest or version"),
        (_changed_skill, r"tare@\^1\.0 is pinned with another digest or version"),
        (_foreign_pin_in_command, r"command 1: uses is not a pin of the run"),
        (_unknown_command, r"command 1: unknown type 'begin-step'"),
        (_invalid_command, r"command 1 \(schedule-step\): \$: 'attempt' is a required property"),
        (_event_for_command, r"command 1 \(schedule-step\): \$: .*'sequence' was unexpected"),
        (_early_cause, r"command 1: the cause 2 is not between 1 and 1"),
        (_no_trigger, r"commands are expected although the last event is not an external event"),
    ],
)
def test_spoiled_entry_is_rejected(spoil: Callable[[Seed], None], message: str) -> None:
    seed = _seed()
    spoil(seed)
    with pytest.raises(CorpusError, match=message):
        _check(seed)


def _gap(seed: Seed) -> None:
    seed.history[2]["sequence"] = 4


def _second_start(seed: Seed) -> None:
    seed.history.append(_started() | {"sequence": 4})


def _late_start(seed: Seed) -> None:
    del seed.history[0]


def _after_the_end(seed: Seed) -> None:
    seed.history.insert(2, _event(3, "run.completed", cause=1, output={}))
    seed.history[3]["sequence"] = 4


def _no_cause(seed: Seed) -> None:
    del seed.history[1]["cause"]


def _cause_from_outside(seed: Seed) -> None:
    seed.history[2]["cause"] = 1


def _cause_of_itself(seed: Seed) -> None:
    seed.history[1]["cause"] = 2


def _cause_of_an_earlier_reaction(seed: Seed) -> None:
    seed.history.append(_event(4, "step.cancelled", cause=2, activation="tare#1", reason="join"))


def _unknown_event(seed: Seed) -> None:
    seed.history[2]["type"] = "step.begun"


def _invalid_event(seed: Seed) -> None:
    seed.history[2]["activation"] = "tare"


def _foreign_pin_in_event(seed: Seed) -> None:
    seed.history[1]["uses"] = PIN | {"package": "other"}


def _command_after_a_reaction(seed: Seed) -> None:
    del seed.history[2]
    seed.commands = [{"type": "cancel-run", "cause": 2}]


@pytest.mark.parametrize(
    ("spoil", "message"),
    [
        (_gap, r"event 3: the sequence is 4, not 3"),
        (_second_start, r"event 4: run\.started is the first event and no other"),
        (_late_start, r"event 1: run\.started is the first event and no other"),
        (_after_the_end, r"event 4: follows the final event of the run"),
        (_no_cause, r"event 2: step\.scheduled is recorded by a command and needs a cause"),
        (_cause_from_outside, r"event 3: step\.started comes from outside and has no cause"),
        (_cause_of_itself, r"event 2: the cause 2 is not an event of the reaction"),
        (_cause_of_an_earlier_reaction, r"event 4: the cause 2 is not an event of the reaction"),
        (_unknown_event, r"event 3: unknown type 'step\.begun'"),
        (_invalid_event, r"event 3 \(step\.started\): \$\.activation: 'tare' does not match"),
        (_foreign_pin_in_event, r"event 2: uses is not a pin of the run"),
        (_command_after_a_reaction, r"although the last event is not an external event"),
    ],
)
def test_spoiled_history_is_rejected(spoil: Callable[[Seed], None], message: str) -> None:
    seed = _later()
    spoil(seed)
    with pytest.raises(CorpusError, match=message):
        _check(seed)


@pytest.mark.parametrize(
    "scalar", ["yes", "n", "010", "1_000", "0o14", "1e3", "12:30", "2026-05-04", "~", "Null", ".5"]
)
def test_scalar_read_differently_is_rejected(scalar: str) -> None:
    text = _file(_seed().entry()).replace('"A seeded entry."', scalar)
    with pytest.raises(CorpusError, match=rf"can read '{re.escape(scalar)}' differently; quote it"):
        check_corpus([("seed.yaml", text)], NONE)


def test_counts_below_minimums_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"1 entries, fewer than 60") as caught:
        check_corpus([("seed.yaml", _file(_seed().entry()))])
    message = str(caught.value)
    for area in STEP_AREAS:
        cited = 1 if area == "I-SKILL" else 0
        assert f"{cited} entries cite a rule of {area}, fewer than 3" in message
    for area in INTERPRETER_AREAS:
        assert f"0 entries cite a rule of {area}, fewer than 1" in message


def test_empty_corpus_and_empty_file_are_rejected() -> None:
    with pytest.raises(CorpusError, match=r"the corpus holds no files"):
        check_corpus([], NONE)
    with pytest.raises(CorpusError, match=r"seed\.yaml: the file holds no entries"):
        check_corpus([("seed.yaml", _file())], NONE)


def test_unreadable_file_is_rejected() -> None:
    with pytest.raises(CorpusError, match=r"seed\.yaml: not readable as YAML"):
        check_corpus([("seed.yaml", "entries: [")], NONE)
