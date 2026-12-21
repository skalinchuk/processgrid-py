"""The rules of skills, agents, triggers and environments."""

from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest
from tests.unit.validator.kinds_worlds import (
    OUTPUT,
    SCHEMAS,
    agent,
    check,
    code,
    composite,
    context_of,
    element,
    environment,
    package,
    policy,
    process,
    prompt,
    remote,
    said,
    suite,
    trigger,
    where,
)

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Fix, Replacement, Span
from processgrid.core.validator import Environment, World, validate
from processgrid.core.validator.instants import instant
from processgrid.core.validator.registry import rules_of
from processgrid.core.validator.rules import agents, environments, skills, triggers
from processgrid.core.validator.rules.skills import function_problem
from processgrid.core.validator.rules.triggers import (
    cron_problems,
    item_problem,
    step_kinds,
)
from processgrid.core.validator.zones import RELEASE, ZONES

BENCH = Environment("bench")
FORM: JsonObject = {"type": "object", "properties": {}, "additionalProperties": False}


# --- Skills ---------------------------------------------------------------------------------------


def test_an_element_identifier_is_used_once() -> None:
    found = check(
        skills,
        {
            "run.yaml": code("run"),
            "chain.yaml": composite(
                "chain",
                [
                    element("a", "run@^1"),
                    element("b", "run@^1"),
                    element("a", "run@^1"),
                    element("b", "run@^1"),
                ],
            ),
        },
    )
    assert where(found) == [
        ("PGV087", "chain.yaml", "/spec/implementation/steps/2/id"),
        ("PGV087", "chain.yaml", "/spec/implementation/steps/3/id"),
    ]
    assert said(found)[1] == (
        "PGV087",
        "The element identifier 'b' is used again at /spec/implementation/steps/1/id.",
        "Rename one of the elements.",
    )


def test_every_placeholder_names_a_variable_and_every_variable_is_named() -> None:
    variables: JsonValue = {"sample": "${ input.sample }", "unused": "${ 1 }"}
    found = check(
        skills,
        {
            "lab/a.yaml": prompt(
                "a", template="Look at {{ sample }} and {{other}}.", variables=variables
            ),
            "lab/b.yaml": prompt("b", template="{{ x }}"),
            "lab/c.yaml": prompt("c", template={"file": "c.txt"}, variables=variables),
            "lab/d.yaml": prompt("d", template={"file": "missing.txt"}, variables=variables),
            "lab/e.yaml": prompt("e", template={"file": "e.bin"}, variables=variables),
            "lab/f.yaml": prompt("f", template={"file": "f.txt"}),
        },
        files={"lab/c.txt": b"{{sample}} {{ more }}", "lab/e.bin": b"\xff", "lab/f.txt": b"-"},
    )
    assert [(d.code, d.source, d.pointer, d.span) for d in found] == [
        ("PGV088", "lab/a.yaml", "/spec/implementation/template", Span(25, 34)),
        ("PGV089", "lab/a.yaml", "/spec/implementation/variables/unused", None),
        ("PGV088", "lab/b.yaml", "/spec/implementation/template", Span(0, 7)),
        ("PGV088", "lab/c.yaml", "/spec/implementation/template", None),
        ("PGV089", "lab/c.yaml", "/spec/implementation/variables/unused", None),
    ]
    assert said(found)[:3] == [
        (
            "PGV088",
            "The placeholder 'other' names no variable.",
            "Add 'other' to variables, or correct the placeholder: sample, unused.",
        ),
        (
            "PGV089",
            "No placeholder names the variable 'unused'.",
            "Use '{{ unused }}' in the template, or remove the variable.",
        ),
        (
            "PGV088",
            "The placeholder 'x' names no variable.",
            "Add 'x' to variables, or correct the placeholder: none.",
        ),
    ]
    assert found[1].severity == "warning"


