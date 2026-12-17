"""``@skill``: a Python function as a ``code`` skill, without a manifest written by hand.

The types of the input and of the output are derived from the annotations of the function, as
Pydantic describes them and ``processgrid.authoring.normalisation`` makes them types of the
profile. The manifest names the file of the function and those it is said to include, so the digest
of the skill covers their bytes: a change of the code is a change of the skill.
"""

import inspect
import re
import typing
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path

from processgrid.authoring.types import NativeType, SkillError
from processgrid.core._json import JsonObject, JsonValue
from processgrid.runtime.deployment import API_VERSION, Addition
from processgrid.runtime.functions import SIGNATURE, Signature, SkillCode

_ADDITION = "__processgrid_skill__"


def _own_name(function: object) -> str:
    return str(getattr(function, "__qualname__", function))


def _kebab(name: str) -> str:
    """Return the name of a skill for the name of a function: ``weigh_sample``, ``weigh-sample``."""
    last = name.rpartition(".")[2]
    return re.sub(r"(?<=[a-z0-9])(?=[A-Z])|_+", "-", last).strip("-").lower()


def _annotations(function: object, name: str) -> tuple[object, object]:
    """Return the types of the input and of the output."""
    callable_ = typing.cast("Callable[[object], object]", function)
    parameters = list(inspect.signature(callable_).parameters.values())
    positional = [
        each
        for each in parameters
        if each.kind in (each.POSITIONAL_ONLY, each.POSITIONAL_OR_KEYWORD)
    ]
    if len(positional) not in (1, 2) or len(positional) != len(parameters):
        raise SkillError(f"{name} must take its input, and after it nothing but the Call")
    try:
        hints = typing.get_type_hints(callable_, include_extras=True)
    except NameError as problem:
        raise SkillError(f"an annotation of {name} cannot be read: {problem}") from problem
    first = positional[0].name
    if first not in hints or "return" not in hints:
        raise SkillError(f"{name} must annotate its input and what it returns")
    return hints[first], hints["return"]


def _sources(function: object, name: str, include: Iterable[str]) -> dict[str, bytes]:
    """Return the file of ``function`` and the included ones, by their paths from its directory."""
    if "<" in name:
        raise SkillError(f"{name} is not at the top level of a module or of a class")
    path = inspect.getsourcefile(typing.cast("Callable[[object], object]", function))
    if path is None or not Path(path).is_file():
        raise SkillError(f"{name} is in no source file, so its code has no digest")
    file = Path(path)
    found = {file.name: file.read_bytes()}
    for each in include:
        try:
            found[each] = (file.parent / each).read_bytes()
        except OSError as problem:
            raise SkillError(f"{name} includes {each}, which cannot be read") from problem
    return found


def skill[F](  # noqa: PLR0913 - the members of a manifest
    *,
    effects: Iterable[str],
    name: str | None = None,
    version: str = "1.0.0",
    description: str | None = None,
    connections: Mapping[str, str] | None = None,
    include: Iterable[str] = (),
) -> Callable[[F], F]:
    """Make a function a skill that ``Engine.load`` can add to a package.

    The function takes the input and, when it has a second parameter, the ``Call`` with the
    idempotency key and the connections. It may be a coroutine function. It stays what it was: it
    can be called and tested as before.

    Args:
        effects: what the skill does to the world, such as ``network.read``; empty for nothing.
        name: the name of the skill, by default that of the function in kebab case.
        version: the version of the skill.
        description: what it does, by default the docstring of the function.
        connections: the connection types it needs, by the names it gives the connections.
        include: the other source files that it uses, from the directory of its own file. They
            enter the digest of the skill.

    Raises:
        SkillError: when the function cannot be a skill, with the diagnostics of its types.

    """

    def decorate(function: F) -> F:
        own = _own_name(function)
        given, returned = _annotations(function, own)
        read, write = NativeType(given, "validation"), NativeType(returned, "serialization")
        files = _sources(function, own, include)
        said = description or inspect.getdoc(function)
        if not said:
            raise SkillError(f"{own} needs a docstring or a description: it says what it is for")
        entry, *others = files
        source: JsonObject = {"file": entry}
        if others:
            source["include"] = [{"file": each} for each in others]
        spec: JsonObject = {
            "description": said,
            "input": read.schema,
            "output": write.schema,
            "effects": list[JsonValue](effects),
            "implementation": {
                "kind": "code",
                "runtime": "python",
                "function": own,
                "source": source,
            },
        }
        if connections:
            spec["connections"] = dict(connections)
        manifest: JsonObject = {
            "apiVersion": API_VERSION,
            "kind": "Skill",
            "metadata": {"name": name or _kebab(own), "version": version},
            "spec": spec,
        }
        code = typing.cast("SkillCode", function)
        setattr(function, SIGNATURE, Signature(read.read, write.write))
        setattr(function, _ADDITION, Addition(manifest, files, code))
        return function

    return decorate


def addition_of(function: object) -> Addition:
    """Return the skill that ``@skill`` made of ``function``."""
    found: object = getattr(function, _ADDITION, None)
    if not isinstance(found, Addition):
        raise SkillError(f"{_own_name(function)} is not decorated with @skill")
    return found
