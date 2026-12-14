"""The rules of triggers in "Further rules of triggers and environments": ``PGV096`` to ``PGV105``.

A trigger type is declared by a package available to the trigger
(``processgrid.core.validator.extensions``), and a ``config`` is checked only against a type that
resolves. The channels and principals of an environment need the context **E**, and are checked for
the triggers and suites of the package of the environment it names
(``processgrid.core.validator.deployment``). ``PGV099`` reads the time of the check and only it.

A cron expression has five fields, each a list of items separated by ``,``; an item is ``*``, a
number or a range ``a-b``, and ``*`` or a range may be followed by a step ``/n``. A field that is
not of that form, which the schema's pattern leaves open, is reported by ``PGV098`` as well.
"""

import re
from collections.abc import Iterator
from datetime import datetime, timedelta
from fractions import Fraction

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Fix, Replacement, Span, child
from processgrid.core.validator.context import Context
from processgrid.core.validator.deployment import (
    channels_of,
    checked,
    of_package,
    principals,
)
from processgrid.core.validator.extensions import (
    available,
    closest,
    is_record,
    type_root,
    validate,
)
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest, Resolved
from processgrid.core.validator.rules.connections import configuration_findings
from processgrid.core.validator.values import member, spec_of, text
from processgrid.core.validator.zones import ZONES

FIELDS = (
    ("minute", 0, 59),
    ("hour", 0, 23),
    ("day of the month", 1, 31),
    ("month", 1, 12),
    ("day of the week", 0, 6),
)
"""The fields of a cron expression, in order, each with its range."""

_ITEM = re.compile(r"(?:(\*)|([0-9]+)|([0-9]+)-([0-9]+))(?:/([0-9]+))?")

TASK_EVENTS = frozenset({"task-created", "task-overdue", "task-answered"})
"""The lifecycle events of the tasks of ``human`` steps."""

EVERY_RUN = frozenset({"run-started"})
"""The lifecycle events that every run of a process produces."""


def _triggers(context: Context, kind: str) -> Iterator[tuple[Manifest, JsonObject]]:
    """Yield every trigger of the type ``kind``, with its ``spec``."""
    for manifest in context.manifests:
        spec = spec_of(manifest)
        if manifest.kind == "Trigger" and spec.get("type") == kind:
            yield manifest, spec


def _named_channels(context: Context, manifest: Manifest) -> Iterator[tuple[str, str, str, str]]:
    """Yield each channel ``manifest`` names: its pointer, the channel, and the kind and name.

    The kind and the name are those of the process or agent the channel belongs to.
    """
    spec = spec_of(manifest)
    if manifest.kind == "Trigger":
        # The schema requires both of a trigger's target.
        target = member(spec, "target")
        yield "/spec/target/channel", str(target["channel"]), "Process", str(target["process"])
    else:
        channel = text(member(spec, "baseline"), "channel")
        uses = context.target(manifest, "/spec/target/uses")
        if channel is not None and uses is not None:
            yield "/spec/baseline/channel", channel, uses.kind, uses.name


@rule("PGV096", needs=["environment"])
def channel_missing(context: Context) -> Iterator[Finding]:
    """Report a channel that a trigger or a suite names and that the environment does not have.

    Only a process or agent that the environment has channels for is checked: one it has none
    for is not deployed there.
    """
    for environment in checked(context):
        for kind in ("Trigger", "EvalSuite"):
            for manifest in of_package(context, environment, kind):
                for pointer, channel, of, name in _named_channels(context, manifest):
                    channels = channels_of(context, environment, of, name)
                    if channels and channel not in channels:
                        yield Finding(
                            source=manifest.source,
                            pointer=pointer,
                            message=f"The environment has no channel '{channel}' for '{name}'.",
                            fix=f"Name an existing channel: {', '.join(channels)}.",
                        )


@rule("PGV097")
def time_zone_unknown(context: Context) -> Iterator[Finding]:
    """Report a ``timeZone`` that is not a zone of the IANA time zone database."""
    for manifest, spec in _triggers(context, "schedule"):
        zone = text(spec, "timeZone")
        if zone is None or zone in ZONES:
            continue
        nearest = closest(zone, sorted(ZONES))
        replacement = None if nearest is None else Replacement("/spec/timeZone", nearest)
        suggestion = f" such as '{nearest}'" if nearest is not None else " such as 'Europe/Lisbon'"
        yield Finding(
            source=manifest.source,
            pointer="/spec/timeZone",
            message=f"'{zone}' is not a zone of the IANA time zone database.",
            fix=Fix(f"Name a zone{suggestion}.", replacement),
        )