@pytest.mark.parametrize(
    ("runtime", "function", "problem"),
    [
        ("python", "lab.skills.run", None),
        ("python", "run", None),
        ("python", "Lab+Run", "'+' does not separate the names of a python function"),
        ("typescript", "run", None),
        ("typescript", "lab.run", "a function of typescript is one name, the name of an export"),
        ("typescript", "lab+run", "a function of typescript is one name, the name of an export"),
        ("java", "lab.Skills.run", None),
        ("java", "Lab+Skills.run", "'+' does not separate the names of a java function"),
        ("java", "run", "it names a method but no class"),
        ("dotnet", "Lab.Skills+Printer.Print", None),
        ("dotnet", "Print", "it names a method but no type"),
        (
            "dotnet",
            "Lab.Printer+Print",
            "the name of the method follows the name of its type after '.'",
        ),
    ],
)
def test_a_function_has_the_form_of_its_runtime(
    runtime: str, function: str, problem: str | None
) -> None:
    assert function_problem(runtime, function) == problem


ARTIFACT: JsonObject = {
    "digest": "sha256:" + "0" * 64,
    "name": "lab-skills",
    "version": "1.0.0",
}


def test_a_function_and_an_artifact_suit_their_runtime() -> None:
    found = check(
        skills,
        {
            "a.yaml": code("a", runtime="typescript", function="lab.run"),
            "b.yaml": code("b", function="lab.run"),
            "c.yaml": code("c", runtime="java", function="run"),
            "d.yaml": code("d", artifact={**ARTIFACT}, source=None),
            "e.yaml": code("e", runtime="typescript", artifact={**ARTIFACT, "module": "m.js"}),
            "f.yaml": code(
                "f",
                runtime="dotnet",
                function="A.B",
                artifact={**ARTIFACT, "module": "m"},
                source=None,
            ),
            "g.yaml": code("g", runtime="java", function="A.b", artifact={**ARTIFACT}, source=None),
        },
    )
    assert where(found) == [
        ("PGV090", "a.yaml", "/spec/implementation/function"),
        ("PGV090", "c.yaml", "/spec/implementation/function"),
        ("PGV120", "d.yaml", "/spec/implementation/artifact"),
        ("PGV119", "e.yaml", "/spec/implementation"),
        ("PGV120", "f.yaml", "/spec/implementation/artifact/module"),
    ]


def test_the_fixes_of_a_function_an_artifact_and_a_source_say_what_to_write() -> None:
    found = check(
        skills,
        {
            "a.yaml": code("a", runtime="java", function="run", source=None),
            "d.yaml": code("d", artifact={**ARTIFACT}, source=None),
            "e.yaml": code("e", runtime="typescript", artifact={**ARTIFACT, "module": "m.js"}),
            "f.yaml": code(
                "f",
                runtime="dotnet",
                function="A.B",
                artifact={**ARTIFACT, "module": "m"},
                source=None,
            ),
        },
    )
    assert said(found) == [
        (
            "PGV119",
            "The code implementation has neither source nor artifact.",
            "Name the code either as files of the package in source or as an artifact with its"
            " digest.",
        ),
        (
            "PGV090",
            "'run' is not a function of the runtime 'java': it names a method but no class.",
            "Name a function in the form of the binary name of a class, '.' and the name of a"
            " method.",
        ),
        (
            "PGV120",
            "An artifact of the runtime 'python' names the module that holds the function, and"
            " this one names none.",
            "Add the entry module of the artifact as module.",
        ),
        (
            "PGV119",
            "The code implementation has both source and artifact.",
            "Name the code either as files of the package in source or as an artifact with its"
            " digest.",
        ),
        (
            "PGV120",
            "An artifact of the runtime 'dotnet' has no module: the function names its type.",
            "Remove module from the artifact.",
        ),
    ]


ADAPTER: JsonObject = {
    "description": "Calls a tool.",
    "configuration": {
        "type": "object",
        "properties": {"operation": {"type": "string"}},
        "required": ["operation"],
        "additionalProperties": False,
    },
}


