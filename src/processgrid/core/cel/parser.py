"""The parser of the restricted CEL profile: the grammar of the profile's Syntax section.

``parse`` reads one expression into its syntax tree. A syntax error ends parsing with one
``SyntaxProblem``, except the wrong operators whose correction is certain (``PGX101``,
``PGX102``, ``PGX106``, ``PGX109``, ``PGX110`` and ``PGX116``): the parser records them and goes
on as if the correction had been written, so that the checker can report the other mistakes of
the same expression. ``??`` is parsed as a binary operator for the checker to report.

The parser keeps its own recursion shallow. A run of opening parentheses is read in a loop, since
parentheses are not nodes and may nest as deep as the length of the expression allows; every
other construct that the parser enters is a node, so that a node entered with more than
``MAX_DEPTH`` levels proved, its own parts counted, ends parsing with ``PGX005``.
"""

from dataclasses import dataclass

from processgrid.core.cel.ast import (
    Binary,
    BinaryOp,
    Call,
    Conditional,
    Expr,
    Ident,
    Index,
    ListLit,
    Literal,
    MapLit,
    Select,
    Unary,
    depth,
)
from processgrid.core.cel.lexer import MAX_INT, Lexer, Token
from processgrid.core.cel.problems import Problem, SyntaxProblem, edit, syntax
from processgrid.core.diagnostics import Span

MAX_DEPTH = 32
"""The deepest expression allowed."""

MAX_LENGTH = 4096
"""The longest expression allowed, in code points."""

_PRECEDENCE: dict[str, int] = {
    "??": 0,
    "||": 1,
    "&&": 2,
    "==": 3,
    "!=": 3,
    "<": 3,
    "<=": 3,
    ">": 3,
    ">=": 3,
    "in": 3,
    "+": 4,
    "-": 4,
    "*": 5,
    "/": 5,
    "%": 5,
}
_RELATIONS = frozenset({"==", "!=", "<", "<=", ">", ">=", "in"})
_OPERATORS: dict[str, BinaryOp] = {
    "??": "??",
    "||": "||",
    "&&": "&&",
    "==": "==",
    "!=": "!=",
    "<": "<",
    "<=": "<=",
    ">": ">",
    ">=": ">=",
    "in": "in",
    "+": "+",
    "-": "-",
    "*": "*",
    "/": "/",
    "%": "%",
    "===": "==",
    "!==": "!=",
    "=": "==",
    "&": "&&",
    "|": "||",
    "and": "&&",
    "or": "||",
}

# Operators of other languages whose correction is certain: what they stand for and the code.
_CORRECTED: dict[str, str] = {
    "===": "PGX101",
    "!==": "PGX102",
    "=": "PGX109",
    "&": "PGX110",
    "|": "PGX110",
    "and": "PGX110",
    "or": "PGX110",
}
_MESSAGES = {
    "===": "'===' is not an operator of CEL; equality is written '=='.",
    "!==": "'!==' is not an operator of CEL; inequality is written '!='.",
    "=": "A single '=' is not a comparison; equality is written '=='.",
    "&": "'&' is not an operator of CEL; logical and is written '&&'.",
    "|": "'|' is not an operator of CEL; logical or is written '||'.",
    "and": "'and' is not an operator of CEL; logical and is written '&&'.",
    "or": "'or' is not an operator of CEL; logical or is written '||'.",
    "not": "'not' is not an operator of CEL; logical not is written '!'.",
}
_STALL_LIMIT = 1000  # pragma: no mutate - the guard in peek
"""More looks at the current token than any rule takes before it reads one."""
_OPERAND_START = frozenset({"(", "[", "{", "!", "-", "true", "false", "null"})


@dataclass(frozen=True, slots=True)
class Parsed:
    """An expression that parsed: its tree and the corrected mistakes found on the way."""

    expr: Expr
    mistakes: tuple[Problem, ...]


