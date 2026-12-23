"""The public API: the names it has, each with a docstring and type annotations.

The public API of the engine is what the public modules export in ``__all__``; every other module
is internal. ``PUBLIC`` is the record of it: a name that is added to or removed from the API fails
the test until the record is changed with it, so that a change of the API is always deliberate. The
``api`` check of ``scripts/verify.sh`` compares the API with the previous release.

The source is read with griffe, as the ``api`` check reads it. Every public name must have a
docstring; a function or method every parameter and its return annotated; a class a docstring, and
each of its public methods (and ``__init__``) and attributes what a function or a name must have.
"""

import importlib
from pathlib import Path

import griffe
import pytest

ROOT = Path(__file__).resolve().parents[2]

PUBLIC: dict[str, tuple[str, ...]] = {
    "processgrid": (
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
    ),
    "processgrid.sync": ("Engine",),
    "processgrid.checking": (
        "admits",
        "evaluate",
        "scopes",
        "scopes_files",
        "validate",
        "validate_files",
    ),
    "processgrid.ports": (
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
    ),
    "processgrid.adapters.memory": (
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
    ),
}
"""The public modules and the names each exports: the public API of the engine."""

INTERNAL = (
    "processgrid.core",
    "processgrid.runtime",
    "processgrid.authoring",
    "processgrid.cli",
    "processgrid.adapters",
)
"""The packages that say that they are internal: none of their names is public by being there."""

_SELF = frozenset({"self", "cls"})


def _function_problems(function: griffe.Function, path: str) -> list[str]:
    found: list[str] = []
    if function.docstring is None:
        found.append(f"{path}: no docstring")
    for parameter in function.parameters:
        if parameter.annotation is None and parameter.name not in _SELF:
            found.append(f"{path}: the parameter {parameter.name} has no type annotation")
    if function.returns is None:
        found.append(f"{path}: the return has no type annotation")
    return found


def _attribute_problems(attribute: griffe.Attribute, path: str, *, member: bool) -> list[str]:
    found: list[str] = []
    if attribute.annotation is None:
        found.append(f"{path}: no type annotation")
    if not member and attribute.docstring is None:
        found.append(f"{path}: no docstring")
    return found


def _class_problems(found_class: griffe.Class, path: str) -> list[str]:
    found: list[str] = []
    if found_class.docstring is None:
        found.append(f"{path}: no docstring")
    for name, member in found_class.members.items():
        if member.is_alias or (name.startswith("_") and name != "__init__"):
            continue
        if name == "__init__" and "dataclass" in found_class.labels:
            continue  # written by the dataclass from its fields, which are checked
        where = f"{path}.{name}"
        if isinstance(member, griffe.Function):
            found += _function_problems(member, where)
        elif isinstance(member, griffe.Attribute):
            found += _attribute_problems(member, where, member=True)
    return found


def problems(found: griffe.Object | griffe.Alias, path: str) -> list[str]:
    """Return what the public name ``path`` lacks: a docstring or a type annotation."""
    target = found.final_target if isinstance(found, griffe.Alias) else found
    if isinstance(target, griffe.Function):
        return _function_problems(target, path)
    if isinstance(target, griffe.Class):
        return _class_problems(target, path)
    if isinstance(target, griffe.Attribute):
        return _attribute_problems(target, path, member=False)
    if isinstance(target, griffe.TypeAlias):
        return [] if target.docstring is not None else [f"{path}: no docstring"]
    return [f"{path}: a {target.kind.value} is not a name the API may export"]


def public_names(package: griffe.Module) -> dict[str, griffe.Object | griffe.Alias]:
    """Return every public name of the loaded ``package`` by its path, as ``PUBLIC`` lists them."""
    found: dict[str, griffe.Object | griffe.Alias] = {}
    for module, names in PUBLIC.items():
        loaded = package if module == package.path else package[module.removeprefix("processgrid.")]
        for name in names:
            found[f"{module}.{name}"] = loaded[name]
    return found