def test_an_adapter_is_declared_and_its_configuration_valid() -> None:
    found = check(
        skills,
        {
            "lab/processgrid.yaml": package("lab", adapters={"lab/tool": ADAPTER}),
            "lab/a.yaml": remote("a", "lab/tool", configuration={"operation": "book"}),
            "lab/b.yaml": remote("b", "lab/tool", configuration={"operation": 1}),
            "lab/c.yaml": remote("c", "lab/tool"),
            "lab/d.yaml": remote("d", "lab/tol"),
            "free.yaml": remote("free", "lab/tool"),
        },
    )
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV092",
            "free.yaml",
            "/spec/implementation/adapter",
            "No available package declares the adapter 'lab/tool'.",
            Fix("Depend on the package that declares 'lab/tool', or use a declared adapter: none."),
        ),
        (
            "PGV093",
            "lab/b.yaml",
            "/spec/implementation/configuration/operation",
            "The configuration is not valid for the adapter 'lab/tool': Value has the wrong type:"
            ' 1 is not of type "string".',
            Fix("Write the configuration as the schema of the adapter 'lab/tool' requires."),
        ),
        (
            "PGV093",
            "lab/c.yaml",
            "/spec/implementation",
            "The configuration is not valid for the adapter 'lab/tool': Required property is"
            ' missing: the required members ["operation"] are missing.',
            Fix("Write the configuration as the schema of the adapter 'lab/tool' requires."),
        ),
        (
            "PGV092",
            "lab/d.yaml",
            "/spec/implementation/adapter",
            "No available package declares the adapter 'lab/tol'.",
            Fix(
                "Depend on the package that declares 'lab/tol', or use a declared adapter:"
                " lab/tool."
            ),
        ),
    ]


def test_an_adapter_whose_declarations_are_not_known_is_not_checked() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package("lab", dependencies={"tools": "^1"}),
        "lab/d.yaml": remote("d", "lab/tool"),
    }
    assert check(skills, manifests) == []


# --- Agents ---------------------------------------------------------------------------------------


def test_a_skill_is_listed_once_by_an_agent() -> None:
    found = check(
        agents,
        {
            "reader.yaml": agent("reader", skills=["ask@^1", "run@^1", "ask@^2", "run@~1"]),
            "plain.yaml": agent("plain"),
        },
    )
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV094",
            "reader.yaml",
            "/spec/skills/2",
            "'ask' is listed more than once.",
            Fix("Keep one entry for 'ask'."),
        ),
        (
            "PGV094",
            "reader.yaml",
            "/spec/skills/3",
            "'run' is listed more than once.",
            Fix("Keep one entry for 'run'."),
        ),
    ]


# --- Triggers -------------------------------------------------------------------------------------


def cron(name: str, expression: str, **spec: JsonValue) -> JsonObject:
    return trigger(name, "schedule", schedule={"type": "cron", "cron": expression}, **spec)


def once(name: str, at: str) -> JsonObject:
    return trigger(name, "schedule", schedule={"type": "once", "at": at})


def test_a_channel_named_for_a_deployed_process_or_agent_exists_in_the_environment() -> None:
    manifests: dict[str, JsonValue] = {
        "intake.yaml": process("intake"),
        "other.yaml": process("other"),
        "reader.yaml": agent("reader"),
        "bench.yaml": environment(
            "bench",
            channels={
                "processes": {"intake": {"stable": "1.0.0", "next": "1.0.0"}},
                "agents": {"reader": {"stable": "1.0.0"}},
            },
        ),
        "a.yaml": trigger("a", "manual", "intake", "canary"),
        "b.yaml": trigger("b", "manual"),
        "c.yaml": trigger("c", "manual", "other"),
        "d.yaml": suite("d", "reader@^1", baseline={"channel": "canary"}),
        "e.yaml": suite("e", "reader@^1", baseline={"channel": "stable"}),
        "f.yaml": suite("f", "reader@^1"),
        "g.yaml": suite("g", "missing@^1", baseline={"channel": "canary"}),
    }
    found = check(triggers, manifests, environment=BENCH)
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV096",
            "a.yaml",
            "/spec/target/channel",
            "The environment has no channel 'canary' for 'intake'.",
            Fix("Name an existing channel: stable, next."),
        ),
        (
            "PGV096",
            "d.yaml",
            "/spec/baseline/channel",
            "The environment has no channel 'canary' for 'reader'.",
            Fix("Name an existing channel: stable."),
        ),
    ]
    assert check(triggers, manifests) == []


