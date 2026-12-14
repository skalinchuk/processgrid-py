"""The registry of static rules: registration, discovery and the catalogue of the codes."""

import importlib
import sys
import textwrap
import uuid
from collections.abc import Iterator
from pathlib import Path
from types import ModuleType
from typing import TYPE_CHECKING

import pytest

from processgrid import _spec
from processgrid.core.diagnostics import Diagnostic, Fix, Replacement, Span
from processgrid.core.validator import registry as registry_module
from processgrid.core.validator.context import Context
from processgrid.core.validator.registry import (
    Catalogue,
    CodeEntry,
    Finding,
    Rule,
    discover,
    rule,
    rules_of,
)

if TYPE_CHECKING:
    from processgrid.core._json import JsonValue

CODES = _spec.read("schemas/common/diagnostic-codes.json")


def nothing(context: Context) -> Iterator[Finding]:
    del context
    yield from ()


def test_the_decorator_registers_a_rule_and_returns_the_function() -> None:
    registered = rule("PGV013", needs=["files", "now"], severity="warning")(nothing)
    assert registered is nothing
    found = registry_module.rules_of(sys.modules[__name__])
    assert found == [Rule("PGV013", frozenset({"files", "now"}), "warning", nothing)]
    assert found[0].name == f"{__name__}.nothing"


def test_a_rule_states_a_code_of_static_validation_and_known_contexts() -> None:
    with pytest.raises(ValueError, match="area V"):
        rule("PGS001")
    with pytest.raises(ValueError, match=r"^unknown contexts: clock, time$"):
        rule("PGV001", needs=["time", "clock"])  # type: ignore[list-item]  # unknown, on purpose
    assert rule("PGV001", needs=["files", "environment", "registry", "now"]) is not None


def test_a_rule_is_an_error_unless_it_says_otherwise() -> None:
    def check(context: object) -> tuple[Finding, ...]:
        del context
        return ()

    registered = rule("PGV001")(check)
    module = ModuleType(check.__module__)
    setattr(module, "check", registered)  # noqa: B010 - a module built by the test
    assert [r.severity for r in registry_module.rules_of(module)] == ["error"]


def test_a_finding_becomes_a_diagnostic_of_its_rule() -> None:
    check = Rule("PGV015", frozenset(), "error", nothing)
    finding = Finding(source="a.yaml", pointer="/spec", message="m", fix="f", span=Span(1, 2))
    assert check.diagnostic(finding) == Diagnostic(
        code="PGV015",
        severity="error",
        pointer="/spec",
        message="m",
        source="a.yaml",
        span=Span(1, 2),
        fix=Fix("f"),
    )
    fix = Fix("g", Replacement("/spec", 1))
    full = Finding(source="a.yaml", pointer="", message="m", fix=fix, expected=1, actual=[2])
    made = Rule("PGV055", frozenset(), "warning", nothing).diagnostic(full)
    assert (made.code, made.severity, made.fix, made.expected, made.actual) == (
        "PGV055",
        "warning",
        fix,
        1,
        [2],
    )
    assert check.diagnostic(Finding(source="a.yaml", pointer="", message="m")).fix is None


def test_a_finding_may_pass_on_a_code_of_another_area_only() -> None:
    check = Rule("PGV025", frozenset(), "error", nothing)
    passed = Finding(source="a.yaml", pointer="/spec", message="m", code="PGX201")
    assert (check.diagnostic(passed).code, check.diagnostic(passed).severity) == ("PGX201", "error")
    own = Finding(source="a.yaml", pointer="/spec", message="m", code="PGV026")
    with pytest.raises(ValueError, match="passes on the code PGV026 of static validation"):
        check.diagnostic(own)


def test_a_finding_of_a_diagnostic_keeps_its_fields_and_its_source() -> None:
    diagnostic = Diagnostic(
        code="PGV004",
        severity="error",
        pointer="/p",
        message="m",
        source="b.yaml",
        span=Span(0, 1),
        expected=3,
        actual=4,
        fix=Fix("f"),
    )
    # The finding is about the document named, whatever source the diagnostic gave.
    assert Finding.of(diagnostic, "a.yaml") == Finding(
        source="a.yaml",
        pointer="/p",
        message="m",
        fix=Fix("f"),
        span=Span(0, 1),
        expected=3,
        actual=4,
    )
    without = Diagnostic(code="PGV004", severity="error", pointer="", message="m")
    assert Finding.of(without, "a.yaml").source == "a.yaml"


def test_rules_of_a_module_are_its_own_decorated_functions() -> None:
    module = ModuleType("example")
    exec(  # noqa: S102 - a module of rules written by the test itself
        textwrap.dedent(
            """
            from processgrid.core.validator.registry import rule

            @rule("PGV012")
            def mine(context):
                return ()

            def plain(context):
                return ()
            """
        ),
        module.__dict__,
    )
    module.__dict__["borrowed"] = nothing
    module.__dict__["other"] = rule("PGV013")(nothing)
    assert [r.check.__name__ for r in rules_of(module)] == ["mine"]


