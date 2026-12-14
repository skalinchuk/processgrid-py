"""The diagnostics as ``pg validate`` writes them: lines for a reader, or a JSON array."""

import json
from dataclasses import replace
from decimal import Decimal
from typing import TYPE_CHECKING

from tests.unit.cli.disk import schema_errors

from processgrid.cli.report import as_json, dump_json, line, summary
from processgrid.core.diagnostics import Diagnostic, Fix, Replacement, Severity, Span

if TYPE_CHECKING:
    from processgrid.core._json import JsonValue


BASE = Diagnostic(
    code="PGV015",
    severity="error",
    pointer="/spec/steps/a",
    message="No skill named 'a' is available.",
    source="pkg/processes/a.yaml",
)


def _found(severity: Severity = "error") -> Diagnostic:
    return replace(BASE, severity=severity)


def test_a_line_names_source_pointer_code_severity_and_message() -> None:
    assert line(_found()) == (
        "pkg/processes/a.yaml#/spec/steps/a: PGV015 error: No skill named 'a' is available."
    )


def test_a_line_names_the_span_and_the_root_pointer() -> None:
    found = replace(BASE, severity="warning", pointer="", span=Span(3, 7))
    assert (
        line(found)
        == "pkg/processes/a.yaml#[3:7]: PGV015 warning: No skill named 'a' is available."
    )


def test_a_line_without_a_source_has_a_dash_in_its_place() -> None:
    assert line(replace(BASE, severity="info", source=None)).startswith(
        "-#/spec/steps/a: PGV015 info: "
    )


def test_the_summary_counts_the_documents_and_each_severity() -> None:
    found = [_found(), _found(), _found("warning"), _found("info"), _found("info"), _found("info")]
    assert summary(found, 7) == "documents 7, errors 2, warnings 1, infos 3"
    assert summary([], 0) == "documents 0, errors 0, warnings 0, infos 0"


def test_json_text_keeps_exact_numbers_and_every_kind_of_value() -> None:
    value: JsonValue = {
        "n": Decimal("0.1000"),
        "big": 10**30,
        "list": [True, False, None],
        "é": "ü\n",
    }
    text = dump_json(value)
    assert text == '{"n": 0.1000, "big": 1000000000000000000000000000000, ' + (
        '"list": [true, false, null], "é": "ü\\n"}'
    )
    assert json.loads(text, parse_float=Decimal) == value
    assert dump_json([]) == "[]"
    assert dump_json({}) == "{}"


def test_no_diagnostic_is_an_empty_array() -> None:
    assert as_json([]) == "[]"


def test_the_array_has_one_diagnostic_to_a_line_each_valid_under_the_schema() -> None:
    fix = Fix("Write 2.", Replacement("/spec/n", Decimal("2.0")))
    found = [
        _found(),
        replace(
            BASE, severity="warning", expected=Decimal("1.5"), actual="x", span=Span(0, 1), fix=fix
        ),
    ]
    text = as_json(found)
    lines = text.splitlines()
    assert len(lines) == 4
    assert (lines[0], lines[-1]) == ("[", "]")
    assert lines[1] == "  " + dump_json(found[0].to_json()) + ","
    assert lines[2] == "  " + dump_json(found[1].to_json())
    assert json.loads(text, parse_float=Decimal) == [d.to_json() for d in found]
    assert schema_errors(text) == []