def test_a_time_zone_is_a_zone_of_the_database() -> None:
    found = check(
        triggers,
        {
            "a.yaml": cron("a", "0 6 * * *", timeZone="Europe/Lisbn"),
            "b.yaml": cron("b", "0 6 * * *", timeZone="Qqqqqqq/Zzzzzzzzz"),
            "c.yaml": cron("c", "0 6 * * *", timeZone="Europe/Lisbon"),
            "d.yaml": cron("d", "0 6 * * *"),
        },
    )
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV097",
            "a.yaml",
            "/spec/timeZone",
            "'Europe/Lisbn' is not a zone of the IANA time zone database.",
            Fix(
                "Name a zone such as 'Europe/Lisbon'.",
                Replacement("/spec/timeZone", "Europe/Lisbon"),
            ),
        ),
        (
            "PGV097",
            "b.yaml",
            "/spec/timeZone",
            "'Qqqqqqq/Zzzzzzzzz' is not a zone of the IANA time zone database.",
            Fix("Name a zone such as 'Europe/Lisbon'."),
        ),
    ]


def test_the_zones_are_those_of_a_release_of_the_database() -> None:
    assert RELEASE == "2026f"
    assert {"UTC", "Europe/Lisbon", "America/New_York", "Asia/Kolkata", "Etc/GMT+5"} <= ZONES
    assert "Europe/Lisbn" not in ZONES
    assert len(ZONES) == 598


@pytest.mark.parametrize(
    ("item", "low", "high", "problem"),
    [
        ("*", 0, 59, None),
        ("0", 0, 59, None),
        ("59", 0, 59, None),
        ("1-5", 0, 59, None),
        ("5-5", 0, 59, None),
        ("*/5", 0, 59, None),
        ("1-9/2", 0, 59, None),
        ("*/", 0, 59, "'*/' is not *, a number or a range, with an optional step"),
        ("", 0, 59, "'' is not *, a number or a range, with an optional step"),
        ("5/2", 0, 59, "'5/2' has a step after a number; only * or a range takes a step"),
        ("*/0", 0, 59, "'*/0' has the step zero"),
        ("*/1", 0, 59, None),
        ("60", 0, 59, "'60' has 60, outside 0-59"),
        ("0", 1, 31, "'0' has 0, outside 1-31"),
        ("70-80", 0, 59, "'70-80' has 70, outside 0-59"),
        ("1-80", 0, 59, "'1-80' has 80, outside 0-59"),
        ("5-1", 0, 59, "'5-1' has its higher end first"),
    ],
)
def test_an_item_of_a_cron_field_is_a_star_a_number_or_a_range(
    item: str, low: int, high: int, problem: str | None
) -> None:
    assert item_problem(item, low, high) == problem


def test_each_wrong_field_of_a_cron_expression_is_found_once() -> None:
    assert list(cron_problems("0 6 * * 1-5")) == []
    assert list(cron_problems("61,99 24 0 1,13 7")) == [
        (0, 5, "minute", "'61' has 61, outside 0-59"),
        (6, 8, "hour", "'24' has 24, outside 0-23"),
        (9, 10, "day of the month", "'0' has 0, outside 1-31"),
        (11, 15, "month", "'13' has 13, outside 1-12"),
        (16, 17, "day of the week", "'7' has 7, outside 0-6"),
    ]


def test_a_cron_expression_has_its_fields_in_range() -> None:
    found = check(
        triggers,
        {
            "a.yaml": cron("a", "0 25 * * *"),
            "b.yaml": once("b", "2999-01-01T00:00:00Z"),
            "c.yaml": trigger("c", "schedule", schedule={"type": "interval", "interval": "1h"}),
        },
    )
    assert [(d.code, d.source, d.pointer, d.message, d.fix, d.span) for d in found] == [
        (
            "PGV098",
            "a.yaml",
            "/spec/schedule/cron",
            "The field hour of the cron expression '0 25 * * *' is wrong: '25' has 25, outside"
            " 0-23.",
            Fix("Write the field within 0-23."),
            Span(2, 4),
        )
    ]


