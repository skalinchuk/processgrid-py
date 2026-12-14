"""The rules of expressions and scope: the codes of the profile, and PGV025 to PGV028."""

from tests.unit.validator.test_scope import API, REG, TEXT, check, process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, Fix, Replacement, Span
from processgrid.core.validator.rules.expressions import item_problem
from processgrid.core.validator.values import record

ASK = skill("ask", None, REG)
DONE: JsonObject = {"kind": "end", "output": {}}


def run(steps: JsonObject, **spec: JsonValue) -> list[Diagnostic]:
    body: JsonObject = {
        "input": record({"vialId": TEXT}),
        "output": {},
        "start": "first",
        "steps": steps,
        **spec,
    }
    return check({"p.yaml": process(body), "s.yaml": ASK})


def codes(found: list[Diagnostic]) -> list[tuple[str, str]]:
    return [(d.code, d.pointer) for d in found]


def ending(text: str, **steps: JsonValue) -> list[Diagnostic]:
    return run({**steps, "done": {"kind": "end", "output": {"value": text}}})


ASKED: JsonObject = {"kind": "skill", "uses": "ask@^1", "next": "done"}


def test_a_mistake_of_the_profile_is_reported_with_its_code() -> None:
    found = ending("${ input.vialId === 'v' }", first={**ASKED})
    assert [(d.code, d.pointer, d.source, d.severity) for d in found] == [
        ("PGX101", "/spec/steps/done/output/value", "p.yaml", "error")
    ]
    assert found[0].span is not None
    unknown = ending("${ steps.nowhere.output }", first=ASKED)
    assert codes(unknown) == [("PGX202", "/spec/steps/done/output/value")]
    assert unknown[0].expected == ["first"]
    assert codes(ending("${ steps.first.other }", first=ASKED)) == [
        ("PGX202", "/spec/steps/done/output/value")
    ]
    assert codes(ending("${ input.other }", first=ASKED)) == [
        ("PGX202", "/spec/steps/done/output/value")
    ]


def test_a_step_not_certain_to_have_completed_is_pgv025() -> None:
    branch: JsonObject = {
        "kind": "branch",
        "cases": [{"when": "${ input.vialId == 'v' }", "next": "ask"}],
        "default": "done",
    }
    found = ending("${ steps.ask.output.batchId }", first=branch, ask=ASKED)
    assert codes(found) == [("PGV025", "/spec/steps/done/output/value")]
    assert found[0].span == Span(3, 12)
    assert found[0].message == (
        "The step 'ask' is not certain to have completed here: not every path to this place"
        " leaves 'ask' with its output."
    )
    by_index = ending("${ steps['ask'].output }", first=branch, ask=ASKED)
    assert [(d.code, d.span) for d in by_index] == [("PGV025", Span(3, 15))]


def test_reading_the_output_of_a_failed_step_is_pgv025() -> None:
    failing: JsonObject = {**ASKED, "next": "done", "onError": "handle"}
    found = run(
        {
            "first": failing,
            "handle": {"kind": "end", "output": {"value": "${ steps.first.output }"}},
            "done": DONE,
        }
    )
    assert [(d.code, d.pointer, d.span) for d in found] == [
        ("PGV025", "/spec/steps/handle/output/value", Span(3, 14))
    ]


def test_reading_a_failure_where_it_is_not_known_is_pgv026() -> None:
    failing: JsonObject = {**ASKED, "onError": "handle"}
    after = run(
        {
            "first": failing,
            "handle": DONE,
            "done": {"kind": "end", "output": {"value": "${ steps.first.error.type }"}},
        }
    )
    assert [(d.code, d.span) for d in after] == [("PGV026", Span(3, 20))]
    assert after[0].fix is not None
    assert after[0].fix.description == (
        "Read the failure in 'handle', the step the onError of 'first' routes to."
    )
    elsewhere = ending("${ steps.first.error }", first={**ASKED, "next": "done"})
    assert [(d.code, d.span) for d in elsewhere] == [("PGV026", Span(3, 20))]
    assert elsewhere[0].fix is not None
    assert elsewhere[0].fix.description == (
        "Read the failure of 'first' only where every path arrives through its onError."
    )
    either = run(
        {
            "first": {**ASKED, "onError": "handle"},
            "handle": {"kind": "set", "assign": {}, "next": "done"},
            "done": {"kind": "end", "output": {"value": "${ steps.first.error }"}},
        }
    )
    assert [(d.code, d.span) for d in either if d.code != "PGV079"] == [("PGV026", Span(3, 20))]
    branch: JsonObject = {
        "kind": "branch",
        "cases": [{"when": "${ input.vialId == 'v' }", "next": "ask"}],
        "default": "done",
    }
    unknown = ending("${ steps.ask.error }", first=branch, ask=ASKED)
    assert codes(unknown) == [("PGV025", "/spec/steps/done/output/value")]


