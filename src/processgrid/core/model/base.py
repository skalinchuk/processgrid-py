"""The base classes of the generated models of manifests.

A model is frozen, and is built from data that has already passed validation against the schema
it was generated from: it gives that data types, and is not where the data is validated. A member
is read by its name in the manifest (its alias), even where the Python name differs.
"""

from pydantic import BaseModel, ConfigDict


class Model(BaseModel):
    """A record of a schema: frozen, its members read by their names in the manifest."""

    model_config = ConfigDict(frozen=True, validate_by_alias=True)


class ClosedModel(Model):
    """A record whose schema has ``additionalProperties: false``: no member beyond its fields."""

    model_config = ConfigDict(extra="forbid")


class OpenModel(Model):
    """A record whose schema has ``additionalProperties: true``: further members are kept."""

    model_config = ConfigDict(extra="allow")
