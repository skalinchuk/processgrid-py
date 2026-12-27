"""Validation and expressions on data, in the formats of the specification's conformance cases.

A tool that judges manifests without running them, such as a checker of an authoring benchmark,
needs the engine's verdict and nothing else. These functions take the ``given`` of a conformance
case of the specification this engine pins (``validation`` or ``expression``) as JSON data and
return what such a case expects of an engine, so their input and output are those of the published
case formats: ``validate`` the outcome and the diagnostics of the manifests and files, ``evaluate``
the outcome, the type and the value of one expression. ``scopes`` gives, for every place of a
manifest that holds expressions, the types of the variables that validation derives there.
``validate_files`` and ``scopes_files`` do the same for a package given wholly as files, with no
manifest embedded, which a validation case cannot be. ``admits`` tells whether a value is a value
of a type, by the validation the engine applies to the values of a manifest.

Each ``given`` is first validated against its definition in the release's
``conformance/case.schema.json`` (``validationGiven`` or ``expressionGiven``), then by the rules
that the case format's ``conformance/README.md`` adds to it and that no JSON Schema can express: a
validation case gives at least one manifest, never names a file as it names a manifest, and its
``now`` is an instant that exists; the type of a variable of an expression case is a schema of the
type profile, and its value is a value of that type exactly when ``valueOutsideType`` is not true.
A ``given`` that its case format rejects is a defect of the caller, ``ValueError`` naming the first
thing wrong with it. Every ``given`` the format accepts has a result.
"""

from functools import cache
from typing import TYPE_CHECKING

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import Checked, Failed, Form, check
from processgrid.core.cel import evaluate as run
from processgrid.core.cel.types import export
from processgrid.core.cel.validity import Declared
from processgrid.core.diagnostics import ABSENT, Diagnostic
from processgrid.core.schema.assignability.formats import date_time
from processgrid.core.schema.profile import check_profile
from processgrid.core.schema.reduction import shown
from processgrid.core.schema.types import Type
from processgrid.core.validator import World, accept
from processgrid.core.validator import validate as checked
from processgrid.core.validator.scope import places

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["admits", "evaluate", "scopes", "scopes_files", "validate", "validate_files"]

_CASES = "conformance/case.schema.json"
_SHARED = ("schemas/common/diagnostic.schema.json",)
"""The schemas the case format refers to, beside its own."""
_GIVEN = "urn:processgrid:checking:given"
_PROFILE = "profiles/json-schema-profile.schema.json"
"""The meta-schema of the type profile."""
_VALIDATION = "the given of a validation case"

_LANGUAGE = "cel"
_FORMS: tuple[Form, ...] = ("expression", "manifest-string", "member")


def _documents(definition: str) -> dict[str, JsonValue]:
    """Return the schemas of the case format, by their ``$id``, and one that is ``definition``.

    They are those of the release ``_spec`` reads, loaded once for each release.
    """
    return _release_documents(definition, _spec.current())


@cache
def _release_documents(definition: str, release: _spec.Release | None) -> dict[str, JsonValue]:
    del release  # the key of the cache: ``_spec.read`` reads the release that is current
    documents: dict[str, JsonValue] = {}
    for path in (_CASES, *_SHARED):
        schema = _object(_spec.read(path), path)
        documents[str(schema["$id"])] = schema
    case = str(_object(_spec.read(_CASES), _CASES)["$id"])
    documents[_GIVEN] = {"$ref": f"{case}#/$defs/{definition}"}
    return documents


def _conforming(given: JsonValue, definition: str, what: str) -> None:
    """Refuse ``given`` with ``ValueError`` unless the case format's ``definition`` accepts it."""
    found = _spec.schema_set().validate_value(given, _documents(definition), _GIVEN)
    if found is None:
        raise ValueError(f"{what} cannot be checked against the case format")
    if found:
        first = found[0]
        raise ValueError(
            f"{what} is not of the case format at {shown(first.pointer)}: {first.message}"
        )


def _object(value: JsonValue, what: str) -> JsonObject:
    if not isinstance(value, dict):
        raise ValueError(f"{what} is not an object")
    return value


