"""The decide corpus: the interpreter returns the commands that every entry expects.

An entry is checked at its end and at each earlier external event of its history, where the events
that follow must be those of the commands that the interpreter returns there.

An entry that needs a step kind without a module is skipped with a reason that names the kind.
"""

from collections.abc import Iterator
from functools import cache
from itertools import pairwise
from pathlib import Path

import pytest

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, read_document
from processgrid.core.interpreter import (
    Command,
    Event,
    Manifests,
    PinnedManifest,
    Unbuilt,
    command_json,
    decide,
    read_history,
)
from processgrid.core.interpreter.commands import recorded
from processgrid.core.interpreter.events import event_json, is_external

CORPUS = Path(__file__).resolve().parents[2] / "corpus" / "decide"
FILLED_IN = ("time", "fireAt")
"""The members of an event that the engine fills in when it applies a command."""
REDUCED = "decide-run-ended-and-reduced"
"""The entry whose history payload capture has reduced: its values are not those decided on."""


def _entries() -> Iterator[JsonObject]:
    for path in sorted(CORPUS.glob("*.yaml")):
        read = read_document(path.read_bytes(), "yaml", source=path.name)
        assert isinstance(read, Parsed)
        assert isinstance(read.value, dict)
        for entry in _list(read.value["entries"]):
            yield _object(entry)


def _object(value: JsonValue) -> JsonObject:
    assert isinstance(value, dict)
    return value


def _list(value: JsonValue) -> list[JsonValue]:
    assert isinstance(value, list)
    return value


ENTRIES = {str(entry["id"]): entry for entry in _entries()}


@cache
def _world(entry: str) -> tuple[Manifests, tuple[Event, ...]]:
    given = _object(ENTRIES[entry]["given"])
    pinned = [PinnedManifest("lab", _object(m)) for m in _object(given["manifests"]).values()]
    history = read_history(_object(event) for event in _list(given["history"]))
    return Manifests(pinned, _spec.schema_set()), history


def _decided(entry: str, length: int) -> tuple[Command, ...]:
    """Return the commands after the first ``length`` events, or skip the test."""
    manifests, history = _world(entry)
    found = decide(manifests, history[:length])
    if isinstance(found, Unbuilt):
        pytest.skip(found.describe())
    return found


@pytest.mark.parametrize("entry", ENTRIES)
def test_the_commands_of_an_entry_are_those_it_expects(entry: str) -> None:
    expected = _object(ENTRIES[entry]["expect"])["commands"]
    found = [command_json(command) for command in _decided(entry, len(_world(entry)[1]))]
    assert found == expected, ENTRIES[entry]["reason"]


def _reactions() -> Iterator[tuple[str, int, int]]:
    """Yield each earlier reaction: the entry, the length of its history and where it ends."""
    for entry in ENTRIES:
        if entry == REDUCED:
            continue
        history = _world(entry)[1]
        outside = [at for at, event in enumerate(history, 1) if is_external(event)]
        for length, following in pairwise(outside):
            yield entry, length, following - 1


@pytest.mark.parametrize(("entry", "length", "end"), list(_reactions()))
def test_the_history_of_an_entry_is_what_the_interpreter_decided(
    entry: str, length: int, end: int
) -> None:
    history = _world(entry)[1]
    decided = enumerate(_decided(entry, length), length + 1)
    events = [event_json(recorded(command, at)) for at, command in decided]
    assert [_decided_part(event) for event in events] == [
        _decided_part(event_json(event)) for event in history[length:end]
    ]


def _decided_part(event: JsonObject) -> JsonObject:
    return {name: value for name, value in event.items() if name not in FILLED_IN}
