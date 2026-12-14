"""The rules of expressions and scope: the codes of the profile, and PGV025 to PGV028."""

from tests.unit.validator.test_scope import API, REG, TEXT, check, process, skill

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, Fix, Replacement, Span
from processgrid.core.validator.checked import record
from processgrid.core.validator.rules.expressions import item_problem

ASK = skill("ask", None, REG)
DONE: JsonObject = {"kind": "end", "output": {}}


def run(steps: JsonObject, *codes: str, **spec: JsonValue) -> list[Diagnostic]:
    body: JsonObject = {
        "input": record({"vialId": TEXT}),
        "output": {},
        "start": "first",
        "steps": steps,
        **spec,
    }
    return check({"p.yaml": process(body), "s.yaml": ASK}, *codes)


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
    found = run({"first": {**ASKED, "next": "null"}, "null": DONE})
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


# --- every place that holds expressions ------------------------------------------------------

NOWHERE = "${ nowhere }"
HUMAN: JsonObject = {
    "kind": "human",
    "title": "Look",
    "form": record({}),
    "assignees": ["user:avery"],
}
STATE: JsonObject = {"state": record({"n": {"type": "integer"}}), "initialState": {"n": 0}}
ERRORS: JsonObject = {"errors": {"lost": {"description": "Lost.", "payload": {}}}}


def process_places() -> list[tuple[JsonObject, JsonObject, str]]:
    """Return steps with a string that reads an unknown variable, their spec, and where."""
    asked: JsonObject = {**ASKED, "next": "done"}
    timed: JsonObject = {**HUMAN, "timeout": "1h", "next": "done"}
    return [
        ({"first": {**asked, "with": {"x": NOWHERE}}}, {}, "/spec/steps/first/with/x"),
        ({"first": branch_on(NOWHERE)}, {}, "/spec/steps/first/cases/0/when"),
        (
            {
                "first": {
                    "kind": "map",
                    "items": NOWHERE,
                    "concurrency": 1,
                    "next": "done",
                    "body": END_BODY,
                }
            },
            {},
            "/spec/steps/first/items",
        ),
        (
            {
                "first": {
                    "kind": "wait",
                    "until": {"type": "timestamp", "timestamp": NOWHERE},
                    "next": "done",
                }
            },
            {},
            "/spec/steps/first/until/timestamp",
        ),
        (
            {
                "first": {
                    "kind": "wait",
                    "until": {"type": "condition", "condition": NOWHERE},
                    "next": "done",
                }
            },
            {},
            "/spec/steps/first/until/condition",
        ),
        ({"first": {**HUMAN, "title": NOWHERE, "next": "done"}}, {}, "/spec/steps/first/title"),
        (
            {"first": {**HUMAN, "instructions": NOWHERE, "next": "done"}},
            {},
            "/spec/steps/first/instructions",
        ),
        (
            {"first": {**HUMAN, "assignees": [NOWHERE], "next": "done"}},
            {},
            "/spec/steps/first/assignees/0",
        ),
        (
            {
                "first": {
                    **timed,
                    "onTimeout": {"action": "escalate", "assignees": [NOWHERE], "timeout": "1h"},
                }
            },
            {},
            "/spec/steps/first/onTimeout/assignees/0",
        ),
        (
            {"first": {**timed, "onTimeout": {"action": "complete", "answer": {"ok": NOWHERE}}}},
            {},
            "/spec/steps/first/onTimeout/answer/ok",
        ),
        (
            {"first": {"kind": "set", "assign": {"n": NOWHERE}, "next": "done"}},
            STATE,
            "/spec/steps/first/assign/n",
        ),
        ({"first": {"kind": "end", "output": {"x": NOWHERE}}}, {}, "/spec/steps/first/output/x"),
        (
            {"first": {"kind": "end", "fail": {"error": "lost", "message": NOWHERE}}},
            ERRORS,
            "/spec/steps/first/fail/message",
        ),
        (
            {"first": {"kind": "end", "fail": {"error": "lost", "payload": [NOWHERE]}}},
            ERRORS,
            "/spec/steps/first/fail/payload/0",
        ),
        (
            {"first": {**asked, "onError": {"error": "lost", "message": NOWHERE}}},
            ERRORS,
            "/spec/steps/first/onError/message",
        ),
        (
            {"first": DONE},
            {"state": record({"n": {}}), "initialState": {"n": NOWHERE}},
            "/spec/initialState/n",
        ),
    ]