@pytest.fixture(scope="module")
def package() -> griffe.Module:
    loaded = griffe.load("processgrid", search_paths=[ROOT / "src"], resolve_aliases=True)
    assert isinstance(loaded, griffe.Module)
    return loaded


def test_every_public_name_has_a_docstring_and_types(
    package: griffe.Module, capsys: pytest.CaptureFixture[str]
) -> None:
    names = public_names(package)
    found = [problem for path, name in names.items() for problem in problems(name, path)]
    with capsys.disabled():
        print(f"\npublic API: {len(names)} names in {len(PUBLIC)} modules, {len(found)} problems")
    assert len(names) > 0
    assert not found, "\n".join(found)


@pytest.mark.parametrize("module", sorted(PUBLIC))
def test_each_public_module_exports_what_the_record_says(module: str) -> None:
    exported = importlib.import_module(module).__all__
    assert sorted(exported) == sorted(PUBLIC[module])
    assert len(set(exported)) == len(exported)


@pytest.mark.parametrize("module", sorted(PUBLIC))
def test_each_public_name_can_be_imported(module: str) -> None:
    loaded = importlib.import_module(module)
    for name in PUBLIC[module]:
        assert getattr(loaded, name) is not None


@pytest.mark.parametrize("module", INTERNAL)
def test_each_internal_package_says_so(module: str) -> None:
    documented = importlib.import_module(module).__doc__ or ""
    assert "internal" in documented.lower(), f"{module} does not say that it is internal"


def test_the_top_level_names_the_public_modules() -> None:
    documented = importlib.import_module("processgrid").__doc__ or ""
    for module in PUBLIC:
        assert f"``{module}``" in documented or module == "processgrid", module


# The check fails on what it should: each seeded fault on its own.

SEEDED = '''
"""A module of seeded faults."""

__all__ = ["documented", "undocumented", "untyped", "Thing", "VALUE", "BARE", "Alias", "Bare"]

from dataclasses import dataclass


def documented(value: int) -> int:
    """Return ``value``."""
    return value


def undocumented(value: int) -> int:
    return value


def untyped(value) -> int:
    """Return ``value``."""
    return value


class Thing:
    """A thing."""

    size: int
    colour = "red"

    def grow(self, by: int):
        """Grow by ``by``."""

    def shrink(self, by: int) -> None:
        pass


VALUE: int = 1
"""A value."""

BARE = 2

type Alias = int
"""An alias."""

type Bare = int


@dataclass
class Record:
    """A record."""

    size: int
'''


@pytest.fixture(scope="module")
def seeded(tmp_path_factory: pytest.TempPathFactory) -> griffe.Module:
    directory = tmp_path_factory.mktemp("seeded")
    (directory / "seeded.py").write_text(SEEDED)
    loaded = griffe.load("seeded", search_paths=[directory])
    assert isinstance(loaded, griffe.Module)
    return loaded


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("documented", []),
        ("undocumented", ["seeded.undocumented: no docstring"]),
        ("untyped", ["seeded.untyped: the parameter value has no type annotation"]),
        (
            "Thing",
            [
                "seeded.Thing.colour: no type annotation",
                "seeded.Thing.grow: the return has no type annotation",
                "seeded.Thing.shrink: no docstring",
            ],
        ),
        ("VALUE", []),
        ("Alias", []),
        ("Bare", ["seeded.Bare: no docstring"]),
        ("Record", []),
        ("BARE", ["seeded.BARE: no type annotation", "seeded.BARE: no docstring"]),
    ],
)
def test_a_seeded_fault_is_found(seeded: griffe.Module, name: str, expected: list[str]) -> None:
    assert sorted(problems(seeded[name], f"seeded.{name}")) == sorted(expected)


def test_a_module_is_not_a_name_to_export(package: griffe.Module) -> None:
    assert problems(package["sync"], "processgrid.sync") == [
        "processgrid.sync: a module is not a name the API may export"
    ]
