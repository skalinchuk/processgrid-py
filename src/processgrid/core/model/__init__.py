"""Typed models of the manifest kinds.

The models are generated from the schemas of the pinned specification (``_generated``) and are
frozen. A model is built from data that has passed validation against its schema: it gives the
data types; it is not where the data is validated.
"""

from functools import cache

from pydantic import TypeAdapter

from processgrid.core.model._generated import MANIFEST_KINDS, SCHEMAS, STEP_KINDS, TRIGGER_TYPES
from processgrid.core.model.base import ClosedModel, Model, OpenModel


@cache
def _adapter(name: str) -> TypeAdapter[object]:
    # A model or a type alias is a type form at run time; the checkers see it as a value.
    return TypeAdapter[object](SCHEMAS[name])  # type: ignore[arg-type]


def load(schema: str, data: object) -> object:
    """Return ``data`` as the model of the schema named ``schema`` in the index of the schemas.

    Raises ``KeyError`` for a name the index does not have, and ``pydantic.ValidationError`` for
    data that does not have the shape of the model.
    """
    return _adapter(schema).validate_python(data)


__all__ = [
    "MANIFEST_KINDS",
    "SCHEMAS",
    "STEP_KINDS",
    "TRIGGER_TYPES",
    "ClosedModel",
    "Model",
    "OpenModel",
    "load",
]