def item_problem(item: str, low: int, high: int) -> str | None:
    """Return what is wrong with one item of a cron field of the range ``low`` to ``high``."""
    match = _ITEM.fullmatch(item)
    if match is None:
        return f"'{item}' is not *, a number or a range, with an optional step"
    _, number, start, end, step = match.groups()
    if number is not None and step is not None:
        return f"'{item}' has a step after a number; only * or a range takes a step"
    if step is not None and int(step) == 0:
        return f"'{item}' has the step zero"
    values = [int(v) for v in (number, start, end) if v is not None]
    outside = [value for value in values if not low <= value <= high]
    if outside:
        return f"'{item}' has {outside[0]}, outside {low}-{high}"
    if start is not None and int(start) > int(end):
        return f"'{item}' has its higher end first"
    return None


def cron_problems(cron: str) -> Iterator[tuple[int, int, str, str]]:
    """Yield each wrong field of ``cron``: its span, its name and why it is wrong."""
    position = 0
    # The schema's pattern gives five fields separated by single spaces.
    fields = cron.split(" ")  # pragma: no mutate - with five fields, any split finds the same
    for field, (name, low, high) in zip(fields, FIELDS, strict=True):  # pragma: no mutate - five
        for item in field.split(","):
            problem = item_problem(item, low, high)
            if problem is not None:
                yield position, position + len(field), name, problem
                break
        position += len(field) + 1


@rule("PGV098")
def cron_field_out_of_range(context: Context) -> Iterator[Finding]:
    """Report a field of a cron expression that is outside its range or not of its form."""
    for manifest, spec in _triggers(context, "schedule"):
        cron = text(member(spec, "schedule"), "cron")
        for start, end, name, problem in cron_problems(cron) if cron is not None else ():
            low, high = next((lo, hi) for field, lo, hi in FIELDS if field == name)
            yield Finding(
                source=manifest.source,
                pointer="/spec/schedule/cron",
                message=f"The field {name} of the cron expression {cron!r} is wrong: {problem}.",
                fix=f"Write the field within {low}-{high}.",
                span=Span(start, end),
            )


_TIME = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(\.[0-9]+)?"
    r"(?:Z|([+-])([0-9]{2}):([0-9]{2}))"
)
"""An RFC 3339 date and time with an offset, as the schema of a ``once`` schedule admits it."""


def _days(year: int, month: int, day: int) -> int:
    """Return the days from 1970-01-01 to a day of the proleptic Gregorian calendar, any year."""
    shifted = year - 1 if month <= 2 else year
    era = shifted // 400
    of_era = shifted - era * 400
    of_year = (153 * (month - 3 if month > 2 else month + 9) + 2) // 5 + day - 1
    return era * 146097 + of_era * 365 + of_era // 4 - of_era // 100 + of_year - 719468


def instant(written: str) -> Fraction:
    """Return the instant of an RFC 3339 date and time with an offset, in seconds since 1970 UTC.

    The schema admits years 0000 to 9999 and offsets of either sign, which a ``datetime`` cannot
    always hold, so the instant is counted exactly. A leap second, ``23:59:60``, is the instant
    after ``23:59:59``; a fraction is kept whole.
    """
    found = _TIME.fullmatch(written)
    if found is None:
        raise ValueError(f"{written!r} is not an RFC 3339 date and time with an offset")
    year, month, day, hour, minute, second = (int(found[n]) for n in range(1, 7))
    local = _days(year, month, day) * 86400 + hour * 3600 + minute * 60 + second
    fraction = Fraction(found[7]) if found[7] else Fraction(0)
    sign = -1 if found[8] == "-" else 1
    offset = sign * (int(found[9] or 0) * 3600 + int(found[10] or 0) * 60)
    return local + fraction - offset


def _instant_of(now: datetime) -> Fraction:
    """Return the instant of the time of the check, in seconds since 1970 UTC; naive is UTC."""
    offset = (now.utcoffset() or timedelta(0)) // timedelta(microseconds=1)
    seconds = _days(now.year, now.month, now.day) * 86400 + now.hour * 3600 + now.minute * 60
    return Fraction((seconds + now.second) * 1_000_000 + now.microsecond - offset, 1_000_000)


@rule("PGV099", needs=["now"], severity="warning")
def once_in_the_past(context: Context) -> Iterator[Finding]:
    """Report a ``once`` schedule whose ``at`` does not lie after the time of the check."""
    now = context.now
    if now is None:
        return
    current = _instant_of(now)
    for manifest, spec in _triggers(context, "schedule"):
        at = text(member(spec, "schedule"), "at")
        if at is not None and instant(at) <= current:
            yield Finding(
                source=manifest.source,
                pointer="/spec/schedule/at",
                message=f"The only firing at {at} has passed; the trigger never fires.",
                fix="Give a time in the future, or remove the trigger.",
            )


def step_kinds(graph: JsonValue) -> dict[str, str]:
    """Return the kind of every step of a graph, those of its bodies and branches included."""
    found: dict[str, str] = {}
    for identifier, step in member(graph, "steps").items():
        kind = str(text(step, "kind"))
        found.setdefault(identifier, kind)
        if kind == "map":
            found = {**step_kinds(member(step, "body")), **found}
        for branch in member(step, "branches").values():
            found = {**step_kinds(branch), **found}
    return found