def _form(value: JsonValue) -> Form:
    for form in _FORMS:
        if form == value:
            return form
    raise ValueError(f"the form {value!r} is not one of {', '.join(_FORMS)}")


def _diagnostics(found: tuple[Diagnostic, ...] | list[Diagnostic]) -> list[JsonValue]:
    return [diagnostic.to_json() for diagnostic in found]


def _checked_world(case: JsonObject, what: str) -> World:
    """Return the world of a ``given`` its schema accepts, once its ``now`` is an instant."""
    now = case.get("now")
    if isinstance(now, str) and not date_time(now):
        # The schema checks the form of the text only: 2026-02-30T00:00:00Z has that form.
        raise ValueError(
            f"{what} is not of the case format at {shown('/now')}: {now!r} is no instant"
        )
    return World.from_case(case)


def _world(given: JsonValue) -> World:
    _conforming(given, "validationGiven", _VALIDATION)
    case = _object(given, _VALIDATION)
    if case.get("manifests") == {}:
        raise ValueError(
            f"{_VALIDATION} is not of the case format at {shown('/manifests')}: it gives no"
            " manifest; a package given wholly as files is validated by validate_files"
        )
    return _checked_world(case, _VALIDATION)


def _files_world(files: JsonValue, given: JsonValue) -> World:
    what = "the files of a package and the given beside them"
    beside = _object({} if given is None else given, "the given beside the files")
    for member in ("manifests", "files"):
        if member in beside:
            raise ValueError(f"the given beside the files has {member}, which it cannot have")
    case: JsonObject = {**beside, "manifests": {}, "files": files}
    _conforming(case, "validationGiven", what)
    world = _checked_world(case, what)
    if not world.documents:
        raise ValueError("the files of the package hold no file of manifests: nothing to check")
    return world


def _verdict(world: World) -> JsonObject:
    found = checked(world, _spec.schema_set())
    errors = any(diagnostic.severity == "error" for diagnostic in found)
    return {"outcome": "invalid" if errors else "valid", "diagnostics": _diagnostics(found)}


def validate(given: JsonValue) -> JsonObject:
    """Validate the manifests and files of the ``given`` of a ``validation`` case.

    Return ``{"outcome": "valid" | "invalid", "diagnostics": [...]}``: the diagnostics in the
    specification's format and order, ``invalid`` when one of them is an error.
    """
    return _verdict(_world(given))


def validate_files(files: JsonValue, *, given: JsonValue = None) -> JsonObject:
    """Validate a package given wholly as files, with no manifest embedded.

    ``files`` has the form of ``files`` in a validation case: every file of the package, the
    descriptor ``processgrid.yaml`` and the manifests included, by its name. ``given`` holds the
    other contexts a validation case may give (``environment``, ``registry`` and ``now``), and
    neither ``manifests`` nor ``files``; ``None`` gives none. The files are read as a validation
    case reads its ``files``, and the result is that of ``validate``. Files that hold no file of
    manifests leave nothing to check: ``ValueError``, as for every input the case format refuses.
    """
    return _verdict(_files_world(files, given))


def evaluate(given: JsonValue) -> JsonObject:
    """Check and evaluate the expression of the ``given`` of an ``expression`` case.

    The expression is checked against the types of its variables, then evaluated with their
    values. Return the output of the case format: ``outcome`` ``value`` with ``value`` and
    ``type``, ``absent`` with ``type``, or ``type-error`` or ``evaluation-error`` with
    ``diagnostics``. Only the language ``cel`` is known.
    """
    what = "the given of an expression case"
    _conforming(given, "expressionGiven", what)
    case = _object(given, what)
    language = case.get("language")
    if language != _LANGUAGE:
        raise ValueError(f"the expression language {language!r} is not known; only 'cel' is")
    form = _form(case.get("form", "expression"))
    expression = case.get("expression")
    if not isinstance(expression, str):
        raise ValueError("the expression is not a string")
    types: dict[str, Type] = {}
    values: dict[str, JsonValue] = {}
    for name, variable in _object(case.get("variables", {}), "the variables").items():
        declared = _object(variable, f"the variable {name}")
        if "type" not in declared or "value" not in declared:
            raise ValueError(f"the variable {name} lacks its type or its value")
        types[name] = _variable_type(name, declared)
        values[name] = declared["value"]
    found = check(expression, types, form=form)
    if not isinstance(found, Checked):
        return {"outcome": "type-error", "diagnostics": _diagnostics(found.diagnostics)}
    result = run(found, values)
    if isinstance(result, Failed):
        return {"outcome": "evaluation-error", "diagnostics": _diagnostics(result.diagnostics)}
    if result is ABSENT:
        return {"outcome": "absent", "type": found.schema()}
    return {"outcome": "value", "value": result, "type": found.schema()}