def test_a_time_is_read_with_its_offset_a_leap_second_and_a_fraction() -> None:
    def seconds(when: datetime) -> Fraction:
        return Fraction(
            (when - datetime(1970, 1, 1, tzinfo=UTC)) // timedelta(microseconds=1), 10**6
        )

    assert instant("1970-01-01T00:00:00Z") == 0
    assert instant("2026-01-02T03:04:05Z") == seconds(datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
    assert instant("2026-06-30T23:59:60Z") == seconds(datetime(2026, 7, 1, tzinfo=UTC))
    assert instant("2026-06-30T23:59:60.5+01:00") == seconds(
        datetime(2026, 6, 30, 23, 0, 0, tzinfo=UTC)
    ) + Fraction(1, 2)
    assert instant("2026-01-02T03:04:05.1234567-02:00") == seconds(
        datetime(2026, 1, 2, 5, 4, 5, tzinfo=UTC)
    ) + Fraction(1234567, 10**7)
    assert instant("2024-02-29T12:30:00+05:30") == seconds(datetime(2024, 2, 29, 7, 0, tzinfo=UTC))
    assert instant("2026-03-01T00:00:00Z") - instant("2026-02-28T00:00:00Z") == 86400
    # Years that a datetime cannot hold are counted all the same.
    assert instant("0000-03-01T00:00:00Z") - instant("0000-02-29T00:00:00Z") == 86400
    assert instant("0001-01-01T00:00:00Z") - instant("0000-12-31T00:00:00Z") == 86400
    assert (
        instant("9999-12-31T23:59:60Z")
        == seconds(datetime(9999, 12, 31, 23, 59, 59, tzinfo=UTC)) + 1
    )
    with pytest.raises(ValueError, match="'2026-01-02' is not an RFC 3339 date and time"):
        instant("2026-01-02")


def test_a_single_firing_lies_after_the_time_of_the_check() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": once("a", "2026-01-01T00:00:00Z"),
        "b.yaml": once("b", "2026-01-01T00:00:01Z"),
        "c.yaml": once("c", "2025-12-31T23:59:59Z"),
        "d.yaml": cron("d", "0 6 * * *"),
    }
    found = check(triggers, manifests, now=datetime(2026, 1, 1, tzinfo=UTC))
    assert [(d.code, d.severity, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV099",
            "warning",
            "a.yaml",
            "/spec/schedule/at",
            "The only firing at 2026-01-01T00:00:00Z has passed; the trigger never fires.",
            Fix("Give a time in the future, or remove the trigger."),
        ),
        (
            "PGV099",
            "warning",
            "c.yaml",
            "/spec/schedule/at",
            "The only firing at 2025-12-31T23:59:59Z has passed; the trigger never fires.",
            Fix("Give a time in the future, or remove the trigger."),
        ),
    ]
    # A time without an offset is read as UTC.
    naive = check(triggers, manifests, now=datetime(2026, 1, 1, 0, 0, 1))
    assert where(naive) == [
        ("PGV099", "a.yaml", "/spec/schedule/at"),
        ("PGV099", "b.yaml", "/spec/schedule/at"),
        ("PGV099", "c.yaml", "/spec/schedule/at"),
    ]
    assert check(triggers, manifests) == []
    assert list(triggers.once_in_the_past(context_of(manifests))) == []


def test_a_day_is_counted_across_every_cycle_of_the_calendar() -> None:
    epoch = date(1970, 1, 1).toordinal()
    for year in (1, 99, 100, 101, 399, 400, 401, 799, 800, 1600, 1700, 1900, 2000, 2100, 9999):
        for month, day in ((1, 1), (2, 28), (3, 1), (12, 31)):
            written = f"{year:04d}-{month:02d}-{day:02d}T00:00:00Z"
            assert instant(written) == (date(year, month, day).toordinal() - epoch) * 86400


def test_the_time_of_the_check_counts_its_minutes_and_microseconds() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": once("a", "2026-01-01T10:30:15.000250Z"),
        "b.yaml": once("b", "2026-01-01T10:30:15.000251Z"),
    }
    now = datetime(2026, 1, 1, 10, 30, 15, 250, tzinfo=UTC)
    assert [d.source for d in check(triggers, manifests, now=now)] == ["a.yaml"]