def test_the_failure_of_an_on_error_holds_the_failure_of_its_step() -> None:
    errors: JsonObject = {"lost": {"description": "Lost."}}
    handler: JsonObject = {"error": "lost", "message": "Lost: ${ steps.first.error.type }"}
    assert run({"first": {**ASKED, "onError": handler}, "done": DONE}, errors=errors) == []
    wrong: JsonObject = {"error": "lost", "message": "Lost: ${ steps.first.output }"}
    assert codes(run({"first": {**ASKED, "onError": wrong}, "done": DONE}, errors=errors)) == [
        ("PGV025", "/spec/steps/first/onError/message")
    ]


def test_an_unreachable_step_and_an_unknown_type_are_not_checked() -> None:
    spare: JsonObject = {"kind": "end", "output": {"value": "${ nowhere }"}}
    assert [d.code for d in run({"first": DONE, "spare": spare}) if d.code.startswith("PGX")] == []
    missing: JsonObject = {"kind": "skill", "uses": "missing@^1", "next": "done"}
    found = ending("${ steps.first.output.anything }", first=missing)
    assert [d.code for d in found] == ["PGV015"]


def test_the_expressions_of_a_composite_skill_read_the_elements_before_them() -> None:
    def composite(*elements: JsonObject, result: str = "${ steps.a.output }") -> JsonObject:
        return skill(
            "prepare",
            record({"vialId": TEXT}),
            REG,
            kind="composite",
            steps=list(elements),
            result=result,
        )

    later = composite(
        {"id": "a", "uses": "ask@^1", "with": {"x": "${ steps.b.output }"}},
        {"id": "b", "uses": "ask@^1"},
    )
    found = check({"c.yaml": later, "s.yaml": ASK})
    assert [(d.code, d.pointer) for d in found if d.code != "PGV021"] == [
        ("PGV025", "/spec/implementation/steps/0/with/x")
    ]
    unknown = composite({"id": "a", "uses": "ask@^1"}, result="${ steps.c.output }")
    assert [(d.code, d.pointer) for d in check({"c.yaml": unknown, "s.yaml": ASK})] == [
        ("PGX202", "/spec/implementation/result")
    ]


def test_a_prompt_variable_and_a_trigger_read_their_own_scopes() -> None:
    prompt = skill(
        "ask",
        record({"vialId": TEXT}),
        REG,
        kind="prompt",
        model={"connection": "analyser"},
        template="Ask {{ vial }}.",
        variables={"vial": "${ input.vialId }", "other": "${ steps.a.output }"},
    )
    found = check({"s.yaml": prompt})
    assert [(d.code, d.pointer) for d in found if d.code.startswith("PGX")] == [
        ("PGX201", "/spec/implementation/variables/other")
    ]
    trigger: JsonObject = {
        "apiVersion": API,
        "kind": "Trigger",
        "metadata": {"name": "t"},
        "spec": {
            "type": "event",
            "target": {"process": "intake", "channel": "stable"},
            "topic": "lab.samples",
            "filter": "${ input.vialId == 'v' }",
        },
    }
    assert [
        (d.code, d.pointer) for d in check({"t.yaml": trigger}) if d.code.startswith("PGX")
    ] == [("PGX201", "/spec/filter")]


# --- PGV027 and PGV028 -----------------------------------------------------------------------


def test_a_step_or_an_element_named_after_a_keyword_is_reported() -> None:
    found = run({"first": {**ASKED, "next": "null"}, "null": DONE, "done": DONE})
    assert [(d.code, d.pointer) for d in found if d.code == "PGV027"] == [
        ("PGV027", "/spec/steps/null")
    ]
    assert found[0].fix == Fix("Rename the step, such as 'nullStep'.")
    composite = skill(
        "prepare",
        None,
        REG,
        kind="composite",
        steps=[{"id": "in", "uses": "ask@^1"}, {"id": "fine", "uses": "ask@^1"}],
        result="${ steps.fine.output }",
    )
    assert [(d.code, d.pointer) for d in check({"c.yaml": composite, "s.yaml": ASK})] == [
        ("PGV027", "/spec/implementation/steps/0")
    ]