END_BODY: JsonObject = {"start": "fin", "steps": {"fin": {"kind": "end", "output": {}}}}


def branch_on(when: str) -> JsonObject:
    return {"kind": "branch", "cases": [{"when": when, "next": "done"}], "default": "done"}


def test_every_place_of_a_process_is_checked() -> None:
    for steps, spec, pointer in process_places():
        found = run({**steps, "done": DONE}, **spec)
        assert [c for c in codes(found) if c[0] != "PGV032"] == [("PGX201", pointer)], pointer


def test_every_place_of_a_skill_and_a_trigger_is_checked() -> None:
    def composite(element: JsonObject, result: str) -> JsonObject:
        return skill("prepare", None, REG, kind="composite", steps=[element], result=result)

    element: JsonObject = {"id": "a", "uses": "ask@^1", "with": {"x": NOWHERE}}
    assert codes(check({"c.yaml": composite(element, "${ steps.a.output }"), "s.yaml": ASK})) == [
        ("PGX201", "/spec/implementation/steps/0/with/x")
    ]
    assert codes(
        check({"c.yaml": composite({"id": "a", "uses": "ask@^1"}, NOWHERE), "s.yaml": ASK})
    ) == [("PGX201", "/spec/implementation/result")]
    prompt = skill(
        "ask",
        None,
        REG,
        kind="prompt",
        model={"connection": "analyser"},
        template="Ask.",
        variables={"v": NOWHERE},
    )
    assert codes(check({"s.yaml": prompt})) == [("PGX201", "/spec/implementation/variables/v")]

    def triggered(spec: JsonObject) -> list[tuple[str, str]]:
        trigger: JsonObject = {
            "apiVersion": API,
            "kind": "Trigger",
            "metadata": {"name": "t"},
            "spec": {"target": {"process": "intake", "channel": "stable"}, **spec},
        }
        found = check({"t.yaml": trigger, "s.yaml": skill("poll", record({"x": {}}), REG)})
        return [c for c in codes(found) if c[0] != "PGV015"]

    event: JsonObject = {"type": "event", "topic": "lab.samples"}
    assert triggered({**event, "input": {"x": NOWHERE}}) == [("PGX201", "/spec/input/x")]
    assert triggered({**event, "filter": NOWHERE}) == [("PGX201", "/spec/filter")]
    assert triggered({**event, "filter": "${ 1 }"}) == [("PGV023", "/spec/filter")]
    poll: JsonObject = {
        "type": "condition",
        "interval": "1m",
        "source": {"uses": "poll@^1", "with": {"x": 1}},
    }
    assert triggered({**poll, "condition": NOWHERE}) == [("PGX201", "/spec/condition")]
    assert triggered({**poll, "condition": "${ 1 }"}) == [("PGV023", "/spec/condition")]
    source: JsonObject = {"uses": "poll@^1", "with": {"x": NOWHERE}}
    assert triggered({**poll, "source": source, "condition": "${ true }"}) == [
        ("PGX201", "/spec/source/with/x")
    ]


def test_a_member_may_read_an_optional_field_and_then_may_be_absent() -> None:
    maybe: JsonObject = {
        "type": "object",
        "properties": {"maybe": TEXT},
        "additionalProperties": False,
    }

    def call(value: JsonValue, required: list[JsonValue]) -> list[tuple[str, str]]:
        wanted: JsonObject = {
            "type": "object",
            "properties": {"x": {}},
            "required": required,
            "additionalProperties": False,
        }
        step: JsonObject = {"kind": "skill", "uses": "ask@^1", "with": {"x": value}, "next": "done"}
        spec: JsonObject = {
            "input": maybe,
            "output": {},
            "start": "first",
            "steps": {"first": step, "done": DONE},
        }
        return codes(check({"p.yaml": process(spec), "s.yaml": skill("ask", wanted, REG)}))

    assert call("${ input.maybe }", []) == []
    assert call("${ input.maybe }", ["x"]) == [("PGV021", "/spec/steps/first/with")]
    assert call(["${ input.maybe }"], []) == [("PGX205", "/spec/steps/first/with/x/0")]
    assert call("v ${ input.maybe }", []) == [("PGX205", "/spec/steps/first/with/x")]
    assert call(["${ input.maybe }", "v"], []) == [("PGX205", "/spec/steps/first/with/x/0")]