def test_a_single_firing_is_compared_at_any_year_and_offset() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": once("a", "0000-01-01T00:00:00Z"),
        "b.yaml": once("b", "9999-12-31T23:59:60Z"),
        "c.yaml": once("c", "2026-01-01T01:00:00+01:00"),
        "d.yaml": once("d", "2026-01-01T01:00:00.000001+01:00"),
    }
    one = datetime(2026, 1, 1, 1, 0, tzinfo=timezone(timedelta(hours=1)))
    found = check(triggers, manifests, now=one)
    assert [(d.code, d.source) for d in found] == [("PGV099", "a.yaml"), ("PGV099", "c.yaml")]
    naive = check(triggers, manifests, now=datetime(2026, 1, 1))
    assert [(d.code, d.source) for d in naive] == [("PGV099", "a.yaml"), ("PGV099", "c.yaml")]
    early = check(triggers, manifests, now=datetime(2025, 12, 31, 23, 59, 59, 999999, tzinfo=UTC))
    assert [(d.code, d.source) for d in early] == [("PGV099", "a.yaml")]


@pytest.mark.parametrize(
    ("now", "at", "passed"),
    [
        ("2026-01-01T00:00:00.000000900Z", "2026-01-01T00:00:00.000000100Z", True),
        ("2026-01-01T00:00:00.000000100Z", "2026-01-01T00:00:00.000000100Z", True),
        ("2026-01-01T00:00:00.000000100Z", "2026-01-01T00:00:00.000000101Z", False),
        ("2026-06-30T23:59:60Z", "2026-06-30T23:59:59.9Z", True),
        ("2026-06-30T23:59:60Z", "2026-06-30T23:59:60Z", True),
        ("2026-06-30T23:59:60Z", "2026-06-30T23:59:60.1Z", False),
        ("0000-01-01T00:00:00Z", "0000-01-01T00:00:00Z", True),
        ("0000-01-01T00:00:00Z", "0000-01-01T00:00:01Z", False),
    ],
)
def test_the_time_of_the_check_of_a_case_is_compared_exactly(
    now: str, at: str, passed: bool
) -> None:
    world = World.from_case({"manifests": {"a.yaml": once("a", at)}, "now": now})
    found = [d.code for d in validate(world, SCHEMAS, rules_of(triggers))]
    assert ("PGV099" in found) is passed


def human(*assignees: str, **more: JsonValue) -> JsonObject:
    return {"kind": "human", "title": "Review.", "form": FORM, "assignees": list(assignees), **more}


def graph(*steps: tuple[str, JsonObject]) -> JsonObject:
    """Return a graph of ``steps`` run in order, then an end."""
    found: JsonObject = {}
    names = [name for name, _ in steps] + ["done"]
    for index, (name, step) in enumerate(steps):
        found[name] = {**step, "next": names[index + 1]}
    found["done"] = {"kind": "end", "output": {}}
    return {"start": names[0], "steps": found}


def nested(version: str, outer: str) -> JsonObject:
    """Return the process ``intake`` with a human step, a map step and a parallel step."""
    spec: JsonObject = {
        "input": OUTPUT,
        "output": OUTPUT,
        **graph(
            (
                "review",
                human("user:a") if outer == "human" else {"kind": "skill", "uses": "run@^1"},
            ),
            (
                "each",
                {
                    "kind": "map",
                    "items": "${ [] }",
                    "concurrency": 2,
                    "body": graph(("check", human("user:b"))),
                },
            ),
            (
                "both",
                {
                    "kind": "parallel",
                    "branches": {
                        "left": graph(("ask", human("user:c")), ("review", human("user:a")))
                    },
                },
            ),
        ),
    }
    return {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Process",
        "metadata": {"name": "intake", "version": version},
        "spec": spec,
    }


def test_the_steps_of_a_graph_include_those_of_bodies_and_branches() -> None:
    assert step_kinds(nested("1.0.0", "skill")["spec"]) == {
        "review": "skill",
        "each": "map",
        "check": "human",
        "both": "parallel",
        "ask": "human",
        "done": "end",
    }
    assert step_kinds({}) == {}


def state(name: str, events: list[str], *steps: str, **more: JsonValue) -> JsonObject:
    spec: dict[str, JsonValue] = {"process": "intake", "events": list(events), **more}
    if steps:
        spec["steps"] = list(steps)
    return trigger(name, "state", "notify", **spec)