def _mapped(name: str, inner: str | None = None) -> list[Diagnostic]:
    body: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": {}}}}
    if inner is not None:
        nested: JsonObject = {
            "kind": "map",
            "items": "${ [1] }",
            "as": inner,
            "concurrency": 1,
            "body": body,
            "next": "fin",
        }
        body = {
            "start": "nested",
            "steps": {"nested": nested, "fin": {"kind": "end", "output": {}}},
        }
    step: JsonObject = {
        "kind": "map",
        "items": "${ [1] }",
        "as": name,
        "concurrency": 1,
        "body": body,
        "next": "done",
    }
    return [d for d in run({"first": step, "done": DONE}) if d.code == "PGV028"]


def test_the_name_of_the_item_of_a_map_is_a_free_identifier() -> None:
    assert _mapped("vial") == []
    found = _mapped("input")
    assert [(d.pointer, d.message) for d in found] == [
        (
            "/spec/steps/first/as",
            "'input' cannot name the item: 'input' is a scope of the expression language.",
        )
    ]
    assert found[0].fix == Fix(
        "Choose another name, such as 'inputItem'.",
        Replacement("/spec/steps/first/as", "inputItem"),
    )
    nested = _mapped("vial", "vial")
    assert [d.pointer for d in nested] == ["/spec/steps/first/body/steps/nested/as"]
    assert _mapped("vial", "other") == []
    assert [d.pointer for d in _mapped("item", "item")] == [
        "/spec/steps/first/body/steps/nested/as"
    ]


def test_why_a_name_cannot_name_an_item() -> None:
    assert item_problem("vial", []) is None
    assert item_problem("9lives", []) == "it is not an identifier of the expression language"
    assert item_problem("in", []) == "it is a keyword or a reserved word of the expression language"
    assert (
        item_problem("let", []) == "it is a keyword or a reserved word of the expression language"
    )
    assert item_problem("math", []) == "'math' is a scope of the expression language"
    assert (
        item_problem("vial", ["rack", "vial"]) == "it is the name of the item of an enclosing map"
    )
    assert _mapped("let")[0].fix == Fix(
        "Choose another name, such as 'letItem'.", Replacement("/spec/steps/first/as", "letItem")
    )


def test_a_suggestion_is_not_the_name_of_an_enclosing_item() -> None:
    inner: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": {}}}}
    deep: JsonObject = {
        "kind": "map",
        "items": "${ [1] }",
        "as": "vial",
        "concurrency": 1,
        "body": inner,
    }
    middle: JsonObject = {
        "start": "deep",
        "steps": {"deep": {**deep, "next": "fin"}, "fin": {"kind": "end", "output": {}}},
    }
    nested: JsonObject = {
        "kind": "map",
        "items": "${ [1] }",
        "as": "vialItem",
        "concurrency": 1,
        "body": middle,
    }
    outer_body: JsonObject = {
        "start": "nested",
        "steps": {"nested": {**nested, "next": "fin"}, "fin": {"kind": "end", "output": {}}},
    }
    outer: JsonObject = {
        "kind": "map",
        "items": "${ [1] }",
        "as": "vial",
        "concurrency": 1,
        "body": outer_body,
        "next": "done",
    }
    found = [d for d in run({"first": outer, "done": DONE}) if d.code == "PGV028"]
    at = "/spec/steps/first/body/steps/nested/body/steps/deep/as"
    assert [(d.pointer, d.fix) for d in found] == [
        (at, Fix("Choose another name, such as 'vialItemItem'.", Replacement(at, "vialItemItem")))
    ]


def test_the_items_of_enclosing_parallel_branches_are_not_items() -> None:
    inner: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": {}}}}
    mapped: JsonObject = {
        "kind": "map",
        "items": "${ [1] }",
        "as": "item",
        "concurrency": 1,
        "body": inner,
    }
    branch: JsonObject = {
        "start": "each",
        "steps": {"each": {**mapped, "next": "fin"}, "fin": {"kind": "end", "output": {}}},
    }
    other: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": {}}}}
    fan: JsonObject = {
        "kind": "parallel",
        "branches": {"left": branch, "right": other},
        "next": "done",
    }
    assert [d for d in run({"first": fan, "done": DONE}) if d.code == "PGV028"] == []
