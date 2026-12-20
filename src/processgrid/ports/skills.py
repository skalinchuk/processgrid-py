"""The port of skills, and what every skill is given beside its input."""

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal, Protocol, runtime_checkable

from processgrid.core._json import JsonObject, JsonValue


@dataclass(frozen=True, slots=True)
class Connection:
    """A connection of a skill, as its environment binds it, with its secrets resolved."""

    name: str
    """The name of the ``Connection`` manifest."""
    type: str
    configuration: JsonObject
    secrets: Mapping[str, str] = field(default_factory=dict[str, str], repr=False)
    """The values of the secrets by the names that the connection type gives them."""


@dataclass(frozen=True, slots=True)
class Call:
    """What a skill is given beside its input, the same for every delivery of an attempt."""

    key: str
    """The idempotency key: the same for every attempt of the call (``E-KEY-2``)."""
    attempt: int = 1
    connections: Mapping[str, Connection] = field(default_factory=dict[str, Connection])
    """The connections of the skill by their local names."""


@dataclass(frozen=True, slots=True)
class SkillRequest:
    """A skill to run: what it is, its input and its ``Call``."""

    package: str
    name: str
    version: str
    manifest: JsonObject
    input: JsonValue
    call: Call


class SkillExecutor(Protocol):
    """Runs skills in place of the engine, such as those of a runtime it does not have.

    The engine validates the input before and the output after. An executor is given what a skill
    of the engine is: the connections that the skill declares, with their secrets (``C-APPLY-7``).
    """

    def runs(self, package: str, name: str) -> bool:
        """Whether the executor runs the skill ``name`` of ``package``."""
        ...

    async def run(self, request: SkillRequest) -> JsonValue:
        """Run the skill and return its output; ``TypedError`` for a typed failure."""
        ...


@runtime_checkable
class SkillReplay(SkillExecutor, Protocol):
    """A ``SkillExecutor`` that executes nothing: it gives back results that were recorded.

    It is given no connections, so a run with recordings needs no secret of the skills they stand
    for.
    """

    replays: Literal[True]
