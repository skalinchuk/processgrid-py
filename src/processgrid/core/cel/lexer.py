"""The lexer of the restricted CEL profile: the tokens of an expression, read on demand.

Tokens are read one at a time, so that a syntax error early in the expression is reported before
a lexical error later in it. A lexical error is a ``SyntaxProblem`` raised when the parser asks
for the token where it occurs.

Besides the tokens of the grammar, the lexer reads the operators that authors carry over from
other languages (``===``, ``!==``, ``?.``, ``??``, ``=>``, ``=``, ``&``, ``|`` and the backtick),
so that the parser can name the mistake.
"""

import math
import re
from dataclasses import dataclass, field
from typing import Literal as Kind

from processgrid.core.cel.problems import SyntaxProblem, syntax
from processgrid.core.diagnostics import Span

type TokenKind = Kind["ident", "reserved", "int", "double", "string", "op", "end"]
"""The kind of a token. ``op`` covers operators and punctuation, keywords included."""

KEYWORDS = frozenset({"true", "false", "null", "in"})
"""Words that are never an identifier nor a selector."""

RESERVED = frozenset(
    {
        "as",
        "break",
        "const",
        "continue",
        "else",
        "for",
        "function",
        "if",
        "import",
        "let",
        "loop",
        "package",
        "namespace",
        "return",
        "var",
        "void",
        "while",
    }
)
"""Words that are a selector but never an identifier."""

MAX_INT = 2**63 - 1
"""The largest ``int``."""

_OPERATORS = (
    "===",
    "!==",
    "==",
    "!=",
    "<=",
    ">=",
    "&&",
    "||",
    "=>",
    "??",
    "?.",
    "<",
    ">",
    "!",
    "+",
    "-",
    "*",
    "/",
    "%",
    "?",
    ":",
    ".",
    ",",
    "(",
    ")",
    "[",
    "]",
    "{",
    "}",
    "=",
    "&",
    "|",
    "`",
)
_WORD = re.compile(r"[_a-zA-Z][_a-zA-Z0-9]*")
_NUMBER = re.compile(r"[0-9]*\.[0-9]+(?:[eE][+-]?[0-9]+)?|[0-9]+(?:[eE][+-]?[0-9]+)?")
_SIMPLE_ESCAPES = {"\\": "\\", "'": "'", '"': '"', "n": "\n", "r": "\r", "t": "\t"}
_WHITESPACE = "\t\n\r "
_BYTES = re.compile(r"[rR]?[bB]")
_PIECES = re.compile(r"\\(?:u[0-9a-fA-F]{4}|.)?|[\r\n'\"]|[^\\\r\n'\"]+", re.DOTALL)
"""The pieces of the body of a string: an escape, a line break, a quote, or a run of other text."""
_RAW_PIECES = re.compile(r"[\r\n'\"]|[^\r\n'\"]+")


@dataclass(frozen=True, slots=True)
class Token:
    """A token: ``text`` as written from ``start`` to ``end``, and the value of a literal."""

    kind: TokenKind
    text: str
    start: int
    end: int
    value: int | float | str | None = field(default=None, compare=False)

    @property
    def span(self) -> Span:
        """The span of the token."""
        return Span(self.start, self.end)

    def describe(self) -> str:
        """Name the token in a message."""
        return "the end of the expression" if self.kind == "end" else f"'{self.text}'"