def test_a_step_a_state_trigger_watches_is_a_step_of_its_process() -> None:
    found = check(
        triggers,
        {
            "one.yaml": nested("1.0.0", "skill"),
            "two.yaml": nested("2.0.0", "human"),
            "a.yaml": state("a", ["task-created"], "review", "check", "each", "nothing"),
            "b.yaml": state("b", ["step-completed"], "each", "nothing"),
            "c.yaml": state("c", ["task-answered", "run-failed"]),
            "d.yaml": state("d", ["step-failed"], "nothing", process="missing"),
        },
    )
    candidates = "ask, both, check, done, each, review"
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV100",
            "a.yaml",
            "/spec/steps/2",
            "'each' is not a human step, and only a human step has tasks.",
            Fix(f"Name a step of 'intake': {candidates}."),
        ),
        (
            "PGV100",
            "a.yaml",
            "/spec/steps/3",
            "The process 'intake' has no step 'nothing'.",
            Fix(f"Name a step of 'intake': {candidates}."),
        ),
        (
            "PGV100",
            "b.yaml",
            "/spec/steps/1",
            "The process 'intake' has no step 'nothing'.",
            Fix(f"Name a step of 'intake': {candidates}."),
        ),
    ]


def test_a_state_trigger_does_not_start_its_process_on_every_run_of_it() -> None:
    found = check(
        triggers,
        {
            "intake.yaml": process("intake"),
            "a.yaml": trigger("a", "state", process="intake", events=["run-failed", "run-started"]),
            "b.yaml": trigger(
                "b", "state", process="intake", events=["run-started"], filter="${ true }"
            ),
            "c.yaml": trigger("c", "state", process="intake", events=["run-failed"]),
            "d.yaml": trigger("d", "state", "other", process="intake", events=["run-started"]),
        },
    )
    assert [(d.code, d.severity, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV101",
            "warning",
            "a.yaml",
            "/spec/target",
            "The trigger starts a run of 'intake' on every run of it; runs would start without"
            " end.",
            Fix("Filter the event, or target another process."),
        )
    ]


MENTION: JsonObject = {
    "description": "A mention.",
    "config": {
        "type": "object",
        "properties": {"room": {"type": "string"}},
        "required": ["room"],
        "additionalProperties": False,
    },
    "context": {"type": "object", "properties": {}, "additionalProperties": True},
}


def channel(name: str, kind: str, **spec: JsonValue) -> JsonObject:
    return trigger(name, "channel", channel=kind, **spec)


def test_a_channel_trigger_has_a_declared_type_and_a_valid_config() -> None:
    found = check(
        triggers,
        {
            "lab/processgrid.yaml": package("lab", triggerTypes={"lab/mention": MENTION}),
            "lab/a.yaml": channel("a", "lab/mention", config={"room": "bench"}),
            "lab/b.yaml": channel("b", "lab/mention", config={"room": 1}),
            "lab/c.yaml": channel("c", "lab/mention"),
            "lab/d.yaml": channel("d", "lab/mentoin"),
        },
    )
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV103",
            "lab/b.yaml",
            "/spec/config/room",
            "The configuration is not valid for 'lab/mention': Value has the wrong type: 1 is not"
            ' of type "string".',
            Fix("Write the configuration as the schema of 'lab/mention' requires."),
        ),
        (
            "PGV103",
            "lab/c.yaml",
            "/spec",
            "The configuration is not valid for 'lab/mention': Required property is missing:"
            ' the required members ["room"] are missing.',
            Fix("Write the configuration as the schema of 'lab/mention' requires."),
        ),
        (
            "PGV102",
            "lab/d.yaml",
            "/spec/channel",
            "No available package declares the trigger type 'lab/mentoin'.",
            Fix("Depend on the package that declares 'lab/mentoin'."),
        ),
    ]
    unknown: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package("lab", dependencies={"tools": "^1"}),
        "lab/d.yaml": channel("d", "lab/mentoin"),
    }
    assert check(triggers, unknown) == []


