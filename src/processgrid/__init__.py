"""ProcessGrid in Python: processes run inside a program.

``Engine`` loads a package, runs its processes and takes the answers of people; ``@skill`` makes a
Python function a skill; ``processgrid.sync.Engine`` is the engine for a program without an event
loop. The public API is what this module exports, and the API check compares it with the last
release. The adapters below ``processgrid.adapters`` implement the ports that are exported here.

A name is loaded when it is first used, so that importing a module of the pure core loads neither
the runtime nor what it needs.
"""

from importlib import import_module
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from processgrid.authoring import SkillError, skill
    from processgrid.core.diagnostics import Diagnostic
    from processgrid.engine import Engine, InvalidInputError, RunCancelledError, RunFailedError
    from processgrid.ports import (
        Call,
        Connection,
        ModelProvider,
        ModelRequest,
        ModelResponse,
        SecretStore,
        SkillExecutor,
        SkillRequest,
        ToolCall,
        TypedError,
        Usage,
    )
    from processgrid.runtime.deployment import InvalidPackageError
    from processgrid.runtime.directories import PathError
    from processgrid.runtime.executor import EngineError
    from processgrid.runtime.people import Approval, Task, TaskError

__all__ = [
    "Approval",
    "Call",
    "Connection",
    "Diagnostic",
    "Engine",
    "EngineError",
    "InvalidInputError",
    "InvalidPackageError",
    "ModelProvider",
    "ModelRequest",
    "ModelResponse",
    "PathError",
    "RunCancelledError",
    "RunFailedError",
    "SecretStore",
    "SkillError",
    "SkillExecutor",
    "SkillRequest",
    "Task",
    "TaskError",
    "ToolCall",
    "TypedError",
    "Usage",
    "skill",
]

_MODULES = {
    "authoring": ("SkillError", "skill"),
    "core.diagnostics": ("Diagnostic",),
    "engine": ("Engine", "InvalidInputError", "RunCancelledError", "RunFailedError"),
    "ports": (
        "Call",
        "Connection",
        "ModelProvider",
        "ModelRequest",
        "ModelResponse",
        "SecretStore",
        "SkillExecutor",
        "SkillRequest",
        "ToolCall",
        "TypedError",
        "Usage",
    ),
    "runtime.deployment": ("InvalidPackageError",),
    "runtime.directories": ("PathError",),
    "runtime.executor": ("EngineError",),
    "runtime.people": ("Approval", "Task", "TaskError"),
}
"""The module that has each name, as the imports above say to a type checker."""

if not TYPE_CHECKING:

    def __getattr__(name: str) -> object:
        """Load what is exported under ``name``."""
        for module, names in _MODULES.items():
            if name in names:
                found = getattr(import_module(f"processgrid.{module}"), name)
                globals()[name] = found
                return found
        raise AttributeError(f"module 'processgrid' has no attribute '{name}'")

    def __dir__() -> list[str]:
        """Return the names that the module exports, loaded or not."""
        return sorted({*globals(), *__all__})
