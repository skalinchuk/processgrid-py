"""The rules of suites in "Further rules of suites and policies": ``PGV107`` to ``PGV113``.

The dataset of a suite is a file of its package, **P**, in JSON Lines: UTF-8 text in which every
line holds one JSON object and ends with a line feed. A dataset that cannot be read so
(``PGV107``) is checked no further; a record that its schema rejects (``PGV108``) takes part in no
other rule. A dataset whose file does not resolve is the subject of ``PGV018`` and ``PGV019``.

The input and expected output of a record are checked against the types of the target the suite
names, where the reference resolves; a type that is not a profile schema, or that refers to a
schema file that cannot be used, is not used. A value that would have to match a ``pattern`` whose
program is beyond the bound of this engine is not decided, and not reported: the pattern is
portable, and only this engine cannot match it.
"""

from collections.abc import Iterator
from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel.validity import Declared
from processgrid.core.diagnostics import child
from processgrid.core.documents import Parsed, read_json
from processgrid.core.schema.regex import PatternTooLargeError
from processgrid.core.validator.context import Context
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Found, Manifest
from processgrid.core.validator.scope import signature

DATASET = "/spec/dataset"
"""Where every rule of a dataset is reported."""

RECORD = "schemas/evals/record.schema.json"
"""The schema of a record of a dataset."""

_ISO_4217 = (
    "AED AFN ALL AMD ANG AOA ARS AUD AWG AZN BAM BBD BDT BGN BHD "
    "BIF BMD BND BOB BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE CHF "
    "CHW CLF CLP CNY COP COU CRC CUC CUP CVE CZK DJF DKK DOP DZD "
    "EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GNF GTQ GYD HKD "
    "HNL HTG HUF IDR ILS INR IQD IRR ISK JMD JOD JPY KES KGS KHR "
    "KMF KPW KRW KWD KYD KZT LAK LBP LKR LRD LSL LYD MAD MDL MGA "
    "MKD MMK MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO "
    "NOK NPR NZD OMR PAB PEN PGK PHP PKR PLN PYG QAR RON RSD RUB "
    "RWF SAR SBD SCR SDG SEK SGD SHP SLE SLL SOS SRD SSP STN SVC "
    "SYP SZL THB TJS TMT TND TOP TRY TTD TWD TZS UAH UGX USD USN "
    "UYI UYU UYW UZS VED VES VND VUV WST XAF XAG XAU XBA XBB XBC "
    "XBD XCD XCG XDR XOF XPD XPF XPT XSU XTS XUA XXX YER ZAR ZMW "
    "ZWG ZWL"
)
CURRENCIES = frozenset(_ISO_4217.split())
"""The alphabetic codes that ISO 4217 assigns (its list one, with the funds and the codes of
precious metals, testing and no currency)."""


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _spec(manifest: Manifest) -> JsonObject:
    return _object(manifest.value["spec"])


def _suites(context: Context) -> Iterator[Manifest]:
    return (manifest for manifest in context.manifests if manifest.kind == "EvalSuite")


@dataclass(frozen=True, slots=True)
class Dataset:
    """A dataset read: each line's number and value, or why it is not JSON Lines."""

    lines: tuple[tuple[int, JsonValue], ...] = ()
    problem: str | None = None


def _lines(content: bytes) -> Dataset:
    try:
        text = content.decode()
    except UnicodeDecodeError:
        return Dataset(problem="is not UTF-8 text")
    if not text:
        return Dataset(problem="holds no record")
    if not text.endswith("\n"):
        return Dataset(problem="does not end its last line with a line feed")
    lines: list[tuple[int, JsonValue]] = []
    for number, line in enumerate(text[:-1].split("\n"), start=1):
        if not line.strip():
            return Dataset(problem=f"has the empty line {number}")
        reading = read_json(line.encode())
        if not isinstance(reading, Parsed):
            return Dataset(problem=f"holds no JSON value on line {number}")
        lines.append((number, reading.value))
    return Dataset(tuple(lines))


def dataset(context: Context, manifest: Manifest) -> Dataset | None:
    """Return the dataset of the suite ``manifest``; ``None`` when its file is not found."""
    if context.world.files_for(manifest.source) is None:
        return None
    path = str(_object(_spec(manifest).get("dataset")).get("file"))
    found = context.resolve_file(manifest, path)
    if not isinstance(found, Found) or found.content is None:
        return None
    content = found.content
    return context.memo((_lines, found.path), lambda: _lines(content))


@rule("PGV107", needs=["files"])
def not_json_lines(context: Context) -> Iterator[Finding]:
    """Report a dataset that is not JSON Lines with at least one record."""
    for manifest in _suites(context):
        found = dataset(context, manifest)
        if found is not None and found.problem is not None:
            yield Finding(
                source=manifest.source,
                pointer=DATASET,
                message=f"The dataset {found.problem}.",
                fix="Write one JSON object per line, at least one.",
            )


