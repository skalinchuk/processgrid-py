"""The rules of suites and policies: PGV107 to PGV117."""

import json
from decimal import Decimal

import pytest
from tests.unit.validator.manifests import API, RECORD, process, skill
from tests.unit.validator.worlds import Files, check, closed, context_of, told, where

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.validator.rules.suites import CURRENCIES, Dataset, dataset

SUITES = ["PGV107", "PGV108", "PGV109", "PGV110", "PGV111", "PGV112", "PGV113"]
POLICIES = ["PGV114", "PGV115", "PGV116", "PGV117"]
DATASET = "/spec/dataset"


def agent(input_type: JsonValue = None, output: JsonValue = None) -> JsonObject:
    """Return the agent reader, of the input type ``input_type`` when given."""
    spec: JsonObject = {
        "description": "Reads.",
        "model": {"connection": "reader-model"},
        "instructions": "Read.",
        "output": closed(ph={"type": "number"}) if output is None else output,
        "policy": {"maxTurns": 1},
    }
    if input_type is not None:
        spec["input"] = input_type
    return {
        "apiVersion": API,
        "kind": "Agent",
        "metadata": {"name": "reader", "version": "1.0.0"},
        "spec": spec,
    }


def suite(**spec: JsonValue) -> JsonObject:
    """Return the suite accuracy of the agent reader, with the members ``spec`` replaced."""
    base: JsonObject = {
        "target": {"kind": "agent", "uses": "reader@^1"},
        "dataset": {"file": "data.jsonl"},
        "metrics": {
            "match": {
                "class": "deterministic",
                "uses": "measure-ph@^1",
                "threshold": Decimal("0.9"),
            }
        },
    }
    return {
        "apiVersion": API,
        "kind": "EvalSuite",
        "metadata": {"name": "accuracy"},
        "spec": {**base, **spec},
    }


def lines(*records: object) -> bytes:
    return "".join(json.dumps(record) + "\n" for record in records).encode()


def run(
    data: bytes,
    target: JsonValue = None,
    *,
    codes: list[str] = SUITES,
) -> list[tuple[str, str, str]]:
    manifests: dict[str, JsonValue] = {
        "suite.yaml": suite(),
        "reader.yaml": agent(RECORD) if target is None else target,
        "skill.yaml": skill(),
    }
    found = check(codes, manifests, files={"data.jsonl": data})
    return [(d.code, d.pointer, d.message) for d in found]


GOOD: JsonObject = {"id": "r1", "input": {"vialId": "V-1"}}


def test_a_dataset_of_valid_records_is_valid() -> None:
    assert run(lines(GOOD, {"id": "r2", "input": {"vialId": "V-2"}, "expected": {"ph": 7}})) == []
    assert check(SUITES, {"suite.yaml": suite(), "reader.yaml": agent(RECORD)}) == []


@pytest.mark.parametrize(
    ("data", "problem"),
    [
        (b"", "holds no record"),
        (b"\xff\n", "is not UTF-8 text"),
        (b'{"id": "r1", "input": {}}', "does not end its last line with a line feed"),
        (b'{"id": "r1", "input": {}}\n\n', "has the empty line 2"),
        (b'{"id": "r1", "input": {}}\n  \n', "has the empty line 2"),
        (b'{"id": "r1", "input": {}}\n{"id": \n', "holds no JSON value on line 2"),
    ],
)
def test_a_dataset_that_is_not_json_lines_with_a_record_is_reported(
    data: bytes, problem: str
) -> None:
    manifests: dict[str, JsonValue] = {"suite.yaml": suite(), "reader.yaml": agent()}
    found = check(SUITES, manifests, files={"data.jsonl": data})
    assert where(found) == [("PGV107", "suite.yaml", DATASET)]
    assert told(found) == [
        (f"The dataset {problem}.", "Write one JSON object per line, at least one.")
    ]


def test_a_dataset_that_is_not_found_is_not_checked() -> None:
    manifests: dict[str, JsonValue] = {"suite.yaml": suite(), "data.jsonl": [1]}
    # The dataset names a document given already read, whose bytes are not known.
    assert [d.code for d in check(SUITES, manifests, files={}) if d.code in SUITES] == []
    assert check(SUITES, {"suite.yaml": suite()}, files={}) == []
    context = context_of(manifests, files={})
    one = next(m for m in context.manifests if m.source == "suite.yaml")
    assert dataset(context, one) is None


def test_a_dataset_is_read_once_for_every_rule() -> None:
    files: Files = {"data.jsonl": lines(GOOD)}
    context = context_of({"suite.yaml": suite()}, files=files)
    one = next(m for m in context.manifests if m.source == "suite.yaml")
    first = dataset(context, one)
    assert first == Dataset(((1, GOOD),))
    assert dataset(context, one) is first


