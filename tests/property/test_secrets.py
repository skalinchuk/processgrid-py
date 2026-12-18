"""A secret never leaves the engine, whatever a skill does with it (``E-RED-1``).

The skill is given two secrets and puts them where the generated payload says: alone, in longer
strings, next to each other, as names of members, in the message, the payload or the type of an
error. Nothing that the engine stores, returns, logs or tells its telemetry holds either of them.
"""

import asyncio
import logging
import tempfile
from collections.abc import Iterator
from pathlib import Path

import pytest
from hypothesis import assume, event, given
from hypothesis import strategies as st
from tests.unit.runtime.bench import (
    TEXT,
    Bench,
    Journal,
    Package,
    call,
    code_skill,
    done,
    manifest,
    prepare,
    process,
    record,
)

from processgrid.core._json import JsonObject, JsonValue
from processgrid.runtime.deployment import Deployment
from processgrid.runtime.jsondata import write_json

FIRST, SECOND = "\x01", "\x02"
"""What stands for the secrets in a generated payload."""

CODE = """
import json

from processgrid.ports import TypedError

def weigh(task, call):
    secrets = call.connections["lims"].secrets

    def put(value):
        if isinstance(value, str):
            return value.replace("\\x01", secrets["one"]).replace("\\x02", secrets["two"])
        if isinstance(value, list):
            return [put(item) for item in value]
        if isinstance(value, dict):
            return {put(name): put(item) for name, item in value.items()}
        return value

    text, value = put(task["text"]), put(json.loads(task["value"]))
    match task["way"]:
        case "return":
            return {"text": text, "table": put(task["table"])}
        case "raise":
            raise ValueError(text, value)
        case "typed":
            raise TypedError("lab/broken", text, value)
        case _:
            raise TypedError(text, text, value)
"""

# A secret begins with characters that nothing else in a history has, so that finding them means
# that they came from the secret - also when the rest was escaped, as an exception writes it.
START = "@$"
secrets = st.text(st.characters(exclude_categories=("Cs", "Cc")), min_size=3).map(START.__add__)
texts = st.lists(
    st.sampled_from([FIRST, SECOND]) | st.text(st.characters(exclude_categories=("Cs", "Cc"))),
    max_size=4,
).map("".join)
payloads: st.SearchStrategy[JsonValue] = st.recursive(
    st.none() | st.booleans() | st.integers() | texts,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(texts, inner, max_size=3),
    max_leaves=8,
)
# The payload of an error has no type; the output of a skill has this one.
tables = st.dictionaries(texts, st.lists(st.dictionaries(texts, texts, max_size=2), max_size=2))
TABLE: JsonObject = {
    "type": "object",
    "additionalProperties": {
        "type": "array",
        "items": {"type": "object", "additionalProperties": TEXT},
    },
}
INPUT = record(text=TEXT, value=TEXT, table=TABLE, way=TEXT)
OUTPUT = record(text=TEXT, table=TABLE)


@pytest.fixture(scope="module")
def deployment() -> Iterator[Deployment]:
    """Return a package whose one skill is given both secrets."""
    environment: JsonObject = {
        "connections": {"lims": {"connection": "lims-prod"}},
        "secretStore": {"store": "vault"},
    }
    connection: JsonObject = {
        "type": "lab/lims",
        "secrets": {"one": {"secret": "first"}, "two": {"secret": "second"}},
    }
    named: JsonObject = {name: {"description": "One.", "required": True} for name in ("one", "two")}
    declared: JsonObject = {
        "description": "A database.",
        "configuration": record(),
        "secrets": named,
    }
    skill = code_skill(
        "weigh", input_type=INPUT, output_type=OUTPUT, connections={"lims": "lab/lims"}
    )
    steps: JsonObject = {"weigh": call("weigh"), "done": done("weigh")}
    package = Package(
        [
            manifest("Environment", "bench", environment, None),
            manifest("Connection", "lims-prod", connection, None),
            skill,
            process(steps, input_type=INPUT, output_type=OUTPUT),
        ],
        CODE,
        spec={"connectionTypes": {"lab/lims": declared}},
    )
    with tempfile.TemporaryDirectory() as directory:
        yield prepare(package, Path(directory))


def strings(value: JsonValue) -> Iterator[str]:
    """Yield every string in ``value``, names of members too."""
    match value:
        case str():
            yield value
        case list():
            for item in value:
                yield from strings(item)
        case dict():
            for name, item in value.items():
                yield from strings(name)
                yield from strings(item)
        case _:
            return


class _Kept(logging.Handler):
    def __init__(self) -> None:
        super().__init__()
        self.lines: list[str] = []

    def emit(self, record: logging.LogRecord) -> None:
        self.lines.append(self.format(record))


@given(
    first=secrets,
    second=secrets,
    text=texts,
    value=payloads,
    table=tables,
    way=st.sampled_from(["return", "raise", "typed", "type"]),
)
def test_no_secret_leaves_the_engine(  # noqa: PLR0917 - Hypothesis passes them by name
    deployment: Deployment,
    first: str,
    second: str,
    text: str,
    value: JsonValue,
    table: JsonObject,
    way: str,
) -> None:
    used = "".join(strings([text, table if way == "return" else value]))
    assume(FIRST in used or SECOND in used)
    # The input is recorded whole, with the parts that the skill makes no use of.
    assume(not any(START in given for given in strings([text, value, table])))
    task: JsonObject = {"text": text, "value": write_json(value), "table": table, "way": way}
    event(way)
    store, log = Journal(), _Kept()

    async def main() -> list[JsonValue]:
        bench = Bench(secrets={"first": first, "second": second}, store=store)
        run = await bench.start(deployment, task)
        final = await bench.final(run)
        told: list[JsonValue] = [final, *await bench.history(), *await bench.executor.history(run)]
        return [*told, *store.grown("r1"), *(each for _, each in bench.telemetry.events)]

    logging.getLogger().addHandler(log)
    try:
        everything = asyncio.run(main())
    finally:
        logging.getLogger().removeHandler(log)
    for found in (*strings(everything), *log.lines):
        assert first not in found
        assert second not in found
    # Not even the beginning of one that was cut.
    assert not any(START in found for found in strings(everything))
