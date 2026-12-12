"""The generated models type manifests read by the core: frozen, closed where the schema is."""

from decimal import Decimal

import pytest
from pydantic import BaseModel, ValidationError

from processgrid import _spec
from processgrid.core._json import JsonValue
from processgrid.core.documents import Parsed, read_yaml
from processgrid.core.model import (
    MANIFEST_KINDS,
    SCHEMAS,
    STEP_KINDS,
    TRIGGER_TYPES,
    ClosedModel,
    OpenModel,
    load,
)
from processgrid.core.model._generated import ModelParameters, Process

PROCESS = b"""\
apiVersion: processgrid/v1alpha1
kind: Process
metadata:
  name: sample-intake
  version: 1.2.0
spec:
  input:
    type: object
    additionalProperties: false
  output: {}
  start: wait
  steps:
    wait:
      kind: wait
      until:
        type: duration
        duration: 15m
      next: done
    done:
      kind: end
      output: ${ steps }
"""


def manifest(text: bytes) -> JsonValue:
    reading = read_yaml(text)
    assert isinstance(reading, Parsed)
    return reading.value


def test_every_manifest_kind_step_kind_and_trigger_type_has_a_model() -> None:
    assert set(MANIFEST_KINDS) == {
        "Agent",
        "Connection",
        "Environment",
        "EvalSuite",
        "Package",
        "Policy",
        "Process",
        "Skill",
        "Trigger",
    }
    assert set(STEP_KINDS) == {
        "agent",
        "branch",
        "end",
        "human",
        "map",
        "parallel",
        "set",
        "skill",
        "subprocess",
        "wait",
    }
    assert set(TRIGGER_TYPES) == {
        "api",
        "channel",
        "condition",
        "event",
        "manual",
        "schedule",
        "state",
        "webhook",
    }


@pytest.mark.parametrize(
    ("registry", "member"),
    [(MANIFEST_KINDS, "kind"), (STEP_KINDS, "kind"), (TRIGGER_TYPES, "type")],
)
def test_each_model_is_registered_under_its_own_constant(
    registry: dict[str, type[BaseModel]], member: str
) -> None:
    for name, model in registry.items():
        field = model.model_fields[member]
        assert field.annotation is not None
        assert repr(name) in repr(field.annotation)


def test_every_schema_of_the_vendored_index_has_a_model() -> None:
    assert set(SCHEMAS) == set(_spec.schemas())


def test_a_process_loads_with_its_steps_told_apart_by_kind() -> None:
    process = load("process", manifest(PROCESS))
    assert isinstance(process, Process)
    steps = process.spec.steps
    assert type(steps["wait"]) is STEP_KINDS["wait"]
    assert type(steps["done"]) is STEP_KINDS["end"]
    assert process.api_version == "processgrid/v1alpha1"


def test_a_model_is_frozen() -> None:
    process = load("process", manifest(PROCESS))
    assert isinstance(process, Process)
    assert isinstance(process, ClosedModel)
    with pytest.raises(ValidationError, match="frozen"):
        setattr(process, "kind", "Process")  # noqa: B010 - an assignment mypy refuses as well


def test_a_closed_record_refuses_a_member_it_does_not_declare() -> None:
    data = manifest(PROCESS)
    assert isinstance(data, dict)
    with pytest.raises(ValidationError, match="Extra inputs are not permitted"):
        load("process", {**data, "status": {}})


def test_a_step_of_an_unknown_kind_is_refused() -> None:
    data = manifest(PROCESS.replace(b"kind: end", b"kind: stop"))
    with pytest.raises(ValidationError, match="does not match any of the expected tags"):
        load("process", data)


def test_open_records_keep_the_members_they_do_not_declare() -> None:
    open_models: list[type[OpenModel]] = [
        model
        for model in SCHEMAS.values()
        if isinstance(model, type) and issubclass(model, OpenModel)
    ]
    for model in open_models:
        assert model.model_config.get("extra") == "allow"
        assert model.model_config.get("frozen") is True


def test_numbers_stay_exact() -> None:
    fraction = ModelParameters.model_validate({"temperature": Decimal("0.10")})
    assert fraction.temperature == Decimal("0.10")
    assert isinstance(fraction.temperature, Decimal)
    whole = ModelParameters.model_validate({"temperature": 1})
    assert type(whole.temperature) is int


def test_a_schema_that_is_no_record_loads_as_its_type() -> None:
    assert load("name", "sample-intake") == "sample-intake"
    with pytest.raises(ValidationError):
        load("name", 1)


def test_an_unknown_schema_name_is_refused() -> None:
    with pytest.raises(KeyError):
        load("nothing", {})