def test_a_module_added_to_the_package_of_rules_is_found(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A name of its own, so that no module imported by an earlier run in this process is reused.
    name = f"extra_rules_{uuid.uuid4().hex}"
    package = tmp_path / name
    package.mkdir()
    (package / "__init__.py").write_text("", encoding="utf-8")
    for module, code in (("first", "PGV030"), ("second", "PGV029")):
        (package / f"{module}.py").write_text(
            textwrap.dedent(
                f"""
                from processgrid.core.validator.registry import rule

                @rule("{code}")
                def check_{module}(context):
                    return ()
                """
            ),
            encoding="utf-8",
        )
    monkeypatch.syspath_prepend(str(tmp_path))  # pyright: ignore[reportUnknownMemberType] - untyped
    found = discover(name)
    assert [(r.code, r.check.__name__) for r in found] == [
        ("PGV029", "check_second"),
        ("PGV030", "check_first"),
    ]
    (package / "third.py").write_text(
        'from processgrid.core.validator.registry import rule\n\n@rule("PGV001")\n'
        "def check_third(context):\n    return ()\n",
        encoding="utf-8",
    )
    importlib.invalidate_caches()
    assert [r.code for r in discover(name)] == ["PGV001", "PGV029", "PGV030"]


IMPLEMENTED = tuple(
    sorted(
        f"PGV{n:03d}"
        for n in [
            *range(1, 37),
            *range(37, 42),
            *range(43, 58),
            *range(58, 76),
            *range(76, 87),
            *range(87, 91),
            92,
            93,
            94,
            *range(96, 107),
            *range(107, 118),
            118,
            119,
            120,
            121,
            122,
        ]
    )
)
"""The codes the engine's rules implement, in order."""


def test_the_rules_of_the_engine_are_found_in_order() -> None:
    found = discover()
    assert [r.code for r in found] == sorted(r.code for r in found)
    codes = {r.code for r in found}
    assert codes == set(IMPLEMENTED)
    assert [r.name for r in found if r.code == "PGV006"] == [
        "processgrid.core.validator.rules.reading.file_reference_unresolved",
        "processgrid.core.validator.rules.reading.reference_unresolved",
    ]
    files = {r.code for r in found if r.needs == frozenset({"files"})}
    assert files == {
        *("PGV006", "PGV018", "PGV019", "PGV020"),
        *("PGV065", "PGV066", "PGV068", "PGV072", "PGV073", "PGV074", "PGV075"),
        *("PGV088", "PGV089"),
        *("PGV107", "PGV108", "PGV109", "PGV110"),
    }


def test_the_catalogue_lists_every_code_of_the_pinned_specification() -> None:
    catalogue = Catalogue.of(CODES, discover())
    assert len(catalogue.codes) == 122
    assert all(entry.code.startswith("PGV") for entry in catalogue.codes)
    assert catalogue.implemented() == IMPLEMENTED
    assert len(catalogue.pending()) == 122 - len(IMPLEMENTED)
    assert "PGV042" in catalogue.pending()
    assert set(catalogue.implemented()).isdisjoint(catalogue.pending())
    assert catalogue.describe() == (
        f"static rules: 122 codes, {len(IMPLEMENTED)} implemented, {122 - len(IMPLEMENTED)} pending"
    )
    entry = catalogue.codes[0]
    assert (entry.code, entry.severity) == ("PGV001", "error")
    assert entry.title == "File is not one YAML document"


def test_every_rule_has_the_severity_of_its_code() -> None:
    catalogue = Catalogue.of(CODES, discover())
    severity = {entry.code: entry.severity for entry in catalogue.codes}
    assert all(r.severity == severity[r.code] for r in catalogue.rules)


def test_the_catalogue_refuses_a_list_that_does_not_fit() -> None:
    with pytest.raises(ValueError, match=r"^the list of codes has no codes$"):
        Catalogue.of([], [])
    with pytest.raises(ValueError, match="has no codes"):
        Catalogue.of({"codes": []}, [])
    with pytest.raises(ValueError, match=r"^the list of codes has no code of static validation$"):
        Catalogue.of({"codes": {"PGS001": {"severity": "error"}}}, [])
    listed: JsonValue = {"codes": {"PGV001": {"title": "t", "severity": "error"}, "PGV002": "x"}}
    assert Catalogue.of(listed, []).codes == (CodeEntry("PGV001", "t", "error"),)
    with pytest.raises(ValueError, match="unknown code PGV002"):
        Catalogue.of(listed, [Rule("PGV002", frozenset(), "error", nothing)])
    with pytest.raises(ValueError, match="reports PGV001 as a warning, the list as a error"):
        Catalogue.of(listed, [Rule("PGV001", frozenset(), "warning", nothing)])
    empty = Catalogue.of(listed, [])
    assert (empty.implemented(), empty.pending()) == ((), ("PGV001",))
    assert empty.describe() == "static rules: 1 codes, 0 implemented, 1 pending"