def _records(context: Context, manifest: Manifest) -> Iterator[tuple[int, JsonValue, str | None]]:
    """Yield each line of a dataset of JSON Lines, its record and why its schema rejects it."""
    found = dataset(context, manifest)
    for number, value in found.lines if found is not None else ():
        problems = context.schemas.validate(value, RECORD)
        yield number, value, problems[0].message if problems else None


@rule("PGV108", needs=["files"])
def record_invalid(context: Context) -> Iterator[Finding]:
    """Report a record of a dataset that is not valid under the record schema."""
    for manifest in _suites(context):
        for number, _, problem in _records(context, manifest):
            if problem is not None:
                yield Finding(
                    source=manifest.source,
                    pointer=DATASET,
                    message=f"Line {number} of the dataset is not a valid record: {problem}.",
                    fix="Write the record as an object with an id and an input, and nothing else"
                    " but expected and metadata.",
                )


def _valid(context: Context, manifest: Manifest) -> Iterator[tuple[int, JsonObject]]:
    for number, value, problem in _records(context, manifest):
        if problem is None:
            yield number, _object(value)


@rule("PGV109", needs=["files"])
def identifier_repeated(context: Context) -> Iterator[Finding]:
    """Report a record identifier that more than one record of a dataset has."""
    for manifest in _suites(context):
        lines: dict[str, list[int]] = {}
        for number, record in _valid(context, manifest):
            lines.setdefault(str(record["id"]), []).append(number)
        for identifier, numbers in lines.items():
            if len(numbers) > 1:
                yield Finding(
                    source=manifest.source,
                    pointer=DATASET,
                    message=f"The record identifier '{identifier}' is used on lines"
                    f" {', '.join(map(str, numbers))}.",
                    fix="Give each record its own identifier.",
                )


def _declared(context: Context, target: Manifest, member: str) -> Declared | None:
    """Return the type ``member`` of ``target`` to check values against; ``None`` if not used."""
    # An agent's input may be left out, which is the closed, empty object. A target resolves only
    # when its schema accepts it, and that requires an output.
    found = signature(context, target, member)
    return None if found is None else Declared(found)


def _admits(declared: Declared, value: JsonValue) -> bool:
    """Whether ``declared`` admits ``value``, or cannot tell for the bound of this engine."""
    try:
        return declared.admits(value)
    except PatternTooLargeError:
        return True


@rule("PGV110", needs=["files"])
def record_of_other_type(context: Context) -> Iterator[Finding]:
    """Report a record whose input or expected output is not of the types of the target."""
    for manifest in _suites(context):
        target = context.target(manifest, "/spec/target/uses")
        if target is None:
            continue
        types = {member: _declared(context, target, member) for member in ("input", "output")}
        for number, record in _valid(context, manifest):
            for member, kind in (("input", "input"), ("expected", "output")):
                declared = types[kind]
                if member not in record or declared is None or _admits(declared, record[member]):
                    continue
                yield Finding(
                    source=manifest.source,
                    pointer=DATASET,
                    message=f"Line {number}: the {member} is not valid for '{target.name}': it is"
                    f" not a value of its {kind} type.",
                    fix=f"Write the {member} of the record as a value of the {kind} type of"
                    f" '{target.name}'.",
                )


def _judged(manifest: Manifest) -> Iterator[str]:
    """Yield the name of every model-judged metric of the suite ``manifest``."""
    for name, metric in _object(_spec(manifest).get("metrics")).items():
        if _object(metric).get("class") == "model-judged":
            yield name


@rule("PGV111")
def judge_not_prompt(context: Context) -> Iterator[Finding]:
    """Report a model-judged metric whose skill is not a prompt skill."""
    for manifest in _suites(context):
        for name in _judged(manifest):
            pointer = child(child("/spec/metrics", name), "uses")
            skill = context.target(manifest, pointer)
            implementation = {} if skill is None else _object(_spec(skill).get("implementation"))
            if skill is not None and implementation.get("kind") != "prompt":
                yield Finding(
                    source=manifest.source,
                    pointer=pointer,
                    message=f"The model-judged metric '{skill.name}' is not a prompt skill.",
                    fix="Use a prompt skill as the judge of the metric.",
                )


@rule("PGV112")
def judge_missing(context: Context) -> Iterator[Finding]:
    """Report a suite with a model-judged metric but no ``judge``."""
    for manifest in _suites(context):
        if any(_judged(manifest)) and "judge" not in _spec(manifest):
            yield Finding(
                source=manifest.source,
                pointer="/spec",
                message="The suite has a model-judged metric but no judge.",
                fix="Add a judge with a connection of the type model-provider.",
            )


@rule("PGV113")
def currency_not_assigned(context: Context) -> Iterator[Finding]:
    """Report a ``currency`` of ``costPerCase`` that ISO 4217 does not assign."""
    for manifest in _suites(context):
        cost = _object(_object(_spec(manifest).get("budgets")).get("costPerCase"))
        currency = cost.get("currency")
        if isinstance(currency, str) and currency not in CURRENCIES:
            yield Finding(
                source=manifest.source,
                pointer="/spec/budgets/costPerCase/currency",
                message=f"'{currency}' is not a currency code of ISO 4217.",
                fix="Use an ISO 4217 code such as 'EUR'.",
            )