def parse(text: str, start: int = 0, end: int | None = None) -> Parsed:
    """Parse the expression ``text[start:end]``; spans are offsets into ``text``.

    Raises ``SyntaxProblem`` for a syntax error that ends parsing, ``PGX005`` included.
    """
    stop = len(text) if end is None else end
    return _Parser(text, start, stop).parse()


class _Parser:
    def __init__(self, text: str, start: int, end: int) -> None:
        self.text = text
        self.lexer = Lexer(text, start, end)
        self.buffer: list[Token] = []
        self.previous_end = start  # pragma: no mutate - read only after a token is read
        self.level = 0
        self.mistakes: list[Problem] = []
        self.stalled = 0  # pragma: no mutate - the guard in peek

    # --- Tokens ----------------------------------------------------------------------------------

    def peek(self, ahead: int = 0) -> Token:
        # A guard that no input reaches: it stops a parser that would read no token from looping.
        self.stalled += 1  # pragma: no mutate - the guard in peek
        if self.stalled > _STALL_LIMIT:  # pragma: no cover  # pragma: no mutate - unreachable guard
            raise AssertionError("no token read")  # pragma: no mutate - unreachable guard
        while len(self.buffer) <= ahead:
            self.buffer.append(self.lexer.next())
        return self.buffer[ahead]

    def advance(self) -> Token:
        token = self.peek()
        self.buffer.pop(0)
        self.stalled = 0  # pragma: no mutate - the guard in peek
        self.previous_end = token.end
        return token

    def at(self, text: str) -> bool:
        token = self.peek()
        return token.kind == "op" and token.text == text

    def expect(self, text: str) -> Token:
        if not self.at(text):
            raise self.unexpected(self.peek(), [f"'{text}'"])
        return self.advance()

    def unexpected(self, token: Token, expected: list[str]) -> SyntaxProblem:
        allowed = " or ".join(expected)
        if token.kind == "end":
            return syntax(
                "PGX003",
                token.span,
                f"The expression ends where {allowed} is required.",
                expected=list(expected),
            )
        return syntax(
            "PGX001",
            token.span,
            f"Unexpected {token.describe()}; expected {allowed}.",
            expected=list(expected),
            actual=token.text,
        )

    def enter(self, token: Token, *, parts: bool = True) -> None:
        """Enter a node: one more level of nesting below the expression being read.

        ``parts``: whether a part of the node follows, one level further down; a list or map
        literal without elements and a call without receiver or arguments have none, and the
        profile gives them the depth 1.
        """
        self.level += 1
        found = self.level + 1 if parts else self.level
        if found > MAX_DEPTH:
            raise syntax(
                "PGX005",
                Span(token.start, token.end),
                f"The expression is nested more than {MAX_DEPTH} deep; at most {MAX_DEPTH} levels "
                "are allowed.",
                expected=MAX_DEPTH,
                actual=found,
            )

    def leave(self) -> None:
        self.level -= 1

    def span_from(self, start: int) -> Span:
        return Span(start, self.previous_end)

    def source(self, expr: Expr) -> str:
        return self.text[expr.span.start : expr.span.end]

    # --- Expressions -----------------------------------------------------------------------------

    def parse(self) -> Parsed:
        expr = self.expression()
        token = self.peek()
        if token.kind != "end":
            raise self.unexpected(token, ["an operator", "the end of the expression"])
        found = depth(expr)
        if found > MAX_DEPTH:
            raise syntax(
                "PGX005",
                expr.span,
                f"The expression is nested {found} deep; at most {MAX_DEPTH} levels are allowed.",
                expected=MAX_DEPTH,
                actual=found,
            )
        return Parsed(expr, tuple(self.mistakes))

    def expression(self, first: Expr | None = None) -> Expr:
        """``Expr``; ``first``, when given, is its first operand, already read in parentheses."""
        condition = self.binary(0, first)
        if not self.at("?"):
            return condition
        question = self.advance()
        self.enter(question)
        then = self.binary(0)
        self.expect(":")
        otherwise = self.expression()
        self.leave()
        return Conditional(
            condition, then, otherwise, Span(condition.span.start, otherwise.span.end)
        )

    def operator(self) -> tuple[Token, str] | None:
        """Return the binary operator at the current token, as written, or ``None``."""
        token = self.peek()
        if token.kind == "op" and token.text in _OPERATORS:
            return token, token.text
        if token.kind == "ident" and token.text in ("and", "or"):
            return token, token.text
        return None

    def binary(self, minimum: int, first: Expr | None = None) -> Expr:
        left = self.unary() if first is None else self.postfix(first)
        relation_right: Expr | None = None
        while True:
            found = self.operator()
            if found is None:
                return left
            token, written = found
            op = _OPERATORS[written]
            precedence = _PRECEDENCE[op]
            if precedence < minimum:
                return left
            self.advance()
            self.enter(token)
            right = self.binary(precedence + 1)
            self.leave()
            if op in _RELATIONS and relation_right is not None:
                left = self.chain(left, relation_right, op, right, token)
            else:
                self.corrected(written, token, right)
                left = Binary(op, left, right, Span(left.span.start, right.span.end), token.span)
            relation_right = right if op in _RELATIONS else None

    def corrected(self, written: str, token: Token, right: Expr) -> None:
        """Record the mistake of an operator of another language that ``written`` may be."""
        if written not in _CORRECTED:
            return
        op, code = _OPERATORS[written], _CORRECTED[written]
        if code in ("PGX101", "PGX102") and right == Ident("undefined"):
            return  # the comparison with undefined is the real mistake: PGX108, by the checker
        self.mistakes.append(
            Problem(
                code,
                token.span,
                _MESSAGES[written],
                expected=op,
                actual=written,
                fix=f"Replace '{written}' with '{op}'.",
                replacement=edit(self.text, token.span, op),
            )
        )

    def chain(self, left: Expr, middle: Expr, op: BinaryOp, right: Expr, token: Token) -> Expr:
        """Record ``PGX116`` for ``a < b < c`` and read it as ``a < b && b < c``."""
        start = left.span.start
        corrected = edit(
            self.text, Span(middle.span.end, middle.span.end), f" && {self.source(middle)}"
        )
        shift = len(corrected) - len(self.text)
        self.mistakes.append(
            Problem(
                "PGX116",
                token.span,
                "Comparisons do not chain; combine them with '&&'.",
                fix=f"Write {corrected[start : right.span.end + shift]}.",
                replacement=corrected,
            )
        )
        second = Binary(op, middle, right, Span(middle.span.start, right.span.end), token.span)
        return Binary("&&", left, second, Span(start, right.span.end), token.span)

    def unary(self) -> Expr:
        token = self.peek()
        if token.kind == "op" and token.text in ("!", "-"):
            return self.prefix(token.text)
        if token.kind == "ident" and token.text in ("not", "typeof") and self.operand_follows():
            return self.word(token)
        return self.postfix(self.primary())

    def operand_follows(self) -> bool:
        following = self.peek(1)
        return following.kind in ("ident", "int", "double", "string") or (
            following.kind == "op" and following.text in _OPERAND_START
        )

    def prefix(self, op: str) -> Expr:
        tokens: list[Token] = []
        while self.at(op):
            tokens.append(self.advance())
        for token in tokens:
            self.enter(token)
        if op == "-" and self.peek().kind == "int":
            operand: Expr = self.postfix(self.integer(MAX_INT + 1))
        else:
            operand = self.postfix(self.primary())
        for token in reversed(tokens):
            self.leave()
            operand = Unary("!" if op == "!" else "-", operand, Span(token.start, operand.span.end))
        return operand

    def word(self, token: Token) -> Expr:
        """Read ``not x`` as ``!x`` (``PGX110``), or end parsing at ``typeof x`` (``PGX118``)."""
        self.advance()
        self.enter(token)
        operand = self.unary()
        self.leave()
        if token.text == "typeof":
            raise syntax(
                "PGX118",
                token.span,
                "'typeof' does not exist in CEL; types are checked before the expression runs.",
                actual="typeof",
                fix=f"Remove the test: the checker already knows the type of "
                f"{self.source(operand)}.",
            )
        replaced = Span(token.start, operand.span.start)
        self.mistakes.append(
            Problem(
                "PGX110",
                token.span,
                _MESSAGES["not"],
                expected="!",
                actual="not",
                fix="Replace 'not' with '!'.",
                replacement=edit(self.text, replaced, "!"),
            )
        )
        return Unary("!", operand, Span(token.start, operand.span.end))

    def postfix(self, expr: Expr) -> Expr:
        while True:
            token = self.peek()
            if token.kind != "op":
                return expr
            if token.text == ".":
                expr = self.member(expr)
            elif token.text == "[":
                self.advance()
                self.enter(token)
                index = self.expression()
                self.leave()
                self.expect("]")
                expr = Index(expr, index, self.span_from(expr.span.start))
            elif token.text == "?.":
                raise self.optional_chaining(expr, token)
            elif token.text == "{" and _is_name(expr):
                raise syntax(
                    "PGX006",
                    Span(expr.span.start, token.end),
                    "Message construction does not exist in this profile; an object is written "
                    "as a map literal, {'field': value}.",
                    actual=self.source(expr) + "{",
                )
            else:
                return expr

    def optional_chaining(self, expr: Expr, token: Token) -> SyntaxProblem:
        following = self.peek(1)
        name = following.text if following.kind in ("ident", "reserved") else "<field>"
        operand = self.source(expr)
        return syntax(
            "PGX103",
            token.span,
            "Optional chaining '?.' does not exist in CEL; test presence with has().",
            actual="?.",
            fix=f"Write has({operand}) ? {operand}.{name} : <default>.",
        )

    def member(self, expr: Expr) -> Expr:
        dot = self.advance()
        token = self.peek()
        if token.kind not in ("ident", "reserved"):
            if token.kind == "op" and token.text in ("true", "false", "null", "in"):
                raise syntax(
                    "PGX004",
                    token.span,
                    f"'{token.text}' is a keyword and cannot be a field name; read the field with "
                    f"an index, ['{token.text}'].",
                    actual=token.text,
                )
            if token.kind == "op" and token.text in ("?", "??"):
                raise syntax(
                    "PGX006",
                    Span(dot.start, token.start + 1),
                    "Optional field selection '.?' does not exist in this profile; test presence "
                    "with has().",
                    actual=".?",
                )
            raise self.unexpected(token, ["a field name"])
        self.advance()
        if not self.at("("):
            return Select(expr, token.text, self.span_from(expr.span.start), token.span)
        args = self.arguments(token, expr.span.start)
        return Call(token.text, args, expr, self.span_from(expr.span.start), token.span)

    def arguments(self, name: Token, start: int) -> tuple[Expr, ...]:
        """``( [ExprList] )`` after a function name; ``=>`` in place of a comma is ``PGX106``.

        ``start`` is where the call begins, its receiver included: before the name when it has one.
        """
        self.advance()
        self.enter(name, parts=start < name.start or not self.at(")"))
        args: list[Expr] = []
        arrow: Span | None = None
        if not self.at(")"):
            args.append(self.expression())
            while self.at(",") or self.at("=>"):
                separator = self.advance()
                if separator.text == "=>" and arrow is None:
                    arrow = Span(args[-1].span.end, separator.end)
                args.append(self.expression())
        self.expect(")")
        self.leave()
        if arrow is not None:
            corrected = edit(self.text, arrow, ",")
            shift = len(corrected) - len(self.text)
            self.mistakes.append(
                Problem(
                    "PGX106",
                    Span(arrow.end - 2, arrow.end),
                    "Arrow functions do not exist in CEL; a macro takes the variable as its first "
                    "argument.",
                    actual="=>",
                    fix=f"Write {corrected[start : self.previous_end + shift]}.",
                    replacement=corrected,
                )
            )
        return tuple(args)

    def primary(self) -> Expr:
        token = self.peek()
        match token.kind:
            case "ident":
                return self.name(token)
            case "reserved":
                raise syntax(
                    "PGX004",
                    token.span,
                    f"'{token.text}' is a reserved word and cannot be a name.",
                    actual=token.text,
                )
            case "int":
                return self.integer(MAX_INT)
            case "double":
                self.advance()
                return Literal("double", token.value, token.span)
            case "string":
                self.advance()
                return Literal("string", token.value, token.span)
            case _:
                return self.punctuation(token)

    def name(self, token: Token) -> Expr:
        self.advance()
        if not self.at("("):
            return Ident(token.text, token.span)
        args = self.arguments(token, token.start)
        return Call(token.text, args, None, self.span_from(token.start), token.span)

    def integer(self, largest: int) -> Expr:
        """Read an integer literal; it may be at most ``largest``, one more after a minus."""
        token = self.advance()
        value = token.value
        assert isinstance(value, int)  # noqa: S101 - an int token has an int value
        if value > largest:
            raise syntax(
                "PGX009",
                token.span,
                f"The integer literal {token.text} is outside the range of int.",
                actual=token.text,
            )
        return Literal("int", value, token.span)

    def punctuation(self, token: Token) -> Expr:
        match token.text:
            case "true" | "false":
                self.advance()
                return Literal("bool", token.text == "true", token.span)
            case "null":
                self.advance()
                return Literal("null", None, token.span)
            case "(":
                return self.parenthesised()
            case "[":
                return self.list_literal()
            case "{":
                return self.map_literal()
            case "`":
                raise syntax(
                    "PGX107",
                    token.span,
                    "Backtick template literals do not exist in CEL.",
                    actual="`",
                    fix="Write the text in the manifest string around ${ … }, or concatenate "
                    "with '+'.",
                )
            case "." if self.peek(1).kind in ("ident", "reserved"):
                raise syntax(
                    "PGX006",
                    Span(token.start, self.peek(1).end),
                    "Names with a leading '.' do not exist in this profile; write the name "
                    "without it.",
                    actual="." + self.peek(1).text,
                )
            case _:
                raise self.unexpected(token, ["an operand"])

    def parenthesised(self) -> Expr:
        """Read a run of opening parentheses in a loop: parentheses are not nodes."""
        run = 0
        while self.at("("):
            self.advance()
            run += 1
        expr = self.expression()
        self.expect(")")
        for _ in range(run - 1):
            expr = self.expression(expr)
            self.expect(")")
        return expr

    def list_literal(self) -> Expr:
        start = self.advance()
        self.enter(start, parts=not self.at("]"))
        elements: list[Expr] = []
        while not self.at("]"):
            elements.append(self.expression())
            if not self.at(","):
                break
            self.advance()
        self.expect("]")
        self.leave()
        return ListLit(tuple(elements), self.span_from(start.start))

    def map_literal(self) -> Expr:
        start = self.advance()
        self.enter(start, parts=not self.at("}"))
        entries: list[tuple[Expr, Expr]] = []
        keys: set[str] = set()
        while not self.at("}"):
            key = self.expression()
            if isinstance(key, Literal) and key.kind == "string":
                text = str(key.value)
                if text in keys:
                    raise syntax(
                        "PGX001",
                        key.span,
                        f"The key {self.source(key)} is given twice in the map literal.",
                        actual=self.source(key),
                    )
                keys.add(text)
            self.expect(":")
            entries.append((key, self.expression()))
            if not self.at(","):
                break
            self.advance()
        self.expect("}")
        self.leave()
        return MapLit(tuple(entries), self.span_from(start.start))


def _is_name(expr: Expr) -> bool:
    """Whether ``expr`` is a name or a qualified name, as a message type would be written."""
    while isinstance(expr, Select):
        expr = expr.operand
    return isinstance(expr, Ident)