def test_a_record_that_is_not_valid_is_reported_with_its_line() -> None:
    found = run(lines(GOOD, [1, 2], {"input": {}}))
    assert [(code, pointer) for code, pointer, _ in found] == [
        ("PGV108", DATASET),
        ("PGV108", DATASET),
    ]
    assert found[0][2].startswith("Line 2 of the dataset is not a valid record: ")
    assert found[1][2] == (
        "Line 3 of the dataset is not a valid record: Required property is missing: the required"
        ' members ["id"] are missing.'
    )
    manifests: dict[str, JsonValue] = {"suite.yaml": suite(), "reader.yaml": agent()}
    reported = check(SUITES, manifests, files={"data.jsonl": lines({"id": "r1"})})
    assert told(reported)[0][1] == (
        "Write the record as an object with an id and an input, and nothing else but expected"
        " and metadata."
    )


def test_a_record_identifier_used_twice_is_reported_with_its_lines() -> None:
    found = run(lines(GOOD, {"id": "r2", "input": {"vialId": "x"}}, GOOD, [], GOOD))
    assert [f for f in found if f[0] == "PGV109"] == [
        ("PGV109", DATASET, "The record identifier 'r1' is used on lines 1, 3, 5.")
    ]
    manifests: dict[str, JsonValue] = {"suite.yaml": suite(), "reader.yaml": agent()}
    twice = lines({"id": "a", "input": {}}, {"id": "a", "input": {}})
    found_twice = check(SUITES, manifests, files={"data.jsonl": twice})
    assert told(found_twice) == [
        ("The record identifier 'a' is used on lines 1, 2.", "Give each record its own identifier.")
    ]
    different = lines({"id": "c1", "input": {}}, {"id": "C1", "input": {}})
    assert check(SUITES, manifests, files={"data.jsonl": different}) == []


def test_a_record_not_of_the_types_of_the_target_is_reported() -> None:
    wrong_input = {"id": "r1", "input": {"vialId": 7}}
    wrong_output = {"id": "r2", "input": {"vialId": "V"}, "expected": {"ph": "seven"}}
    manifests: dict[str, JsonValue] = {"suite.yaml": suite(), "reader.yaml": agent(RECORD)}
    found = check(SUITES, manifests, files={"data.jsonl": lines(wrong_input, wrong_output)})
    assert where(found) == [("PGV110", "suite.yaml", DATASET), ("PGV110", "suite.yaml", DATASET)]
    assert told(found) == [
        (
            "Line 1: the input is not valid for 'reader': it is not a value of its input type.",
            "Write the input of the record as a value of the input type of 'reader'.",
        ),
        (
            "Line 2: the expected is not valid for 'reader': it is not a value of its output type.",
            "Write the expected of the record as a value of the output type of 'reader'.",
        ),
    ]


def test_an_input_left_out_is_the_closed_empty_object() -> None:
    assert run(lines({"id": "a", "input": {}}), agent()) == []
    assert [f[0] for f in run(lines({"id": "a", "input": {"x": 1}}), agent())] == ["PGV110"]


def test_each_suite_reads_its_own_dataset() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": suite(),
        "b.yaml": {**suite(dataset={"file": "other.jsonl"}), "metadata": {"name": "b"}},
        "reader.yaml": agent(),
    }
    files: Files = {"data.jsonl": lines({"id": "a", "input": {}}), "other.jsonl": b""}
    assert where(check(SUITES, manifests, files=files)) == [("PGV107", "b.yaml", DATASET)]


def test_a_process_is_a_target_too() -> None:
    target = process()
    data = lines({"id": "a", "input": {"vialId": 1}}, {"id": "b", "input": {"vialId": "v"}})
    manifests: dict[str, JsonValue] = {
        "suite.yaml": suite(target={"kind": "process", "uses": "check@^1"}),
        "check.yaml": target,
        "skill.yaml": skill(),
    }
    found = check(SUITES, manifests, files={"data.jsonl": data})
    assert [d.message for d in found] == [
        "Line 1: the input is not valid for 'check': it is not a value of its input type."
    ]


@pytest.mark.parametrize(
    "target",
    [
        agent({"$ref": "types/missing.schema.json"}),
        agent({"type": "string", "minLength": 3, "maxLength": 2}),
    ],
)
def test_a_type_that_is_not_used_checks_no_record(target: JsonObject) -> None:
    manifests: dict[str, JsonValue] = {"suite.yaml": suite(), "reader.yaml": target}
    files: Files = {
        "data.jsonl": lines({"id": "a", "input": 7}),
        "types/in.schema.json": b'{"type": "string"}',
    }
    assert [d.code for d in check(["PGV110"], manifests, files=files)] == []