def test_a_step_read_beside_other_reads_is_found() -> None:
    branch: JsonObject = {
        "kind": "branch",
        "cases": [{"when": "${ input.vialId == 'v' }", "next": "ask"}],
        "default": "done",
    }
    found = ending("${ steps.ask.output.batchId + input.vialId }", first=branch, ask=ASKED)
    assert [(d.code, d.source, d.span) for d in found] == [("PGV025", "p.yaml", Span(3, 12))]
    assert found[0].fix == Fix(
        "Read 'ask' only after every path to this step passes through it, or move the expression."
    )


def test_reading_the_output_of_a_step_that_may_have_failed_is_pgv025() -> None:
    found = run(
        {
            "first": {**ASKED, "onError": "handle"},
            "handle": {
                "kind": "wait",
                "until": {"type": "duration", "duration": "1m"},
                "next": "done",
            },
            "done": {"kind": "end", "output": {"value": "${ steps.first.output }"}},
        }
    )
    assert codes(found) == [("PGV025", "/spec/steps/done/output/value")]


def test_a_failure_handled_by_a_failure_names_no_step_to_read_it_in() -> None:
    errors: JsonObject = {"lost": {"description": "Lost."}}
    found = run(
        {
            "first": {**ASKED, "onError": {"error": "lost"}},
            "done": {"kind": "end", "output": {"value": "${ steps.first.error }"}},
        },
        errors=errors,
    )
    assert codes(found) == [("PGV026", "/spec/steps/done/output/value")]
    assert found[0].fix == Fix(
        "Read the failure of 'first' only where every path arrives through its onError."
    )


def test_a_step_selected_by_index_is_read_like_one_selected_by_name() -> None:
    missing: JsonObject = {"kind": "skill", "uses": "missing@^1", "next": "done"}
    unknown = ending("${ steps['first'].output.anything }", first=missing)
    assert [d.code for d in unknown] == ["PGV015"]
    computed = ending("${ steps[input.vialId] }", first=ASKED)
    assert [d.code for d in computed if not d.code.startswith("PGX")] == []


def test_every_mistake_of_one_string_is_reported() -> None:
    found = ending("${ nowhere + elsewhere }", first=ASKED)
    assert codes(found) == [
        ("PGX201", "/spec/steps/done/output/value"),
        ("PGX201", "/spec/steps/done/output/value"),
    ]


def test_the_message_of_pgv026() -> None:
    elsewhere = ending("${ steps.first.error }", first={**ASKED, "next": "done"})
    assert [d.message for d in elsewhere] == [
        "The failure of 'first' is not known here; it is read only in the step its onError"
        " routes to."
    ]


def test_the_with_of_agent_and_subprocess_steps_is_checked() -> None:
    for kind in ("agent", "subprocess"):
        step: JsonObject = {
            "kind": kind,
            "uses": "other@^1",
            "with": {"x": NOWHERE},
            "next": "done",
        }
        found = [c for c in codes(run({"first": step, "done": DONE})) if c[0] != "PGV015"]
        assert found == [("PGX201", "/spec/steps/first/with/x")], kind