def test_the_context_of_a_trigger_type_is_a_record() -> None:
    declared: JsonObject = {
        "lab/map": {**MENTION, "context": {"type": "object", "additionalProperties": FORM}},
        "lab/fine": MENTION,
        "lab/filed": {**MENTION, "context": {"$ref": "missing.schema.json"}},
    }
    found = check(
        triggers,
        {"lab/processgrid.yaml": package("lab", triggerTypes=declared), "lab/s.yaml": code()},
        files={},
    )
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV104",
            "lab/processgrid.yaml",
            "/spec/triggerTypes/lab~1map/context",
            "The context of the trigger type 'lab/map' is not a record.",
            Fix("Write the context as an object with properties."),
        )
    ]


def test_every_principal_allowed_to_start_a_run_exists() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package("lab"),
        "lab/bench.yaml": environment("bench", principals=["user:a", "group:g"]),
        "lab/a.yaml": trigger("a", "manual", allowed=["user:a", "user:b", "group:g", "group:h"]),
        "lab/b.yaml": trigger("b", "manual"),
        "other/processgrid.yaml": package("other"),
        "other/c.yaml": trigger("c", "manual", allowed=["user:b"]),
    }
    found = check(triggers, manifests, environment=BENCH)
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == [
        (
            "PGV105",
            "lab/a.yaml",
            "/spec/allowed/1",
            "user:b does not exist in the environment 'bench'.",
            Fix("Name an existing user or group."),
        ),
        (
            "PGV105",
            "lab/a.yaml",
            "/spec/allowed/3",
            "group:h does not exist in the environment 'bench'.",
            Fix("Name an existing user or group."),
        ),
    ]


# --- Environments ---------------------------------------------------------------------------------


DRIFT: JsonObject = {"suite": "s", "metrics": ["m"], "window": "1d", "maxDrift": Decimal("0.1")}


@pytest.mark.parametrize(
    ("capture", "reported"),
    [
        (None, False),
        ({}, False),
        ({"inputs": "full", "outputs": "full"}, False),
        ({"inputs": "digest"}, True),
        ({"outputs": "none"}, True),
        ({"inputs": "full", "outputs": "digest"}, True),
    ],
)
def test_a_drift_gate_needs_payloads_kept_in_full(capture: JsonValue, reported: bool) -> None:
    spec: dict[str, JsonValue] = {} if capture is None else {"payloadCapture": capture}
    manifests: dict[str, JsonValue] = {
        "bench.yaml": environment("bench", **spec),
        "a.yaml": policy("a", ["bench"], evaluation={"suites": ["s"]}),
        "b.yaml": policy("b", ["bench"], drift=DRIFT),
        "c.yaml": policy("c", ["prod"], drift=DRIFT),
    }
    found = check(environments, manifests, environment=BENCH)
    expected = [
        (
            "PGV106",
            "bench.yaml",
            "/spec/payloadCapture",
            "The drift gate of 'b' needs inputs and outputs kept in full.",
            Fix("Set payloadCapture to full for inputs and outputs."),
        )
    ]
    assert [(d.code, d.source, d.pointer, d.message, d.fix) for d in found] == (
        expected if reported else []
    )


def test_an_assignee_written_literally_exists_in_the_environment() -> None:
    escalated = human(
        "user:a",
        "${ input.who }",
        timeout="1h",
        onTimeout={"action": "escalate", "assignees": ["group:x", "user:a"], "timeout": "1h"},
    )
    manifests: dict[str, JsonValue] = {
        "intake.yaml": nested("1.0.0", "human"),
        "other.yaml": process("other", escalated),
        "bench.yaml": environment("bench", principals=["user:a"]),
    }
    found = check(environments, manifests, environment=BENCH)
    assert where(found) == [
        ("PGV122", "intake.yaml", "/spec/steps/both/branches/left/steps/ask/assignees/0"),
        ("PGV122", "intake.yaml", "/spec/steps/each/body/steps/check/assignees/0"),
        ("PGV122", "other.yaml", "/spec/steps/s0/onTimeout/assignees/0"),
    ]
    assert said(found)[2] == (
        "PGV122",
        "group:x does not exist in the environment 'bench'.",
        "Name an existing user or group: user:a.",
    )
    unlisted = {**manifests, "bench.yaml": environment("bench")}
    assert said(check(environments, unlisted, environment=BENCH))[0][2] == (
        "Name an existing user or group: none."
    )
    assert check(environments, manifests) == []
