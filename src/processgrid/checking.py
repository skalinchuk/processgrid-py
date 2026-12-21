"""Validation and expressions on data, in the formats of the specification's conformance cases.

A tool that judges manifests without running them, such as a checker of an authoring benchmark,
needs the engine's verdict and nothing else. These functions take the ``given`` of a conformance
case of the specification this engine pins (``validation`` or ``expression``) as JSON data and
return what such a case expects of an engine, so their input and output are those of the published
case formats: ``validate`` the outcome and the diagnostics of the manifests and files, ``evaluate``
the outcome, the type and the value of one expression. ``scopes`` gives, for every place of a
manifest that holds expressions, the types of the variables that validation derives there.

Each ``given`` is first validated against its definition in the release's
``conformance/case.schema.json`` (``validationGiven`` or ``expressionGiven``): a ``given`` that its
case format rejects is a defect of the caller, ``ValueError`` naming the first thing wrong with it.
Every ``given`` the format accepts has a result.
"""

from functools import cache
from typing import TYPE_CHECKING

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel import Checked, Failed, Form, check
from processgrid.core.cel import evaluate as run
from processgrid.core.cel.types import export
from processgrid.core.diagnostics import ABSENT, Diagnostic
from processgrid.core.schema.reduction import shown
from processgrid.core.schema.types import Type
from processgrid.core.validator import World, accept
from processgrid.core.validator import validate as checked
from processgrid.core.validator.scope import places

if TYPE_CHECKING:
    from collections.abc import Mapping

__all__ = ["evaluate", "scopes", "validate"]

_CASES = "conformance/case.schema.json"
_SHARED = ("schemas/common/diagnostic.schema.json",)
"""The schemas the case format refers to, beside its own."""
_GIVEN = "urn:processgrid:checking:given"

_LANGUAGE = "cel"
_FORMS: tuple[Form, ...] = ("expression", "manifest-string", "member")


@cache
def _documents(definition: str) -> dict[str, JsonValue]:
    """Return the schemas of the case format, by their ``$id``, and one that is ``definition``."""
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


def _world(given: JsonValue) -> World:
    what = "the given of a validation case"
    _conforming(given, "validationGiven", what)
    return World.from_case(_object(given, what))


def validate(given: JsonValue) -> JsonObject:
    """Validate the manifests and files of the ``given`` of a ``validation`` case.

    Return ``{"outcome": "valid" | "invalid", "diagnostics": [...]}``: the diagnostics in the
    specification's format and order, ``invalid`` when one of them is an error.
    """
    found = checked(_world(given), _spec.schema_set())
    errors = any(diagnostic.severity == "error" for diagnostic in found)
    return {"outcome": "invalid" if errors else "valid", "diagnostics": _diagnostics(found)}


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
        types[name] = Type(declared["type"])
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


def scopes(given: JsonValue) -> list[JsonObject]:
    """Return the places that hold expressions in the manifests of a validation case's ``given``.

    Each is ``{"manifest", "pointer", "variables", "requires", "form"}``: the name of the manifest
    in ``manifests``, the JSON pointer of the place, the schema of each variable that validation
    derives there (each a document of its own), the type the place must have (``bool``, ``list``,
    ``timestamp``, ``string`` or ``text``; ``null`` for any value), and the form in which a string
    there is read. Only manifests that their schema accepts have places; a variable whose type
    validation does not know has the empty schema, which accepts every value.
    """
    context, _ = accept(_world(given), _spec.schema_set())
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