def test_the_body_of_a_map_reads_its_item_and_what_is_unknown_stays_unknown() -> None:
    body: JsonObject = {
        "start": "fin",
        "steps": {"fin": {"kind": "end", "output": "${ item.nowhere }"}},
    }
    step: JsonObject = {
        "kind": "map",
        "items": "${ [{'a': 1}] }",
        "concurrency": 1,
        "body": body,
        "next": "done",
    }
    assert codes(run({"first": step, "done": DONE})) == [
        ("PGX202", "/spec/steps/first/body/steps/fin/output")
    ]
    reads: JsonObject = {
        "start": "fin",
        "steps": {"fin": {"kind": "end", "output": "${ input.nowhere }"}},
    }
    rejected: JsonObject = {"type": "string", "minLength": 3, "maxLength": 1}
    mapped: JsonObject = {**step, "body": reads}
    assert [d.code for d in run({"first": mapped, "done": DONE}, input=rejected)] == ["PGV010"]


def test_the_rules_of_expressions_check_every_place_on_their_own() -> None:
    # Other rules type some of these strings first; on their own, the rules of expressions must
    # give the same findings.
    for steps, spec, pointer in process_places():
        found = run({**steps, "done": DONE}, "PGV025", **spec)
        assert codes(found) == [("PGX201", pointer)], pointer
    poll = skill("poll", record({"x": {}}), REG)
    trigger: JsonObject = {
        "apiVersion": API,
        "kind": "Trigger",
        "metadata": {"name": "t"},
        "spec": {
            "target": {"process": "intake", "channel": "stable"},
            "type": "condition",
            "interval": "1m",
            "source": {"uses": "poll@^1", "with": {"x": NOWHERE}},
            "condition": "${ true }",
        },
    }
    assert codes(check({"t.yaml": trigger, "s.yaml": poll}, "PGV025")) == [
        ("PGX201", "/spec/source/with/x")
    ]
    later = skill(
        "prepare",
        record({"vialId": TEXT}),
        REG,
        kind="composite",
        steps=[
            {"id": "a", "uses": "ask@^1", "with": {"x": "${ steps.b.output }"}},
            {"id": "b", "uses": "ask@^1"},
        ],
        result="${ steps.a.output }",
    )
    assert codes(check({"c.yaml": later, "s.yaml": ASK}, "PGV025")) == [
        ("PGV025", "/spec/implementation/steps/0/with/x")
    ]


def test_a_member_on_its_own_may_read_an_optional_field() -> None:
    maybe: JsonObject = {
        "type": "object",
        "properties": {"maybe": TEXT},
        "additionalProperties": False,
    }
    step: JsonObject = {
        "kind": "skill",
        "uses": "ask@^1",
        "with": {"x": "${ input.maybe }"},
        "next": "done",
    }
    spec: JsonObject = {
        "input": maybe,
        "output": {},
        "start": "first",
        "steps": {"first": step, "done": DONE},
    }
    assert check({"p.yaml": process(spec), "s.yaml": ASK}, "PGV025") == []


def test_every_unknown_field_of_one_string_is_reported_in_its_document() -> None:
    found = ending("${ input.nope + input.other }", first=ASKED)
    assert [(d.code, d.source) for d in found] == [("PGX202", "p.yaml"), ("PGX202", "p.yaml")]
    assert [(d.code, d.source) for d in ending(NOWHERE, first=ASKED)] == [("PGX201", "p.yaml")]


def test_a_plain_path_to_a_value_without_a_type_is_refused_even_whole() -> None:
    # "An expression that reads a value of such a schema is rejected with PGX217": the schema {}
    # has no type in the profile, and a plain path is an expression like any other.
    loose = skill("loose", {}, REG)
    calls: JsonObject = {"kind": "skill", "uses": "loose@^1", "next": "done"}

    def found(value: str, input_type: JsonValue) -> list[tuple[str, str]]:
        body: JsonObject = {
            "input": input_type,
            "output": {},
            "start": "first",
            "steps": {"first": {**calls, "with": value}, "done": DONE},
        }
        reported = check({"p.yaml": process(body), "s.yaml": loose})
        return [item for item in codes(reported) if item[0].startswith("PGX")]

    assert found("${ input }", {}) == [("PGX217", "/spec/steps/first/with")]
    assert found("${ input.extra }", record({"extra": {}})) == [
        ("PGX217", "/spec/steps/first/with")
    ]
    assert found("${ input }", record({"extra": TEXT})) == []
