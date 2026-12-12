"""What reading a document gives: its data, or the diagnostics that say why it has none."""

from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import Diagnostic

NOT_ONE_DOCUMENT = "PGV001"
"""The file is not exactly one YAML (or JSON) document that can be parsed. Reported at ``""``."""

DUPLICATE_KEY = "PGV002"
"""A mapping has a duplicate key. Reported at the mapping."""

NOT_JSON_DATA = "PGV003"
"""The data is not JSON data. Reported at the value, or at the mapping for a key."""

MAX_DEPTH = 1000
"""The deepest nesting that is read; a document nested deeper is not one document.

It is the limit of libyaml, which counts the block levels (indentations) and the flow levels
(brackets and braces) together, so that the parser of libyaml, the pure parser and the JSON
reader refuse the same documents: a JSON document may nest 1000 arrays and objects.
"""


@dataclass(frozen=True, slots=True)
class Parsed:
    """A document that was read: the JSON data it stands for."""

    value: JsonValue


@dataclass(frozen=True, slots=True)
class Unreadable:
    """A document that cannot be read, with at least one diagnostic of severity ``error``."""

    diagnostics: tuple[Diagnostic, ...]

    def __post_init__(self) -> None:
        """Refuse an unreadable document without a reason."""
        if not self.diagnostics:
            raise ValueError("an unreadable document has at least one diagnostic")


type Reading = Parsed | Unreadable
"""The result of reading a document."""