@rule("PGV100")
def state_step_unknown(context: Context) -> Iterator[Finding]:
    """Report a step of a ``state`` trigger that its process does not have, or not as a human step.

    The trigger watches every version of the process: an identifier is a step of the process when
    it is a step of one of them.
    """
    for manifest, spec in _triggers(context, "state"):
        reference = next(r for r in context.references(manifest) if r.pointer == "/spec/process")
        resolution = context.resolve(manifest, reference)
        if not isinstance(resolution, Resolved):
            continue
        kinds: dict[str, set[str]] = {}
        for version in resolution.manifests:
            for identifier, kind in step_kinds(spec_of(version)).items():
                kinds.setdefault(identifier, set()).add(kind)
        events = spec.get("events")
        tasks = isinstance(events, list) and any(event in TASK_EVENTS for event in events)
        process = reference.name
        candidates = ", ".join(sorted(kinds))
        steps = spec.get("steps")
        for index, written in enumerate(steps if isinstance(steps, list) else []):
            identifier = str(written)
            if identifier not in kinds:
                reason = f"The process '{process}' has no step '{identifier}'."
            elif tasks and "human" not in kinds[identifier]:
                reason = f"'{identifier}' is not a human step, and only a human step has tasks."
            else:
                continue
            yield Finding(
                source=manifest.source,
                pointer=f"/spec/steps/{index}",
                message=reason,
                fix=f"Name a step of '{process}': {candidates}.",
            )


@rule("PGV101", severity="warning")
def state_starts_itself(context: Context) -> Iterator[Finding]:
    """Report a ``state`` trigger that starts its process on an event every run of it produces.

    A trigger with a ``filter`` is not reported: the filter may let the event pass only sometimes.
    """
    for manifest, spec in _triggers(context, "state"):
        process = text(spec, "process")
        target = text(member(spec, "target"), "process")
        events = spec.get("events")
        every = isinstance(events, list) and any(event in EVERY_RUN for event in events)
        if process == target and every and "filter" not in spec:
            yield Finding(
                source=manifest.source,
                pointer="/spec/target",
                message=f"The trigger starts a run of '{process}' on every run of it; runs would"
                " start without end.",
                fix="Filter the event, or target another process.",
            )


@rule("PGV102")
def trigger_type_undeclared(context: Context) -> Iterator[Finding]:
    """Report the ``channel`` of a ``channel`` trigger that no available package declares."""
    for manifest, spec in _triggers(context, "channel"):
        declared = available(context, manifest, "triggerTypes")
        name = str(spec.get("channel"))
        if declared is not None and name not in declared:
            yield Finding(
                source=manifest.source,
                pointer="/spec/channel",
                message=f"No available package declares the trigger type '{name}'.",
                fix=f"Depend on the package that declares '{name}'.",
            )


@rule("PGV103")
def trigger_config_invalid(context: Context) -> Iterator[Finding]:
    """Report a ``config`` of a ``channel`` trigger that is not valid for its trigger type.

    A ``config`` that is left out is ``{}``, and its violations are reported at ``/spec``.
    """
    for manifest, spec in _triggers(context, "channel"):
        name = str(spec.get("channel"))
        declaration = (available(context, manifest, "triggerTypes") or {}).get(name)
        if declaration is None:
            continue
        left_out = "config" not in spec
        value = {} if left_out else spec["config"]
        problems = validate(
            context, declaration.holder, child(declaration.pointer, "config"), value
        )
        yield from configuration_findings(
            manifest,
            problems or (),
            at="/spec/config",
            left_out="/spec" if left_out else None,
            what=f"'{name}'",
        )


@rule("PGV104")
def context_not_a_record(context: Context) -> Iterator[Finding]:
    """Report a declared trigger type whose context schema is not a record."""
    for manifest in context.manifests:
        # Only a descriptor declares trigger types.
        declared = member(spec_of(manifest), "triggerTypes")
        for name in declared:
            pointer = child(child("/spec/triggerTypes", name), "context")
            root = type_root(context, manifest, pointer)
            if root is not None and not is_record(root.schema):
                yield Finding(
                    source=manifest.source,
                    pointer=pointer,
                    message=f"The context of the trigger type '{name}' is not a record.",
                    fix="Write the context as an object with properties.",
                )


@rule("PGV105", needs=["environment"])
def manual_principal_unknown(context: Context) -> Iterator[Finding]:
    """Report a user or group in the ``allowed`` of a ``manual`` trigger that does not exist."""
    for environment in checked(context):
        existing = principals(context, environment)
        for manifest in of_package(context, environment, "Trigger"):
            allowed = spec_of(manifest).get("allowed")
            for index, principal in enumerate(allowed if isinstance(allowed, list) else []):
                if principal not in existing:
                    yield Finding(
                        source=manifest.source,
                        pointer=f"/spec/allowed/{index}",
                        message=f"{principal} does not exist in the environment"
                        f" '{environment.name}'.",
                        fix="Name an existing user or group.",
                    )
