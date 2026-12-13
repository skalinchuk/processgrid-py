"""Positions of the comparison: a schema in its document, possibly narrowed by a discriminator.

A position is named by its JSON pointer. The comparison also makes positions of its own that no
document holds — the schema ``{}`` of an item that ``items`` leaves out, the key schema of a map,
the source narrowed to one value of a discriminator — each named by the pointer of the place it
stands for. A made position keeps in its key what it was made as, so that it never shares a key,
and with it an assumption, with the schema of the document at the same pointer.
"""

from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics.pointer import child
from processgrid.core.schema.assignability.values import identity
from processgrid.core.schema.types import NoSchemaError, Type


class UndecidedError(Exception):
    """The comparison cannot be completed; its answer is "not assignable", reason "not decided".

    ``pointer`` is where it stopped, in the source when ``in_source`` and in the target otherwise.
    """

    def __init__(self, reason: str, pointer: str, *, in_source: bool) -> None:
        """Keep the reason, a phrase that follows "not decided: ", and the place."""
        super().__init__(reason)
        self.reason = reason
        self.pointer = pointer
        self.in_source = in_source


@dataclass(frozen=True, slots=True)
class Node:
    """A schema at ``pointer`` in ``document``; ``narrowed`` fixes properties to one value each.

    ``in_source`` says on which side of the comparison the position is, for the verdict.
    ``made`` is ``None`` for a schema of the document; for one the comparison makes, it is empty
    for ``{}`` and holds the value of a narrowed property.
    """

    document: JsonValue
    pointer: str
    schema: JsonObject
    in_source: bool
    narrowed: tuple[tuple[str, JsonValue], ...] = ()
    made: tuple[object, ...] | None = None

    @property
    def key(self) -> tuple[object, ...]:
        """Return the identity of the position: document, pointer, narrowing and made schema.

        Two positions with the same key hold the same schema, so an assumption made for one
        holds for the other.
        """
        narrowing = tuple((name, identity(value)) for name, value in self.narrowed)
        return (id(self.document), self.pointer, narrowing, self.made)

    def undecided(self, reason: str) -> UndecidedError:
        """Return the error that stops the comparison at this position."""
        return UndecidedError(reason, self.pointer, in_source=self.in_source)

    def at(self, schema: JsonValue, pointer: str) -> "Node":
        """Return the position of ``schema`` at ``pointer`` of the same document and side."""
        if not isinstance(schema, dict):
            raise UndecidedError(
                "the position names no schema of the profile", pointer, in_source=self.in_source
            )
        return Node(self.document, pointer, schema, self.in_source)

    def child(self, *tokens: str | int) -> "Node":
        """Return the position of the subschema ``tokens`` below this one."""
        pointer = self.pointer
        value: JsonValue = self.schema
        for token in tokens:
            pointer = child(pointer, token)
            value = _at(value, token)
        return self.at(value, pointer)

    def anything(self) -> "Node":
        """Return the schema ``{}`` the comparison makes, standing at this position."""
        return Node(self.document, self.pointer, {}, self.in_source, made=())

    def property(self, name: str) -> "Node":
        """Return the position of the property ``name``; a narrowed property is its one value."""
        for narrowed, value in self.narrowed:
            if narrowed == name:
                pointer = child(child(self.pointer, "properties"), name)
                made = (identity(value),)
                return Node(self.document, pointer, {"const": value}, self.in_source, made=made)
        return self.child("properties", name)

    def narrow(self, name: str, value: JsonValue) -> "Node":
        """Return this position with the property ``name`` fixed to ``value``."""
        return Node(
            self.document,
            self.pointer,
            self.schema,
            self.in_source,
            (*self.narrowed, (name, value)),
        )


def _at(value: JsonValue, token: str | int) -> JsonValue:
    if isinstance(value, dict) and isinstance(token, str):
        return value.get(token)
    if isinstance(value, list) and isinstance(token, int) and token < len(value):
        return value[token]
    return None


def follow(node: Node) -> tuple[Node, bool]:
    """Follow a chain of references from ``node`` to the schema it ends at.

    Returns that position and whether a reference was followed. A reference that does not
    resolve, a chain that comes back to itself, and a target that is not a schema stop the
    comparison: ``UndecidedError``.
    """
    if "$ref" not in node.schema:
        return node, False
    try:
        reached = Type(node.document, node.pointer).follow()
    except NoSchemaError as error:
        raise node.undecided(f"the reference does not name a schema ({error})") from None
    return node.at(reached.schema, reached.pointer), True
