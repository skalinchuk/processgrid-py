"""Keeping the values of secrets out of everything the engine records or says (``E-RED-1``).

A ``Redactor`` knows every secret that the engine has resolved. Whatever comes from outside passes
through it before it is recorded: the result of a skill, the answer of a model, the data of a
signal, and the messages of errors. Each occurrence of a value inside a string, or inside the name
of a member, is replaced by ``[secret:<name>]``.
"""

import json
import re
from urllib.parse import quote, quote_plus

from processgrid.core._json import JsonValue


def _forms(value: str) -> tuple[str, ...]:
    """Return ``value`` as it is, and as messages of exceptions write it: quoted, so escaped.

    ``str(KeyError(value))`` has it as ``repr`` writes it, in one of two ways; a message that shows
    JSON has it with or without escapes for what is not ASCII; and one that shows a URL has it
    quoted for a path, for one part of a path, or for a query. No other encoding is looked for.
    """
    both = "\"'"  # With both quotes in it, a string is written between single ones.
    closing = len(repr(both)) - 1
    return (
        value,
        repr(value)[1:-1],
        repr(value + both)[1:-closing],
        json.dumps(value)[1:-1],
        json.dumps(value, ensure_ascii=False)[1:-1],
        quote(value, errors="replace"),
        quote(value, safe="", errors="replace"),
        quote_plus(value, errors="replace"),
    )


class Redactor:
    """Replaces the values of the secrets it was told of."""

    def __init__(self) -> None:
        """Know no secret."""
        self._names: dict[str, str] = {}
        self._pattern: re.Pattern[str] | None = None

    def add(self, name: str, value: str) -> None:
        """Know the secret ``name`` by its ``value``; an empty value is in every string, so none."""
        if value and value not in self._names:
            for form in _forms(value):
                self._names.setdefault(form, name)
            # The longest first, so that a secret that begins with another is found whole.
            longest = sorted(self._names, key=len, reverse=True)
            self._pattern = re.compile("|".join(map(re.escape, longest)))

    def text(self, text: str) -> str:
        """Return ``text`` with each value of a secret replaced."""
        pattern = self._pattern
        if pattern is None:
            return text
        # What stands around a replacement may form a secret with it, so the text is looked at
        # again, but not for ever: a value that the replacement itself contains is always found.
        for _ in range(len(self._names) + 1):
            found = pattern.sub(lambda match: f"[secret:{self._names[match.group()]}]", text)
            if found == text:
                break
            text = found
        return text

    def value(self, value: JsonValue) -> JsonValue:
        """Return ``value`` with each value of a secret replaced, in names of members too."""
        match value:
            case str():
                return self.text(value)
            case list():
                return [self.value(item) for item in value]
            case dict():
                return {self.text(name): self.value(item) for name, item in value.items()}
            case _:
                return value