def test_a_type_in_a_schema_file_checks_the_records() -> None:
    manifests: dict[str, JsonValue] = {
        "suite.yaml": suite(),
        "reader.yaml": agent({"$ref": "types/in.schema.json"}),
    }
    files: Files = {
        "data.jsonl": lines({"id": "a", "input": 7}, {"id": "b", "input": "text"}),
        "types/in.schema.json": b'{"type": "string"}',
    }
    found = check(["PGV110"], manifests, files=files)
    assert [d.message.partition(":")[0] for d in found] == ["Line 1"]


def test_a_type_with_references_within_it_is_used() -> None:
    typed = agent({"$defs": {"V": RECORD}, "$ref": "#/$defs/V"})
    assert [f[0] for f in run(lines({"id": "a", "input": {}}), typed)] == ["PGV110"]
    assert run(lines(GOOD), typed) == []


def test_a_target_that_does_not_resolve_checks_no_record() -> None:
    manifests: dict[str, JsonValue] = {"suite.yaml": suite()}
    assert check(["PGV110"], manifests, files={"data.jsonl": lines({"id": "a", "input": 7})}) == []


def judged(uses: str = "judge@^1", **spec: JsonValue) -> JsonObject:
    metric: JsonValue = {"class": "model-judged", "uses": uses, "threshold": Decimal("0.5")}
    return suite(metrics={"sound": metric}, **spec)


COMPOSITE: JsonObject = {
    "apiVersion": API,
    "kind": "Skill",
    "metadata": {"name": "judge", "version": "1.0.0"},
    "spec": {
        "description": "Judges.",
        "output": {"type": "number"},
        "effects": ["model.invoke"],
        "implementation": {
            "kind": "composite",
            "steps": [{"id": "a", "uses": "measure-ph@^1", "with": {"vialId": "v"}}],
            "result": "${ steps.a.output }",
        },
    },
}


def test_a_model_judged_metric_that_is_not_a_prompt_skill_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "suite.yaml": judged(judge={"connection": "judge"}),
        "judge.yaml": COMPOSITE,
        "skill.yaml": skill(),
    }
    found = check(SUITES, manifests)
    assert where(found) == [("PGV111", "suite.yaml", "/spec/metrics/sound/uses")]
    assert told(found) == [
        (
            "The model-judged metric 'judge' is not a prompt skill.",
            "Use a prompt skill as the judge of the metric.",
        )
    ]
    manifests["judge.yaml"] = skill("judge")
    assert check(SUITES, manifests) == []
    del manifests["judge.yaml"]
    assert check(SUITES, manifests) == []
    deterministic: dict[str, JsonValue] = {"suite.yaml": suite(), "skill.yaml": COMPOSITE}
    deterministic["suite.yaml"] = suite(
        metrics={"m": {"class": "deterministic", "uses": "judge@^1", "threshold": Decimal("0.5")}}
    )
    assert check(SUITES, deterministic) == []


def test_a_suite_with_a_model_judged_metric_has_a_judge() -> None:
    found = check(SUITES, {"suite.yaml": judged()})
    assert where(found) == [("PGV112", "suite.yaml", "/spec")]
    assert told(found) == [
        (
            "The suite has a model-judged metric but no judge.",
            "Add a judge with a connection of the type model-provider.",
        )
    ]
    assert check(SUITES, {"suite.yaml": suite()}) == []
    assert check(SUITES, {"suite.yaml": judged(judge={"connection": "j"})}) == []


@pytest.mark.parametrize(("currency", "assigned"), [("EUR", True), ("JPY", True), ("QQQ", False)])
def test_a_currency_that_iso_4217_does_not_assign_is_reported(
    currency: str, assigned: bool
) -> None:
    budgets: JsonValue = {"costPerCase": {"amount": 3, "currency": currency}}
    found = check(SUITES, {"suite.yaml": suite(budgets=budgets)})
    if assigned:
        assert found == []
        return
    assert where(found) == [("PGV113", "suite.yaml", "/spec/budgets/costPerCase/currency")]
    assert told(found) == [
        (
            f"'{currency}' is not a currency code of ISO 4217.",
            "Use an ISO 4217 code such as 'EUR'.",
        )
    ]
    assert check(SUITES, {"suite.yaml": suite(budgets={"latency": {"p50": "2s"}})}) == []


def test_the_currencies_of_iso_4217() -> None:
    assert len(CURRENCIES) > 150
    assert all(len(code) == 3 and code.isupper() for code in CURRENCIES)
    assert {"AED", "USD", "XXX", "XTS", "XAU", "ZWL"} <= CURRENCIES
    assert "HRK" not in CURRENCIES


# --- policies ----------------------------------------------------------------------------------


