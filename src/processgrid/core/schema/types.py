"""A type of the profile: a profile schema at its position in the document that holds it.

Schema validation, the profile check, assignability and the expression checker all take their
types in this form. A schema is never copied out of its document, because a reference
(``$ref: "#/$defs/name"``) is resolved against the document, and because a diagnostic or a
verdict names the position of a schema by its JSON pointer.

Two values of ``Type`` are the same position when they name the same pointer in the same document
object; two documents that are equal as JSON data are still different documents.
"""

from dataclasses import dataclass

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics.pointer import child, split


class NoSchemaError(LookupError):
    """A pointer or a reference that names no value of its document."""


def _at(document: JsonValue, pointer: str) -> JsonValue:
    value = document
    for token in split(pointer):
        if isinstance(value, dict) and token in value:
            value = value[token]
        elif (
            isinstance(value, list)
            and token.isdigit()
            and str(int(token)) == token
            and int(token) < len(value)
        ):
            value = value[int(token)]
        else:
            raise NoSchemaError(f"no value at {pointer!r}")
    return value


@dataclass(frozen=True, slots=True, eq=False)
class Type:
    """The schema at ``pointer`` in ``document``, a root schema with its own ``$defs``."""

    document: JsonValue
    pointer: str = ""

    def __post_init__(self) -> None:
        """Refuse a pointer that names no value of the document."""
        _at(self.document, self.pointer)

    @property
    def schema(self) -> JsonValue:
        """The schema at this position."""
        return _at(self.document, self.pointer)

    def child(self, *tokens: str | int) -> "Type":
        """Return the position of the member or item ``tokens`` below this one."""
        pointer = self.pointer
        for token in tokens:
            pointer = child(pointer, token)
        return Type(self.document, pointer)

    def follow(self) -> "Type":
        """Return the position a chain of references starting here ends at; this one if none.

        A reference is ``$ref`` with a fragment of the same document, ``#`` followed by a JSON
        pointer. Raises ``NoSchemaError`` when a reference names no value, is not of that form, or
        the chain comes back to a reference it has followed already.
        """
        return self._follow(frozenset())

    def _follow(self, followed: frozenset[str]) -> "Type":
        schema = self.schema
        if not (isinstance(schema, dict) and "$ref" in schema):
            return self
        reference = schema["$ref"]
        if not isinstance(reference, str) or not reference.startswith("#"):
            raise NoSchemaError(f"not a reference within the document: {reference!r}")
        if self.pointer in followed:
            raise NoSchemaError(f"a cycle of references through {self.pointer!r}")
        return Type(self.document, reference[1:])._follow(followed | {self.pointer})

    def __eq__(self, other: object) -> bool:
        """Whether ``other`` is the same position: the same document object and pointer."""
        return (
            isinstance(other, Type)
            and other.document is self.document
            and other.pointer == self.pointer
        )

    def __hash__(self) -> int:
        """Hash the position, consistently with equality."""
        return hash((id(self.document), self.pointer))
