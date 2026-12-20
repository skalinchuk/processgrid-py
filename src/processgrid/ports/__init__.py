"""Ports: the protocols through which the runtime reaches the world.

Each is an asynchronous protocol that an adapter implements; the runtime is given the adapters and
imports none of them. Ports import only the core.

- ``StateStore``: keeps the histories of runs.
- ``Timers``: says what time it is, and calls back when a timer is due.
- ``ModelProvider``: calls a model.
- ``SecretStore``: supplies the values of secrets.
- ``SkillExecutor``: runs skills that the engine does not run itself.
- ``Telemetry``: receives a reduced copy of every recorded event.

``TypedError`` is how an adapter, and the code of a skill, reports a failure with an error type.
"""

from processgrid.ports.errors import TypedError
from processgrid.ports.models import (
    ModelConnection,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    Tool,
    ToolCall,
    ToolResult,
    Turn,
    Usage,
)
from processgrid.ports.secret_store import SecretStore
from processgrid.ports.skills import Call, Connection, SkillExecutor, SkillReplay, SkillRequest
from processgrid.ports.state_store import StateStore, StoreConflictError
from processgrid.ports.telemetry import Telemetry
from processgrid.ports.timers import Fire, Timers

__all__ = [
    "Call",
    "Connection",
    "Fire",
    "ModelConnection",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "SecretStore",
    "SkillExecutor",
    "SkillReplay",
    "SkillRequest",
    "StateStore",
    "StoreConflictError",
    "Telemetry",
    "Timers",
    "Tool",
    "ToolCall",
    "ToolResult",
    "Turn",
    "TypedError",
    "Usage",
]