def policy(
    name: str = "release",
    environments: list[JsonValue] | None = None,
    gates: JsonObject | None = None,
) -> JsonObject:
    """Return a policy over ``environments`` with ``gates``, or a static gate only."""
    return {
        "apiVersion": API,
        "kind": "Policy",
        "metadata": {"name": name},
        "spec": {
            "environments": ["prod"] if environments is None else environments,
            "gates": gates or {"static": {}},
        },
    }


def test_two_policies_that_name_one_environment_are_both_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "a.yaml": policy("release", ["dev", "prod"]),
        "b.yaml": policy("strict", ["prod"]),
        "c.yaml": policy("other", ["test"]),
    }
    found = check(POLICIES, manifests)
    assert where(found) == [
        ("PGV114", "a.yaml", "/spec/environments/1"),
        ("PGV114", "b.yaml", "/spec/environments/0"),
    ]
    assert told(found) == [
        (
            "The environment 'prod' is also named by the policy 'strict'.",
            "Name the environment in one policy only.",
        ),
        (
            "The environment 'prod' is also named by the policy 'release'.",
            "Name the environment in one policy only.",
        ),
    ]


def test_policies_of_two_packages_may_name_one_environment() -> None:
    descriptor: JsonObject = {
        "apiVersion": API,
        "kind": "Package",
        "metadata": {"name": "a", "version": "1.0.0"},
        "spec": {},
    }
    manifests: dict[str, JsonValue] = {
        "a/processgrid.yaml": descriptor,
        "a/p.yaml": policy(),
        "b/processgrid.yaml": {**descriptor, "metadata": {"name": "b", "version": "1.0.0"}},
        "b/p.yaml": policy(),
    }
    assert check(POLICIES, manifests) == []


def scored(*metrics: str) -> JsonObject:
    return suite(
        metrics={
            name: {"class": "deterministic", "uses": "measure-ph@^1", "threshold": Decimal("0.5")}
            for name in metrics
        }
    )


def drift(*metrics: JsonValue, evaluation: JsonValue = None) -> JsonObject:
    """Return a policy with a drift gate on the suite accuracy; ``False`` leaves out evaluation."""
    gates: JsonObject = {
        "drift": {
            "suite": "accuracy",
            "metrics": list(metrics),
            "window": "3d",
            "maxDrift": Decimal("0.1"),
        }
    }
    if evaluation is not False:
        gates["evaluation"] = {"suites": ["accuracy"]} if evaluation is None else evaluation
    return policy(gates=gates)


def test_a_drift_metric_its_suite_lacks_is_reported() -> None:
    manifests: dict[str, JsonValue] = {
        "p.yaml": drift("match", "precision"),
        "s.yaml": scored("match", "recall"),
        "k.yaml": skill(),
    }
    found = check(POLICIES, manifests)
    assert where(found) == [("PGV115", "p.yaml", "/spec/gates/drift/metrics/1")]
    assert told(found) == [
        (
            "The suite 'accuracy' has no metric 'precision'.",
            "Name a metric of 'accuracy': match, recall.",
        )
    ]
    manifests["p.yaml"] = drift("recall")
    assert check(POLICIES, manifests) == []
    del manifests["s.yaml"]
    manifests["p.yaml"] = drift("precision")
    assert check(POLICIES, manifests) == []


def test_a_performance_gate_has_a_threshold() -> None:
    gate: JsonObject = {"suites": ["accuracy"]}
    found = check(POLICIES, {"p.yaml": policy(gates={"performance": gate})})
    assert where(found) == [("PGV116", "p.yaml", "/spec/gates/performance")]
    assert told(found) == [
        ("The performance gate has no threshold.", "Add latency or maxErrorRate.")
    ]
    thresholds: list[JsonObject] = [{"maxErrorRate": Decimal("0.1")}, {"latency": {"p95": "3s"}}]
    for threshold in thresholds:
        performance: JsonObject = {**gate, **threshold}
        assert check(POLICIES, {"p.yaml": policy(gates={"performance": performance})}) == []


def test_a_drift_gate_needs_its_suite_in_an_evaluation_gate() -> None:
    manifests: dict[str, JsonValue] = {"s.yaml": scored("match"), "k.yaml": skill()}
    evaluations: list[JsonValue] = [{"suites": ["other"]}, False]
    for evaluation in evaluations:
        manifests["p.yaml"] = drift("match", evaluation=evaluation)
        found = check(POLICIES, manifests)
        assert where(found) == [("PGV117", "p.yaml", "/spec/gates/drift")]
        assert told(found) == [
            (
                "The drift gate's suite 'accuracy' is not in an evaluation gate.",
                "List 'accuracy' in the evaluation gate.",
            )
        ]
    manifests["p.yaml"] = drift("match")
    assert check(POLICIES, manifests) == []
