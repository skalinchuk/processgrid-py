"""The diagnostic of the specification's ``diagnostic.schema.json``, and RFC 6901 pointers."""

import pytest

from processgrid.core.diagnostics import (
    ABSENT,
    SEVERITIES,
    Diagnostic,
    Fix,
    Replacement,
    Span,
    child,
    error,
    escape,
    is_pointer,
    join,
    split,
    unescape,
)

# --- Pointers ------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("token", "escaped"),
    [
        ("a", "a"),
        ("", ""),
        ("a/b", "a~1b"),
        ("m~n", "m~0n"),
        ("~1", "~01"),
        ("/~", "~1~0"),
        ("~/", "~0~1"),
        (0, "0"),
        (12, "12"),
    ],
)
def test_a_token_is_escaped_as_rfc_6901_says(token: str | int, escaped: str) -> None:
    assert escape(token) == escaped
    assert unescape(escaped) == str(token)


def test_a_negative_index_is_refused() -> None:
    with pytest.raises(ValueError, match="not negative"):
        escape(-1)


def test_the_examples_of_rfc_6901() -> None:
    # The pointers of RFC 6901, section 5, to the members of its example document.
    names = ["foo", "", "a/b", "c%d", "e^f", "g|h", "i\\j", 'k"l', " ", "m~n"]
    pointers = ["/foo", "/", "/a~1b", "/c%d", "/e^f", "/g|h", "/i\\j", '/k"l', "/ ", "/m~0n"]
    assert [join([name]) for name in names] == pointers
    assert [split(pointer) for pointer in pointers] == [(name,) for name in names]
    assert join(["foo", 0]) == "/foo/0"
    assert split("/foo/0") == ("foo", "0")


def test_the_empty_pointer_is_the_whole_document() -> None:
    assert join([]) == ""
    assert split("") == ()
    assert child("", "spec") == "/spec"
    assert child("/spec/steps", "a/b") == "/spec/steps/a~1b"
    assert child("/items", 3) == "/items/3"


@pytest.mark.parametrize("pointer", ["", "/", "//", "/a", "/a/b", "/~0", "/~1", "/a~0b~1c", "/ü"])
def test_a_well_formed_pointer(pointer: str) -> None:
    assert is_pointer(pointer)


@pytest.mark.parametrize("pointer", ["a", "a/b", "/~", "/~2", "/a~", "#/a", " /a"])
def test_a_malformed_pointer_is_refused(pointer: str) -> None:
    assert not is_pointer(pointer)
    with pytest.raises(ValueError, match="not a JSON pointer"):
        split(pointer)


# --- Diagnostics ---------------------------------------------------------------------------------


def test_a_diagnostic_with_every_field_has_the_form_of_the_schema() -> None:
    diagnostic = Diagnostic(
        code="PGX202",
        severity="error",
        pointer="/spec/steps/review/cases/0/when",
        source="processes/review.yaml",
        span=Span(22, 27),
        message="The field 'grmas' does not exist.",
        expected=["grams", "sampleId"],
        actual="grmas",
        fix=Fix(
            "Replace 'grmas' with 'grams'.",
            Replacement("/spec/steps/review/cases/0/when", "${ steps.weigh.output.grams > 0.5 }"),
        ),
    )
    assert diagnostic.to_json() == {
        "code": "PGX202",
        "severity": "error",
        "pointer": "/spec/steps/review/cases/0/when",
        "source": "processes/review.yaml",
        "span": {"start": 22, "end": 27},
        "message": "The field 'grmas' does not exist.",
        "expected": ["grams", "sampleId"],
        "actual": "grmas",
        "fix": {
            "description": "Replace 'grmas' with 'grams'.",
            "replacement": {
                "pointer": "/spec/steps/review/cases/0/when",
                "value": "${ steps.weigh.output.grams > 0.5 }",
            },
        },
    }


def test_a_diagnostic_leaves_out_what_it_does_not_have() -> None:
    diagnostic = error("PGV001", "", "The file is not one YAML document: it holds 2 documents.")
    assert diagnostic.to_json() == {
        "code": "PGV001",
        "severity": "error",
        "pointer": "",
        "message": "The file is not one YAML document: it holds 2 documents.",
    }
    assert diagnostic.expected is ABSENT
    assert diagnostic.actual is ABSENT


def test_null_is_a_value_of_expected_and_actual_and_of_a_replacement() -> None:
    diagnostic = Diagnostic(
        code="PGS002",
        severity="warning",
        pointer="/a",
        message="m",
        expected=None,
        actual=None,
        fix=Fix("Remove it."),
    )
    data = diagnostic.to_json()
    assert data["expected"] is None
    assert data["actual"] is None
    assert data["fix"] == {"description": "Remove it."}
    assert Replacement("/a", None).to_json() == {"pointer": "/a", "value": None}


def test_error_names_its_source() -> None:
    diagnostic = error("PGV002", "/metadata", "Twice.", source="x.yaml")
    assert (diagnostic.severity, diagnostic.source) == ("error", "x.yaml")


def test_the_severities() -> None:
    assert SEVERITIES == ("error", "warning", "info")
    for severity in SEVERITIES:
        assert (
            Diagnostic(code="PGV064", severity=severity, pointer="", message="m").to_json()[
                "severity"
            ]
            == severity
        )


@pytest.mark.parametrize("code", ["PGV0001", "PGv001", "PG1001", "XGV001", "PGV01", "", "PGVA01"])
def test_a_malformed_code_is_refused(code: str) -> None:
    with pytest.raises(ValueError, match="a code is PG"):
        Diagnostic(code=code, severity="error", pointer="", message="m")


@pytest.mark.parametrize("code", ["PGV001", "PGS099", "PGX310", "PGZ000"])
def test_a_well_formed_code(code: str) -> None:
    assert Diagnostic(code=code, severity="error", pointer="", message="m").code == code


def test_an_unknown_severity_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown severity"):
        Diagnostic(code="PGV001", severity="fatal", pointer="", message="m")  # type: ignore[arg-type]  # refusing it is the point


def test_a_malformed_pointer_is_refused_in_a_diagnostic_and_a_replacement() -> None:
    with pytest.raises(ValueError, match="not a JSON pointer"):
        Diagnostic(code="PGV001", severity="error", pointer="spec", message="m")
    with pytest.raises(ValueError, match="not a JSON pointer"):
        Replacement("/a~", 1)


def test_an_empty_message_source_or_description_is_refused() -> None:
    with pytest.raises(ValueError, match=r"^the message of a diagnostic must not be empty$"):
        Diagnostic(code="PGV001", severity="error", pointer="", message="")
    with pytest.raises(ValueError, match=r"^the source of a diagnostic must not be empty$"):
        Diagnostic(code="PGV001", severity="error", pointer="", message="m", source="")
    with pytest.raises(ValueError, match=r"^the description of a fix must not be empty$"):
        Fix("")


@pytest.mark.parametrize(("start", "end"), [(0, 0), (0, 1), (5, 5), (3, 10)])
def test_a_span_runs_forward_from_zero(start: int, end: int) -> None:
    assert Span(start, end).to_json() == {"start": start, "end": end}


@pytest.mark.parametrize(("start", "end"), [(-1, 0), (1, 0), (-2, -1)])
def test_a_span_that_does_not_is_refused(start: int, end: int) -> None:
    with pytest.raises(ValueError, match="span"):
        Span(start, end)