class Lexer:
    """The tokens of ``text`` between ``start`` and ``end``, read one at a time by ``next``."""

    def __init__(self, text: str, start: int, end: int) -> None:
        """Read ``text[start:end]``; spans are offsets into the whole of ``text``."""
        self.text = text
        self.position = start
        self.end = end

    def next(self) -> Token:
        """Return the next token, or a token of the kind ``end``; raise ``SyntaxProblem``."""
        rest = self.text[self.position : self.end]
        start = self.end - len(rest.lstrip(_WHITESPACE))
        if start >= self.end:
            self.position = start
            return Token("end", "", start, start)
        token = self._read(start, self.text[start : self.end])
        # A guard that no input reaches: it stops a lexer that would read no text from looping.
        if token.end <= start:  # pragma: no cover  # pragma: no mutate - unreachable guard
            raise AssertionError("a token without text")  # pragma: no mutate - unreachable guard
        self.position = token.end
        return token

    def _read(self, start: int, text: str) -> Token:
        """Read the token at ``start``; ``text`` is the rest of the expression from there."""
        char = text[0]
        if text.startswith("//"):
            raise syntax(
                "PGX006",
                Span(start, self.end),
                "Comments do not exist in expressions; a manifest is YAML and has its own.",
                actual="//",
            )
        if char in "'\"" or (char in "rRbB" and len(text) > 1 and text[1] in "'\""):
            return self._string(start, text)
        if {char.lower(), text[1:2].lower()} == {"b", "r"} and text[2:3] in ("'", '"'):
            return self._string(start, text)
        if char.isascii() and (char.isdigit() or (char == "." and text[1:2].isdigit())):
            return self._number(start, text)
        word = _WORD.match(text)
        if word is not None:
            return self._word(start, word.group())
        return self._operator(start, text)

    def _word(self, start: int, word: str) -> Token:
        end = start + len(word)
        if word in KEYWORDS:
            return Token("op", word, start, end)
        kind: TokenKind = "reserved" if word in RESERVED else "ident"
        return Token(kind, word, start, end)

    def _operator(self, start: int, text: str) -> Token:
        for operator in _OPERATORS:
            if text.startswith(operator) and not (operator == "?." and text[2:3].isdigit()):
                return Token("op", operator, start, start + len(operator))
        raise syntax(
            "PGX001",
            Span(start, start + 1),
            f"Unexpected character '{text[0]}'.",
            actual=text[0],
        )

    def _number(self, start: int, text: str) -> Token:
        if text[:2] in ("0x", "0X"):
            word = _WORD.match(text, 1)
            assert word is not None  # noqa: S101 - "x" begins a word
            end = start + word.end()
            raise syntax(
                "PGX006",
                Span(start, end),
                "Hexadecimal integer literals do not exist in this profile; write the number in "
                "decimal.",
                actual=self.text[start:end],
            )
        number = _NUMBER.match(text)
        assert number is not None  # noqa: S101 - the caller saw a digit, or a dot and a digit
        literal = number.group()
        end = start + len(literal)
        if text[len(literal) : len(literal) + 1] in ("u", "U"):
            raise syntax(
                "PGX006",
                Span(start, end + 1),
                "Unsigned integers do not exist in this profile; write the number without 'u'.",
                actual=self.text[start : end + 1],
            )
        if "." in literal or "e" in literal or "E" in literal:
            value = float(literal)
            if math.isinf(value):
                raise syntax(
                    "PGX001",
                    Span(start, end),
                    f"The double literal {literal} is outside the range of double.",
                    actual=literal,
                )
            return Token("double", literal, start, end, value)
        return Token("int", literal, start, end, int(literal))

    def _string(self, start: int, text: str) -> Token:
        """Read a string literal; ``text`` is the rest of the expression from ``start``."""
        byte = _BYTES.match(text)
        if byte is not None:
            raise syntax(
                "PGX006",
                Span(start, start + byte.end()),
                "Byte strings do not exist in this profile; a manifest carries bytes as base64 "
                "text.",
                actual=byte.group(),
            )
        written = text[: len(text) - len(text.lstrip("rR"))]
        opening = start + len(written)
        quote = self.text[opening]
        if self.text[opening : opening + 3] == quote * 3:
            raise syntax(
                "PGX006",
                Span(start, opening + 3),
                "Triple-quoted strings do not exist in this profile.",
                actual=quote * 3,
            )
        chars: list[str] = []
        pieces = _RAW_PIECES if written else _PIECES
        for piece in pieces.finditer(self.text, opening + 1, self.end):
            text = piece.group()
            if text == quote:
                end = piece.end()
                return Token("string", self.text[start:end], start, end, "".join(chars))
            if text in ("\r", "\n"):
                raise _unterminated(start, piece.start(), quote)
            chars.append(text if written or text[0] != "\\" else self._escape(piece.start(), text))
        raise _unterminated(start, self.end, quote)

    def _escape(self, position: int, written: str) -> str:
        if written[1:] in _SIMPLE_ESCAPES:
            return _SIMPLE_ESCAPES[written[1:]]
        if len(written) == 6:
            code = int(written[2:], 16)
            if not 0xD800 <= code <= 0xDFFF:
                return chr(code)
            raise syntax(
                "PGX008",
                Span(position, position + 6),
                f"The escape {written} denotes a surrogate code point, which is not a character.",
                actual=written,
            )
        raise syntax(
            "PGX008",
            Span(position, position + len(written)),
            f"The escape {written} is not allowed; the escapes are \\\\, \\', \\\", \\n, \\r, "
            "\\t and \\u followed by four hexadecimal digits.",
            actual=written,
        )


def _unterminated(start: int, end: int, quote: str) -> SyntaxProblem:
    return syntax(
        "PGX002",
        Span(start, end),
        "The string literal is not terminated; close it with " + quote + ".",
    )
