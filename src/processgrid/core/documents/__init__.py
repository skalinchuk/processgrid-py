"""Reading manifest documents: YAML 1.2 core schema and JSON, exact numbers, source positions.

A document is read into the JSON data it stands for, as the specification's "Reading a manifest"
requires, or refused with diagnostics of the codes ``PGV001`` (not one document), ``PGV002``
(duplicate key) and ``PGV003`` (not JSON data), each at the JSON pointer the specification names.
"""

from typing import Literal

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents.json_reader import read_json
from processgrid.core.documents.result import (
    DUPLICATE_KEY,
    MAX_DEPTH,
    NOT_JSON_DATA,
    NOT_ONE_DOCUMENT,
    Parsed,
    Reading,
    Unreadable,
)
from processgrid.core.documents.yaml_reader import C_LOADER_AVAILABLE, read_yaml

type Syntax = Literal["yaml", "json"]
"""The syntax a document is written in."""


def read_document(data: bytes, syntax: Syntax = "yaml", *, source: str | None = None) -> Reading:
    """Read ``data`` as one document of ``syntax``; ``source`` names it in the diagnostics.

    JSON is a subset of YAML 1.2, so ``yaml`` reads a JSON document too; ``json`` reads only JSON.
    """
    if syntax == "yaml":
        return read_yaml(data, source=source)
    return read_json(data, source=source)


__all__ = [
    "C_LOADER_AVAILABLE",
    "DUPLICATE_KEY",
    "MAX_DEPTH",
    "NOT_JSON_DATA",
    "NOT_ONE_DOCUMENT",
    "JsonObject",
    "JsonValue",
    "Parsed",
    "Reading",
    "Syntax",
    "Unreadable",
    "read_document",
    "read_json",
    "read_yaml",
]