def _variable_type(name: str, declared: JsonObject) -> Type:
    """Return the type of a variable once it is a profile schema that its value lies in or not.

    The value lies in the type exactly when ``valueOutsideType`` is not true.
    """
    schema = declared["type"]
    problems = _spec.schema_set().validate(schema, _PROFILE) or check_profile(Type(schema))
    if problems:
        first = problems[0]
        raise ValueError(
            f"the type of the variable {name} is not a schema of the type profile at"
            f" {shown(first.pointer)}: {first.message}"
        )
    found = Type(schema)
    outside = declared.get("valueOutsideType") is True
    if Declared(found).admits(declared["value"]) is outside:
        raise ValueError(
            f"the value of the variable {name} is a value of its type, but valueOutsideType says"
            " that it is not"
            if outside
            else f"the value of the variable {name} is not a value of its type, and"
            " valueOutsideType does not say so"
        )
    return found


def _places(world: World) -> list[JsonObject]:
    context, _ = accept(world, _spec.schema_set())
    found: list[JsonObject] = []
    for manifest in context.manifests:
        for place in places(context, manifest):
            variables: Mapping[str, Type] = place.variables.types
            found.append(
                {
                    "manifest": manifest.source,
                    "pointer": place.pointer,
                    "variables": {
                        name: {} if name in place.variables.unknown else export(found_type)
                        for name, found_type in variables.items()
                    },
                    "requires": place.requires,
                    "form": place.form,
                }
            )
    return found


def scopes(given: JsonValue) -> list[JsonObject]:
    """Return the places that hold expressions in the manifests of a validation case's ``given``.

    Each is ``{"manifest", "pointer", "variables", "requires", "form"}``: the name of the manifest
    in ``manifests``, the JSON pointer of the place, the schema of each variable that validation
    derives there (each a document of its own), the type the place must have (``bool``, ``list``,
    ``timestamp``, ``string`` or ``text``; ``null`` for any value), and the form in which a string
    there is read. Only manifests that their schema accepts have places; a variable whose type
    validation does not know has the empty schema, which accepts every value.
    """
    return _places(_world(given))


def scopes_files(files: JsonValue, *, given: JsonValue = None) -> list[JsonObject]:
    """Return the places that hold expressions in a package given wholly as files.

    ``files`` and ``given`` are those of ``validate_files``, and refused alike; the result is that
    of ``scopes``, with the name of a file of manifests in ``manifest``.
    """
    return _places(_files_world(files, given))


_ADMITTED = "urn:processgrid:checking:admits"
"""The name the type of ``admits`` is given: the type is self-contained, so nothing refers to it."""


def admits(schema: JsonValue, value: JsonValue) -> JsonObject:
    """Tell whether ``value`` is a value of the self-contained type ``schema``.

    The answer is the engine's own validation of values, the one it applies to the values of a
    manifest, with its portable patterns and exact numbers: ``{"valid": bool, "diagnostics":
    [...]}``, the diagnostics naming, by pointers into ``value``, what is not admitted. A
    ``schema`` that is neither an object nor a boolean is ``ValueError``, and so is one whose
    validation cannot be decided: a reference to something it does not hold, or a pattern that
    the value reaches and that is beyond what this engine compiles for matching.
    """
    if not isinstance(schema, dict | bool):
        raise ValueError("the schema of admits is an object or a boolean")
    found = _spec.schema_set().validate_value(value, {_ADMITTED: schema}, _ADMITTED)
    if found is None:
        raise ValueError(
            "admits cannot decide: the schema has a reference that does not resolve or a pattern"
            " beyond what this engine compiles"
        )
    return {"valid": not found, "diagnostics": _diagnostics(found)}
