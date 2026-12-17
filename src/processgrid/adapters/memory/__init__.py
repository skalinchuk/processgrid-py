"""Adapters that keep everything in the memory of the process, for embedded runs and tests.

Nothing here outlives the process, and nothing here reaches a network: a history, a timer and a
recorded answer of a model are as long-lived as the engine that uses them.
"""

from processgrid.adapters.memory.clock import Clock, ManualClock, SystemClock
from processgrid.adapters.memory.scripted import (
    RecordedModelResponse,
    RecordedSkillResult,
    ScriptedModels,
    ScriptedSkills,
)
from processgrid.adapters.memory.secret_store import EnvironmentSecrets, MemorySecrets
from processgrid.adapters.memory.state_store import MemoryStore
from processgrid.adapters.memory.telemetry import MemoryTelemetry
from processgrid.adapters.memory.timers import MemoryTimers

__all__ = [
    "Clock",
    "EnvironmentSecrets",
    "ManualClock",
    "MemorySecrets",
    "MemoryStore",
    "MemoryTelemetry",
    "MemoryTimers",
    "RecordedModelResponse",
    "RecordedSkillResult",
    "ScriptedModels",
    "ScriptedSkills",
    "SystemClock",
]
