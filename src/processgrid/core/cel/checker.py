"""The type checker of the restricted CEL profile.

The checker assigns a profile type to every subexpression from the types of the variables alone,
as the profile's Typing rules define, and reports each mistake as a ``Problem``: the type errors
``PGX2nn`` and the mistakes of other languages ``PGX1nn`` that the parser leaves to it. A
subexpression that already has an error has the type ``ERROR``, which no rule reports again, so
that one mistake gives one diagnostic.

Besides its type, each subexpression may have a declared schema (the schema of the field a path
reads, the schema of a count or of a filtered list, as "The schema of an expression" defines), a
path (for narrowing) and the facts it establishes when it is true and when it is false.
"""

from collections.abc import Mapping
from dataclasses import dataclass

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.cel.ast import (
    Binary,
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
)
from processgrid.core.cel.functions import parse_duration, parse_timestamp, pattern_problem
from processgrid.core.cel.problems import Problem, edit
from processgrid.core.cel.templates import Form, Shape, Template, Whole, read
from processgrid.core.cel.types import (
    BOOL,
    DOUBLE,
    DURATION,
    ERROR,
    INT,
    NULL,
    STRING,
    TIMESTAMP,
    EmptyList,
    Enum,
    Error,
    Field,
    ListOf,
    MapOf,
    Nullable,
    Object,
    PType,
    Union,
    Untyped,
    common,
    describe,
    export,
    from_schema,
    is_embeddable,
    is_list,
    is_string,
    refers,
    same,
    to_schema,
)
from processgrid.core.diagnostics import ABSENT, Diagnostic, Span
from processgrid.core.schema.types import NoSchemaError, Type

type Segment = str | int
"""A segment of a path: a field (or map key) by name, or an element of a list by position."""

type Path = tuple[Segment, ...]
"""A variable followed by segments."""

MACROS = frozenset({"all", "exists", "filter", "map"})
"""The comprehension macros."""

COUNT = Type({"type": "integer", "minimum": 0})
"""The schema of a count, ``size``."""

_MATH = "math"
_UNDEFINED_FIX = "Test presence with has(), as has(input.field)."
_NUMBERS = frozenset({INT, DOUBLE})
_STRINGABLE = frozenset({INT, DOUBLE, BOOL, TIMESTAMP, DURATION})

_FOREIGN_FUNCTIONS: dict[str, tuple[str, str, str]] = {
    "parseInt": ("JavaScript", "int", "converts with int()"),
    "parseFloat": ("JavaScript", "double", "converts with double()"),
    "Number": ("JavaScript", "double", "converts with double()"),
    "String": ("JavaScript", "string", "converts with string()"),
    "len": ("Python", "size", "counts with size()"),
    "str": ("Python", "string", "converts with string()"),
}
_FOREIGN_NAMESPACED: dict[tuple[str, str], str | None] = {
    ("Math", "max"): "math.greatest",
    ("Math", "min"): "math.least",
    ("Math", "round"): None,
    ("JSON", "stringify"): None,
    ("Object", "keys"): None,
    ("Array", "isArray"): None,
}
_FOREIGN_METHODS = frozenset(
    {
        "includes",
        "some",
        "every",
        "find",
        "toString",
        "indexOf",
        "toLowerCase",
        "toUpperCase",
        "forEach",
        "reduce",
        "push",
    }
)
_SIGNATURES: dict[str, list[JsonValue]] = {
    "size": [
        "size(string) -> int",
        "string.size() -> int",
        "size(list(A)) -> int",
        "list(A).size() -> int",
        "size(map(A)) -> int",
        "map(A).size() -> int",
    ],
    "contains": ["string.contains(string) -> bool"],
    "startsWith": ["string.startsWith(string) -> bool"],
    "endsWith": ["string.endsWith(string) -> bool"],
    "matches": ["string.matches(string) -> bool", "matches(string, string) -> bool"],
    "int": ["int(int) -> int", "int(double) -> int", "int(string) -> int"],
    "double": ["double(double) -> double", "double(int) -> double", "double(string) -> double"],
    "string": [
        "string(string) -> string",
        "string(int) -> string",
        "string(double) -> string",
        "string(bool) -> string",
        "string(timestamp) -> string",
        "string(duration) -> string",
    ],
    "timestamp": ["timestamp(string) -> timestamp"],
    "duration": ["duration(string) -> duration"],
    "lowerAscii": ["string.lowerAscii() -> string"],
    "upperAscii": ["string.upperAscii() -> string"],
    "slice": ["list(A).slice(int, int) -> list(A)"],
    "distinct": ["list(A).distinct() -> list(A)"],
    "greatest": [
        "math.greatest(int, ...) -> int",
        "math.greatest(double, ...) -> double",
        "math.greatest(list(int)) -> int",
        "math.greatest(list(double)) -> double",
    ],
    "least": [
        "math.least(int, ...) -> int",
        "math.least(double, ...) -> double",
        "math.least(list(int)) -> int",
        "math.least(list(double)) -> double",
    ],
}
_GLOBAL_FUNCTIONS = frozenset(
    {"size", "matches", "int", "double", "string", "timestamp", "duration"}
)
_METHODS = frozenset(
    {"size", "contains", "startsWith", "endsWith", "matches", "lowerAscii", "upperAscii"}
    | {"slice", "distinct"}
)


@dataclass(frozen=True, slots=True)
class Facts:
    """What is known about paths where a condition is true, or false."""

    present: frozenset[Path] = frozenset()
    not_null: frozenset[Path] = frozenset()
    variants: tuple[tuple[Path, frozenset[str]], ...] = ()

    def merge(self, other: "Facts") -> "Facts":
        """Return the facts of both: both sets of paths, and the variants both allow."""
        variants = dict(self.variants)
        for path, tags in other.variants:
            variants[path] = variants[path] & tags if path in variants else tags
        return Facts(
            self.present | other.present,
            self.not_null | other.not_null,
            tuple(variants.items()),
        )

    def variants_of(self, path: Path) -> frozenset[str] | None:
        """Return the variants that ``path`` is known to be one of, or ``None``."""
        return dict(self.variants).get(path)


NO_FACTS = Facts()


@dataclass(frozen=True, slots=True)
class Result:
    """What the checker knows about a subexpression.

    ``declared`` is its schema by rules 1 to 3 of "The schema of an expression", when one of
    them applies; ``path`` is set when the subexpression is a path; ``optional`` when, in a lenient
    reading, it read an optional field that is not known to be present.
    """

    type: PType
    declared: Type | None = None
    path: Path | None = None
    when_true: Facts = NO_FACTS
    when_false: Facts = NO_FACTS
    optional: bool = False


FAILED = Result(ERROR)


@dataclass(frozen=True, slots=True)
class Scope:
    """The variables visible at a place, the iteration variables of the macros around it too."""

    locals: tuple[tuple[str, PType], ...] = ()
    facts: Facts = NO_FACTS

    def local(self, name: str) -> PType | None:
        """Return the type of the iteration variable ``name``, if there is one."""
        for local, found in self.locals:
            if local == name:
                return found
        return None

    def with_facts(self, facts: Facts) -> "Scope":
        """Return this scope with ``facts`` added."""
        return Scope(self.locals, self.facts.merge(facts))


def distance(first: str, second: str) -> int:
    """Return the optimal string alignment distance: edits and swaps of adjacent characters."""
    rows = [list(range(len(second) + 1))]
    for i in range(1, len(first) + 1):
        row = [i]
        for j in range(1, len(second) + 1):
            cost = 0 if first[i - 1] == second[j - 1] else 1
            value = min(rows[-1][j] + 1, row[j - 1] + 1, rows[-1][j - 1] + cost)
            if i > 1 and j > 1 and first[i - 1] == second[j - 2] and first[i - 2] == second[j - 1]:
                value = min(value, rows[-2][j - 2] + 1)
            row.append(value)
        rows.append(row)
    return rows[-1][-1]


_LONG_NAME = 6
"""A name this long may be two edits from the name meant; a shorter one only one."""


def closest(name: str, known: list[str]) -> str | None:
    """Return the known name nearest to ``name``, if it is near enough to be a misspelling."""
    limit = 2 if len(name) >= _LONG_NAME else 1
    scored = sorted((distance(name, candidate), candidate) for candidate in known)
    if scored and scored[0][0] <= limit:
        return scored[0][1]
    return None


def descend(position: Type | None, *tokens: str) -> Type | None:
    """Return the schema below ``position`` at ``tokens``, through references and null branches."""
    if position is None:
        return None
    try:
        target = position.follow()
        schema = target.schema
        for keyword in ("anyOf", "oneOf"):
            branches = schema.get(keyword) if isinstance(schema, dict) else None
            if isinstance(branches, list):
                others = [i for i, b in enumerate(branches) if b != {"type": "null"}]
                target = target.child(keyword, others[0]).follow()
        return target.child(*tokens).follow()
    except (NoSchemaError, IndexError):
        return None


def _filtered(position: Type) -> Type:
    """Return the schema of a list filtered from a list of the schema at ``position`` (rule 2)."""
    items = descend(position, "items")
    assert items is not None  # noqa: S101 - a list type comes from a schema with items
    document = {"type": "array", "items": items.schema}
    root = items.document
    if isinstance(root, dict) and "$defs" in root and refers(items.schema):
        document["$defs"] = root["$defs"]
    return Type(document)


def _mapped(position: Type | None, found: ListOf) -> Type | None:
    """Return the schema of the list ``found`` that ``map`` makes of a list, if it has a length.

    It has an item for each item of the list at ``position``, whose bounds it keeps (rule 2).
    """
    receiver = descend(position)
    schema = receiver.schema if receiver is not None else None
    bounds = schema if isinstance(schema, dict) else {}
    kept: JsonObject = {name: bounds[name] for name in ("minItems", "maxItems") if name in bounds}
    if not kept:
        return None
    converted = to_schema(found)
    assert isinstance(converted, dict)  # noqa: S101 - the schema of a list is an object
    return Type({**converted, **kept})


def plain_path(expr: Expr) -> bool:
    """Whether ``expr`` is a plain path: a name, then selections and indexes by literal keys."""
    match expr:
        case Ident():
            return True
        case Select(operand=operand) | Index(operand=operand, index=Literal(kind="int" | "string")):
            return plain_path(operand)
        case _:
            return False


class _Checker:
    """Checks the expressions of one string against the types of its variables."""

    def __init__(self, text: str, variables: Mapping[str, Type]) -> None:
        """Check expressions written in ``text``, reading ``variables``."""
        self.text = text
        self.variables = variables
        self.types = {name: from_schema(position) for name, position in variables.items()}
        self.problems: list[Problem] = []
        self.fields: set[int] = set()
        """The selections and indexes that read a field of an object or a union, by ``id``."""

    # --- Reporting ---------------------------------------------------------------------------

    def report(  # noqa: PLR0913 - the parts of the expression at hand
        self,
        code: str,
        span: Span,
        message: str,
        *,
        expected: JsonValue | None = None,
        actual: JsonValue | None = None,
        fix: str | None = None,
        replacement: str | None = None,
    ) -> Result:
        """Record a problem and return the result of a subexpression with an error."""
        self.problems.append(
            Problem(
                code,
                span,
                message,
                ABSENT if expected is None else expected,
                ABSENT if actual is None else actual,
                fix,
                replacement,
            )
        )
        return FAILED

    def src(self, expr: Expr) -> str:
        """Return the text of ``expr`` as written."""
        return self.text[expr.span.start : expr.span.end]

    def corrected(self, expr: Expr, span: Span, replacement: str) -> tuple[str, str]:
        """Return the string with ``span`` replaced, and the text of ``expr`` in it."""
        whole = edit(self.text, span, replacement)
        shift = len(whole) - len(self.text)
        return whole, whole[expr.span.start : expr.span.end + shift]

    def quietly(self, expr: Expr, scope: Scope, *, lenient: bool = False) -> Result:
        """Check ``expr`` without reporting anything: to look at its type before deciding."""
        count = len(self.problems)
        fields = set(self.fields)
        result = self.check(expr, scope, lenient=lenient)
        del self.problems[count:]
        self.fields = fields
        return result

    # --- Expressions -------------------------------------------------------------------------

    def check(self, expr: Expr, scope: Scope, *, lenient: bool = False) -> Result:  # noqa: PLR0911 - one return for each case
        """Return the result of ``expr``; ``lenient`` lets a path read optional fields."""
        match expr:
            case Ident():
                return self.ident(expr, scope)
            case Literal():
                return Result(_LITERAL_TYPES[expr.kind])
            case Select():
                return self.select(expr, scope, lenient=lenient)
            case Index():
                return self.index(expr, scope, lenient=lenient)
            case Call():
                return self.call(expr, scope)
            case Unary():
                return self.unary(expr, scope)
            case Binary():
                return self.binary(expr, scope)
            case Conditional():
                return self.conditional(expr, scope)
            case ListLit():
                return self.list_literal(expr, scope)
            case _:
                return self.map_literal(expr, scope)

    def narrow(self, result: Result, scope: Scope) -> Result:
        """Apply what the facts of ``scope`` say about the path of ``result``."""
        if result.path is None:
            return result
        found = result.type
        if isinstance(found, Nullable) and result.path in scope.facts.not_null:
            found = found.inner
        tags = scope.facts.variants_of(result.path)
        if isinstance(found, Union) and tags is not None:
            found = found.narrowed(tags)
        if found is result.type:
            return result
        # A test that narrows a path reads it, so the fields on it are present: it is not optional.
        return Result(found, None, result.path, optional=result.optional)  # pragma: no mutate

    def known_names(self, scope: Scope) -> list[str]:
        """Return the names of the variables and iteration variables visible in ``scope``."""
        return sorted({*self.variables, *(name for name, _ in scope.locals)})

    def ident(self, expr: Ident, scope: Scope) -> Result:
        local = scope.local(expr.name)
        declared: Type | None = None
        if local is not None:
            found = local
        elif expr.name in self.types:
            found, declared = self.types[expr.name], self.variables[expr.name]
        else:
            return self.unknown_variable(expr, scope)
        if isinstance(found, Untyped):
            return self.untyped(expr, found)
        return self.narrow(Result(found, declared, (expr.name,)), scope)

    def unknown_variable(self, expr: Ident, scope: Scope) -> Result:
        if expr.name == "undefined":
            return self.report(
                "PGX108",
                expr.span,
                "'undefined' does not exist in CEL; an absent field is tested with has().",
                actual="undefined",
                fix=_UNDEFINED_FIX,
            )
        known = self.known_names(scope)
        suggestion = closest(expr.name, known)
        message = f"The variable '{expr.name}' is not known here"
        if suggestion is None:
            return self.report(
                "PGX201", expr.span, message + ".", expected=list(known), actual=expr.name
            )
        return self.report(
            "PGX201",
            expr.span,
            f"{message}; did you mean '{suggestion}'?",
            expected=list(known),
            actual=expr.name,
            fix=f"Replace '{expr.name}' with '{suggestion}'.",
            replacement=edit(self.text, expr.span, suggestion),
        )

    def untyped(self, expr: Expr, found: Untyped) -> Result:
        return self.report(
            "PGX217",
            expr.span,
            f"{self.src(expr)} has a schema without a type in the expression profile, so it "
            "cannot be read in an expression.",
            actual=found.position.pointer,
        )

    # --- Fields and indexes -----------------------------------------------------------------

    def select(self, expr: Select, scope: Scope, *, lenient: bool) -> Result:
        operand = self.check(expr.operand, scope, lenient=lenient)
        return self.field(expr, expr.operand, operand, expr.name, expr.name_span, scope, lenient)

    def field(  # noqa: PLR0911, PLR0913, PLR0917 - one return for each case; the parts of the expression at hand
        self,
        expr: Expr,
        operand_expr: Expr,
        operand: Result,
        name: str,
        name_span: Span,
        scope: Scope,
        lenient: bool,
    ) -> Result:
        """Read the field ``name`` of ``operand``, by ``.name`` or by ``['name']``."""
        found = operand.type
        if isinstance(found, Error):
            return FAILED
        if isinstance(found, Nullable):
            return self.nullable_operand(operand_expr, found)
        path = None if operand.path is None else (*operand.path, name)
        match found:
            case Object():
                member = found.get(name)
                if member is None:
                    return self.unknown_field(operand_expr, name, name_span, found.names())
                declared = descend(operand.declared, "properties", name)
                self.fields.add(id(expr))
                return self.member(
                    expr, member.type, member.required, declared, path, scope, lenient, operand
                )
            case Union():
                self.fields.add(id(expr))
                return self.union_field(
                    expr, operand_expr, found, name, name_span, path, scope, lenient, operand
                )
            case MapOf():
                return self.map_value(expr, operand, found, name, scope)
            case _:
                if name == "length" and (is_string(found) or is_list(found)):
                    return self.length(name_span)
                return self.report(
                    "PGX202",
                    name_span,
                    f"{self.src(operand_expr)} is {a(found)}, which has no field '{name}'.",
                    expected=[],
                    actual=name,
                )

    def map_value(
        self, expr: Expr, operand: Result, found: MapOf, key: str, scope: Scope
    ) -> Result:
        """Read the value at the literal ``key`` of a map: it has a path, as a field has."""
        if isinstance(found.value, Untyped):
            return self.untyped(expr, found.value)
        path = None if operand.path is None else (*operand.path, key)
        declared = descend(operand.declared, "additionalProperties")
        return self.narrow(Result(found.value, declared, path, optional=operand.optional), scope)

    def member(  # noqa: PLR0913, PLR0917 - the parts of the expression at hand
        self,
        expr: Expr,
        found: PType,
        required: bool,
        declared: Type | None,
        path: Path | None,
        scope: Scope,
        lenient: bool,
        operand: Result,
    ) -> Result:
        """Return the result of reading a field of type ``found`` that may be optional."""
        if isinstance(found, Untyped):
            return self.untyped(expr, found)
        present = required or (path is not None and path in scope.facts.present)
        if not present and not lenient:
            text = self.src(expr)
            return self.report(
                "PGX205",
                expr.span,
                f"The field {text} is optional; test its presence with has({text}) before "
                "reading it.",
                actual=text,
                fix=f"Write has({text}) ? {text} : <default>.",
            )
        optional = operand.optional or not present
        return self.narrow(Result(found, declared, path, optional=optional), scope)

    def union_field(  # noqa: PLR0913, PLR0917 - the parts of the expression at hand
        self,
        expr: Expr,
        operand_expr: Expr,
        found: Union,
        name: str,
        name_span: Span,
        path: Path | None,
        scope: Scope,
        lenient: bool,
        operand: Result,
    ) -> Result:
        """Read the field ``name`` of a union: the tag, or a field every variant has alike."""
        if name == found.tag:
            return Result(Enum(found.tags()), optional=operand.optional)
        if all(v.get(name) is None for _, v in found.variants):
            names = sorted({n for _, v in found.variants for n, _ in v.fields})
            return self.unknown_field(operand_expr, name, name_span, names)
        live = found.live()
        having = [(tag, v.get(name)) for tag, v in live if v.get(name) is not None]
        members = [member for _, member in having if member is not None]
        if (
            not members
            or len(having) < len(live)
            or any(not same(m.type, members[0].type) for m in members)
        ):
            owners: list[JsonValue] = [tag for tag, v in found.variants if v.get(name) is not None]
            text = self.src(operand_expr)
            return self.report(
                "PGX209",
                name_span,
                f"The field '{name}' is not in every variant of {text} alike; test "
                f"{text}.{found.tag} first.",
                expected=owners,
                actual=list(found.tags()),
                fix=f"Write {text}.{found.tag} == '{owners[0]}' ? {text}.{name} : <default>.",
            )
        required = all(member.required for member in members)
        return self.member(expr, members[0].type, required, None, path, scope, lenient, operand)

    def unknown_field(
        self, operand_expr: Expr, name: str, name_span: Span, names: list[str]
    ) -> Result:
        suggestion = closest(name, names)
        owner = self.src(operand_expr)
        message = f"The field '{name}' does not exist on {owner}"
        if suggestion is None:
            return self.report(
                "PGX202", name_span, message + ".", expected=list(names), actual=name
            )
        replacement = edit(self.text, name_span, suggestion)
        if self.text[name_span.start : name_span.start + 1] in ("'", '"'):
            replacement = edit(self.text, name_span, f"'{suggestion}'")
        return self.report(
            "PGX202",
            name_span,
            f"{message}; did you mean '{suggestion}'?",
            expected=list(names),
            actual=name,
            fix=f"Replace '{name}' with '{suggestion}'.",
            replacement=replacement,
        )

    def length(self, name_span: Span) -> Result:
        return self.report(
            "PGX105",
            name_span,
            "Lists and strings have no field 'length'; use size().",
            actual="length",
            fix="Replace '.length' with '.size()'.",
            replacement=edit(self.text, name_span, "size()"),
        )

    def nullable_operand(self, expr: Expr, found: Nullable) -> Result:
        text = self.src(expr)
        return self.report(
            "PGX206",
            expr.span,
            f"{text} may be null; test it with {text} != null before using it.",
            expected=describe(found.inner),
            actual=describe(found),
            fix=f"Write {text} != null ? … : <default>.",
        )

    def index(self, expr: Index, scope: Scope, *, lenient: bool) -> Result:  # noqa: PLR0911 - one return for each case
        operand = self.check(expr.operand, scope, lenient=lenient)
        key = self.check(expr.index, scope)
        found = operand.type
        if isinstance(found, Error) or isinstance(key.type, Error):
            return FAILED
        if isinstance(found, Nullable):
            return self.nullable_operand(expr.operand, found)
        literal = expr.index if isinstance(expr.index, Literal) else None
        match found:
            case ListOf(element=element) if key.type == INT:
                if isinstance(element, Untyped):
                    return self.untyped(expr, element)
                if literal is not None and isinstance(literal.value, int) and operand.path:
                    path = (*operand.path, literal.value)
                    declared = descend(operand.declared, "items")
                    result = Result(element, declared, path, optional=operand.optional)
                    return self.narrow(result, scope)
                return Result(element)
            case MapOf() if is_string(key.type):
                if literal is not None:
                    return self.map_value(expr, operand, found, str(literal.value), scope)
                value = found.value
                if isinstance(value, Untyped):
                    return self.untyped(expr, value)
                return Result(value)
            case Object() | Union() if literal is not None and literal.kind == "string":
                return self.field(
                    expr, expr.operand, operand, str(literal.value), expr.index.span, scope, lenient
                )
            case _:
                return self.bad_index(expr, found, key.type)

    def bad_index(self, expr: Index, found: PType, key: PType) -> Result:
        allowed: str | None = None
        if isinstance(found, ListOf):
            allowed = "int"
        elif isinstance(found, MapOf):
            allowed = "string"
        elif isinstance(found, Object | Union):
            allowed = "a string literal that names a field"
        if allowed is None:
            return self.report(
                "PGX213",
                expr.index.span,
                f"{self.src(expr.operand)} is {a(found)}, which cannot be indexed.",
                actual=describe(found),
            )
        return self.report(
            "PGX213",
            expr.index.span,
            f"The index of {self.src(expr.operand)} must be {allowed}; "
            f"{self.src(expr.index)} is {a(key)}.",
            expected=allowed,
            actual=describe(key),
        )

    # --- Calls -------------------------------------------------------------------------------

    def is_namespace(self, expr: Expr | None, name: str, scope: Scope) -> bool:
        """Whether ``expr`` is the bare name ``name``, and that name is no variable."""
        return (
            isinstance(expr, Ident)
            and expr.name == name
            and expr.name not in self.variables
            and scope.local(name) is None
        )

    def call(self, expr: Call, scope: Scope) -> Result:  # noqa: PLR0911, PLR0912 - one return for each case; one branch for each case of the profile
        target = expr.target
        if target is None and expr.name == "has":
            return self.has(expr, scope)
        if target is not None and expr.name in MACROS:
            return self.macro(expr, target, scope)
        if self.is_namespace(target, _MATH, scope):
            return self.math(expr, scope)
        if (
            isinstance(target, Ident)
            and (target.name, expr.name) in _FOREIGN_NAMESPACED
            and self.is_namespace(target, target.name, scope)
        ):
            return self.foreign_function(expr, scope, (target.name, expr.name))
        if target is None and expr.name in _FOREIGN_FUNCTIONS:
            return self.foreign_function(expr, scope, None)
        receiver = None if target is None else self.check(target, scope)
        if receiver is not None and isinstance(receiver.type, Error):
            return FAILED
        if expr.name not in (_METHODS if target is not None else _GLOBAL_FUNCTIONS):
            if receiver is None:
                return self.no_overload(expr, [])
            if isinstance(receiver.type, Nullable):
                assert target is not None  # noqa: S101 - a receiver has a target
                return self.nullable_operand(target, receiver.type)
            if expr.name == "length" and (is_string(receiver.type) or is_list(receiver.type)):
                return self.length_call(expr)
            if expr.name in _FOREIGN_METHODS:
                assert target is not None  # noqa: S101 - a receiver has a target
                return self.foreign_method(expr, target, receiver.type)
            return self.no_overload(expr, [receiver.type])
        parts = [(arg, self.check(arg, scope)) for arg in expr.args]
        args = [result for _, result in parts]
        if any(isinstance(result.type, Error) for result in args):
            return FAILED
        if target is not None:
            assert receiver is not None  # noqa: S101 - a method has a receiver
            parts.insert(0, (target, receiver))
        for part, result in parts:
            if isinstance(result.type, Nullable):
                return self.nullable_operand(part, result.type)
        if target is None:
            return self.function(expr, [arg.type for arg in args])
        assert receiver is not None  # noqa: S101 - a method has a receiver
        return self.method(expr, receiver.type, [arg.type for arg in args])

    def no_overload(self, expr: Call, types: list[PType], *, namespace: str = "") -> Result:
        name = expr.name
        if name in _SIGNATURES:
            written = ", ".join(describe(t) for t in types)
            message = f"{namespace}{name}() cannot be applied to ({written})."
            expected: JsonValue = _SIGNATURES[name]
        else:
            message = f"There is no function or method '{name}' in the expression profile."
            expected = []
        return self.report(
            "PGX204",
            expr.name_span,
            message,
            expected=expected,
            actual=[describe(t) for t in types],
        )

    def function(self, expr: Call, types: list[PType]) -> Result:
        """Return a global function: ``size``, ``matches`` or a conversion."""
        found: PType | None = None
        if expr.name == "matches" and len(types) == 2:
            return self.matches(expr, types[0], types[1], expr.args[1])
        if len(types) == 1:
            if expr.name == "size":
                return self.size(expr, types[0])
            found = _conversion(expr.name, types[0])
        if found is None:
            return self.no_overload(expr, types)
        if expr.name in ("timestamp", "duration"):
            return self.time_literal(expr, found)
        return Result(found)

    def size(self, expr: Call, found: PType) -> Result:
        if is_string(found) or is_list(found) or isinstance(found, MapOf):
            return Result(INT, COUNT)
        return self.no_overload(expr, [found])

    def time_literal(self, expr: Call, found: PType) -> Result:
        argument = expr.args[0]
        if isinstance(argument, Literal) and isinstance(argument.value, str):
            parsed = (parse_timestamp if found == TIMESTAMP else parse_duration)(argument.value)
            if parsed is None:
                return self.report(
                    "PGX218",
                    argument.span,
                    f"{self.src(argument)} is not {a(found)}.",
                    actual=argument.value,
                )
        return Result(found)

    def length_call(self, expr: Call) -> Result:
        return self.report(
            "PGX105",
            expr.name_span,
            "Lists and strings have no field 'length'; use size().",
            actual="length()",
            fix="Replace '.length()' with '.size()'.",
            replacement=edit(self.text, expr.name_span, "size"),
        )

    def method(self, expr: Call, receiver: PType, types: list[PType]) -> Result:
        name = expr.name
        if name == "matches" and len(types) == 1:
            return self.matches(expr, receiver, types[0], expr.args[0])
        if name == "size" and not types:
            return self.size(expr, receiver)
        found: PType | None = None
        if name in ("contains", "startsWith", "endsWith"):
            if is_string(receiver) and len(types) == 1 and is_string(types[0]):
                found = BOOL
        elif name in ("lowerAscii", "upperAscii"):
            if is_string(receiver) and not types:
                found = STRING
        elif name == "slice":
            if is_list(receiver) and types == [INT, INT]:
                found = receiver
        elif name == "distinct" and is_list(receiver) and not types:
            found = receiver
        if found is None:
            return self.no_overload(expr, [receiver, *types])
        return Result(found)

    def matches(self, expr: Call, text: PType, pattern: PType, argument: Expr) -> Result:
        if not (is_string(text) and is_string(pattern)):
            return self.no_overload(expr, [text, pattern])
        if not (isinstance(argument, Literal) and isinstance(argument.value, str)):
            return self.report(
                "PGX212",
                argument.span,
                "The pattern of matches() must be a string literal, so that it is checked "
                "before the expression runs.",
                actual=self.src(argument),
            )
        reason = pattern_problem(argument.value)
        if reason is not None:
            return self.report(
                "PGX212",
                argument.span,
                f"The pattern {self.src(argument)} is not a portable regular expression: {reason}",
                actual=argument.value,
            )
        return Result(BOOL)

    def math(self, expr: Call, scope: Scope) -> Result:  # noqa: PLR0911 - one return for each case
        parts = [(arg, self.check(arg, scope).type) for arg in expr.args]
        types = [found for _, found in parts]
        if any(isinstance(t, Error) for t in types):
            return FAILED
        for arg, found in parts:
            if isinstance(found, Nullable):
                return self.nullable_operand(arg, found)
        if expr.name not in ("greatest", "least") or not types:
            return self.no_overload(expr, types, namespace="math.")
        if len(types) == 1 and isinstance(types[0], ListOf) and types[0].element in _NUMBERS:
            return Result(types[0].element)
        if all(t in _NUMBERS for t in types):
            if len(set(types)) == 1:
                return Result(types[0])
            return self.report(
                "PGX115",
                expr.name_span,
                f"math.{expr.name}() does not mix double and int.",
                actual=[describe(t) for t in types],
                fix="Write every argument as a double, or every argument as an int.",
            )
        return self.no_overload(expr, types, namespace="math.")

    def foreign_function(
        self, expr: Call, scope: Scope, namespaced: tuple[str, str] | None
    ) -> Result:
        """``PGX113``: a function of JavaScript or Python, ``namespaced`` as ``Math.max``."""
        for arg in expr.args:
            self.check(arg, scope)
        counterpart: str | None
        if namespaced is None:
            written = expr.name
            language, counterpart, how = _FOREIGN_FUNCTIONS[written]
            span = expr.name_span
        else:
            written = ".".join(namespaced)
            language = "JavaScript"
            counterpart = _FOREIGN_NAMESPACED[namespaced]
            how = f"writes {counterpart}()"
            span = Span(expr.span.start, expr.name_span.end)
        if counterpart is None:
            return self.report(
                "PGX113",
                span,
                f"'{written}' is a function of {language}; it has no counterpart in CEL.",
                actual=written,
            )
        whole, text = self.corrected(expr, span, counterpart)
        return self.report(
            "PGX113",
            span,
            f"'{written}' is a function of {language}; CEL {how}.",
            actual=written,
            fix=f"Write {text}.",
            replacement=whole,
        )

    def foreign_method(self, expr: Call, target: Expr, receiver: PType) -> Result:
        name = expr.name
        receiving = self.src(target)
        args = ", ".join(self.src(arg) for arg in expr.args)
        kind = "Strings" if is_string(receiver) else "Lists" if is_list(receiver) else "Values"
        counterpart: str | None = None
        message = f"{kind} have no method '{name}'"
        if name == "includes" and is_string(receiver):
            counterpart = f"{receiving}.contains({args})"
            message += "; a substring is tested with contains()."
        elif name == "includes":
            counterpart = f"{args} in {receiving}"
            message += "; membership is written with 'in'."
        elif name in ("some", "every"):
            macro = "exists" if name == "some" else "all"
            counterpart = f"{receiving}.{macro}({args})"
            message += f"; CEL writes {macro}()."
        elif name == "find":
            counterpart = f"{receiving}.filter({args})[0]"
            message += "; CEL writes filter(…)[0]."
        elif name == "toString":
            counterpart = f"string({receiving})"
            message += "; CEL converts with string()."
        elif name == "indexOf":
            message += (
                "; membership is written with 'in', and a substring is tested with contains()."
            )
        else:
            message += f"; '{name}' is a method of JavaScript and has no counterpart in CEL."
        if counterpart is None:
            return self.report("PGX111", expr.name_span, message, actual=name)
        whole, _ = self.corrected(expr, expr.span, counterpart)
        return self.report(
            "PGX111",
            expr.name_span,
            message,
            actual=name,
            fix=f"Write {counterpart}.",
            replacement=whole,
        )

    # --- Macros ------------------------------------------------------------------------------

    def has(self, expr: Call, scope: Scope) -> Result:  # noqa: PLR0911 - one return for each case
        if len(expr.args) != 1:
            return self.report(
                "PGX211",
                expr.name_span,
                f"has() takes one argument, a field selection; it was given {len(expr.args)}.",
                actual=len(expr.args),
            )
        argument = expr.args[0]
        if not isinstance(argument, Select):
            return self.report(
                "PGX210",
                argument.span,
                "The argument of has() must be a field selection, such as has(input.note).",
            )
        operand = self.check(argument.operand, scope)
        found = operand.type
        if isinstance(found, Error):
            return FAILED
        if isinstance(found, Nullable):
            return self.nullable_operand(argument.operand, found)
        if isinstance(found, Object):
            names = found.names()
        elif isinstance(found, Union):
            names = sorted({name for _, v in found.variants for name, _ in v.fields})
        elif isinstance(found, MapOf):
            names = None
        else:
            return self.report(
                "PGX210",
                argument.span,
                f"{self.src(argument.operand)} is {a(found)}, which has no fields to "
                "test with has().",
            )
        if names is not None and argument.name not in names:
            return self.unknown_field(argument.operand, argument.name, argument.name_span, names)
        facts = NO_FACTS
        if operand.path is not None:
            facts = Facts(present=frozenset({(*operand.path, argument.name)}))
        return Result(BOOL, when_true=facts)

    def macro(self, expr: Call, target: Expr, scope: Scope) -> Result:  # noqa: PLR0911, PLR0912 - one return for each case; one branch for each case of the profile
        receiver = self.check(target, scope)
        found = receiver.type
        if isinstance(found, Error):
            return FAILED
        if isinstance(found, Nullable):
            return self.nullable_operand(target, found)
        if not (is_list(found) or isinstance(found, MapOf)):
            return self.no_overload(expr, [found])
        if len(expr.args) != 2:
            return self.report(
                "PGX211",
                expr.name_span,
                f"{expr.name}() takes two arguments, a variable and an expression; it was given "
                f"{len(expr.args)}.",
                actual=len(expr.args),
            )
        variable, body = expr.args
        if not isinstance(variable, Ident):
            return self.report(
                "PGX211",
                variable.span,
                f"The first argument of {expr.name}() must be the name of a variable.",
                actual=self.src(variable),
            )
        if variable.name == _MATH or variable.name in self.variables or scope.local(variable.name):
            return self.report(
                "PGX211",
                variable.span,
                f"The iteration variable '{variable.name}' hides a name that is already in use; "
                "choose another.",
                actual=variable.name,
            )
        element: PType
        if isinstance(found, ListOf):
            element = found.element
        elif isinstance(found, EmptyList):
            element = ERROR
        else:
            element = STRING
        inner = Scope((*scope.locals, (variable.name, element)), scope.facts)
        result = self.check(body, inner)
        if isinstance(found, EmptyList):
            # The body never runs, and its variable has no type: only its own mistakes count.
            return Result(BOOL) if expr.name in ("all", "exists") else Result(EmptyList())
        if isinstance(result.type, Error):
            return FAILED
        if expr.name == "map":
            made = ListOf(result.type)
            return Result(
                made, None if isinstance(found, MapOf) else _mapped(receiver.declared, made)
            )
        if result.type != BOOL:
            return self.condition(body, result, "{}")
        if expr.name != "filter":
            return Result(BOOL)
        if isinstance(found, MapOf):
            return Result(ListOf(STRING))
        filtered = _filtered(receiver.declared) if receiver.declared is not None else None
        return Result(found, filtered)

    # --- Operators ---------------------------------------------------------------------------

    def condition(self, expr: Expr, result: Result, written: str) -> Result:
        """Report a condition that is not a ``bool`` (``PGX117``); ``written`` frames the fix."""
        found = result.type
        text = self.src(expr)
        if isinstance(found, Nullable):
            fix = f"{text} != null"
        elif is_string(found) or is_list(found) or isinstance(found, MapOf):
            fix = f"size({text}) > 0"
        elif found in _NUMBERS:
            fix = f"{text} != 0"
        else:
            return self.report(
                "PGX117",
                expr.span,
                f"A condition must be a bool; {text} is {a(found)}.",
                expected="bool",
                actual=describe(found),
            )
        return self.report(
            "PGX117",
            expr.span,
            f"A condition must be a bool; {text} is {a(found)}, and there is no truthiness in CEL.",
            expected="bool",
            actual=describe(found),
            fix=f"Write {fix}.",
            replacement=edit(self.text, expr.span, written.format(fix)),
        )

    def unary(self, expr: Unary, scope: Scope) -> Result:
        operand = self.check(expr.operand, scope)
        found = operand.type
        if isinstance(found, Error):
            # A mistake inside '!' keeps the facts its operand has, swapped, as '&&' does; '-'
            # keeps none, since it takes a number.
            negated = expr.op == "!"
            return Result(
                ERROR,
                when_true=operand.when_false if negated else NO_FACTS,
                when_false=operand.when_true if negated else NO_FACTS,
            )
        if expr.op == "!":
            if found != BOOL:
                return self.condition(expr.operand, operand, "({})")
            return Result(BOOL, when_true=operand.when_false, when_false=operand.when_true)
        if isinstance(found, Nullable):
            return self.nullable_operand(expr.operand, found)
        if found in (INT, DOUBLE, DURATION):
            return Result(found)
        return self.report(
            "PGX203",
            expr.span,
            f"'-' cannot be applied to {a(found)}.",
            expected=["int", "double", "duration"],
            actual=[describe(found)],
        )

    def binary(self, expr: Binary, scope: Scope) -> Result:
        match expr.op:
            case "&&" | "||":
                return self.logical(expr, scope)
            case "==" | "!=":
                return self.equality(expr, scope)
            case "in":
                return self.membership(expr, scope)
            case "<" | "<=" | ">" | ">=":
                return self.ordering(expr, scope)
            case "??":
                return self.coalesce(expr, scope)
            case _:
                return self.arithmetic(expr, scope)

    def logical(self, expr: Binary, scope: Scope) -> Result:
        left = self.check(expr.left, scope)
        facts = left.when_true if expr.op == "&&" else left.when_false
        right = self.check(expr.right, scope.with_facts(facts))
        failed = [result for result in (left, right) if isinstance(result.type, Error)]
        for part, result in ((expr.left, left), (expr.right, right)):
            if not isinstance(result.type, Error) and result.type != BOOL:
                failed.append(self.condition(part, result, "{}"))
        # The facts of the operands that are bools hold also when another operand is a mistake, so
        # that the expression around it is checked with them and reports no second mistake.
        known = NO_FACTS
        for result in (left, right):
            if result.type == BOOL:
                known = known.merge(result.when_true if expr.op == "&&" else result.when_false)
        found = ERROR if failed else BOOL
        if expr.op == "&&":
            return Result(found, when_true=known)
        return Result(found, when_false=known)

    def equality(self, expr: Binary, scope: Scope) -> Result:  # noqa: PLR0911 - one return for each case
        for side, other in ((expr.right, expr.left), (expr.left, expr.right)):
            if self.is_namespace(side, "undefined", scope):
                return self.undefined(expr, other, scope)
        for side, other in ((expr.right, expr.left), (expr.left, expr.right)):
            if isinstance(side, Literal) and side.kind == "null":
                return self.null_test(expr, other, scope)
        left = self.check(expr.left, scope)
        right = self.check(expr.right, scope)
        if isinstance(left.type, Error) or isinstance(right.type, Error):
            return FAILED
        for result, side, other in ((left, expr.left, expr.right), (right, expr.right, expr.left)):
            if (
                isinstance(result.type, Enum)
                and isinstance(other, Literal)
                and other.kind == "string"
            ):
                problem = self.enum_literal(result.type, side, other)
                if problem is not None:
                    return problem
        if common(left.type, right.type) is None and not _mixed(left.type, right.type):
            return self.report(
                "PGX203",
                expr.op_span,
                f"'{expr.op}' cannot compare {a(left.type)} with {a(right.type)}.",
                expected=["A, A", "int, double"],
                actual=[describe(left.type), describe(right.type)],
            )
        facts = self.tag_facts(expr.left, expr.right, scope) or self.tag_facts(
            expr.right, expr.left, scope
        )
        if facts is None:
            return Result(BOOL)
        positive, negative = facts
        if expr.op == "!=":
            positive, negative = negative, positive
        return Result(BOOL, when_true=positive, when_false=negative)

    def tag_facts(self, side: Expr, other: Expr, scope: Scope) -> tuple[Facts, Facts] | None:
        """Return the facts of ``p.tag == 'v'``, ``side`` being ``p.tag``: when true, when false."""
        if not isinstance(other, Literal):
            return None
        tags = self.union_tags(side, scope)
        if tags is None or other.kind != "string":
            return None
        union_path, all_tags = tags
        chosen = frozenset({str(other.value)})
        return (
            Facts(variants=((union_path, chosen),)),
            Facts(variants=((union_path, frozenset(all_tags) - chosen),)),
        )

    def union_tags(self, side: Expr, scope: Scope) -> tuple[Path, tuple[str, ...]] | None:
        """When ``side`` reads the tag of a union at a path: that path and the tags possible."""
        name: object
        if isinstance(side, Select):
            operand, name = side.operand, side.name
        elif isinstance(side, Index) and isinstance(side.index, Literal):
            operand, name = side.operand, side.index.value
        else:
            return None
        result = self.quietly(operand, scope)
        if result.path is None or not isinstance(result.type, Union) or name != result.type.tag:
            return None
        return result.path, result.type.tags()

    def enum_literal(self, found: Enum, side: Expr, literal: Literal) -> Result | None:
        if literal.value in found.values:
            return None
        return self.report(
            "PGX207",
            literal.span,
            f"{self.src(side)} is one of {', '.join(found.values)}; it is never "
            f"{self.src(literal)}.",
            expected=list(found.values),
            actual=str(literal.value),
        )

    def undefined(self, expr: Binary, other: Expr, scope: Scope) -> Result:
        result = self.check(other, scope, lenient=True)
        if isinstance(result.type, Error):
            return FAILED
        if not isinstance(other, Select):
            return self.report(
                "PGX108",
                expr.span,
                "'undefined' does not exist in CEL; an absent field is tested with has().",
                actual="undefined",
                fix=_UNDEFINED_FIX,
            )
        text = self.src(other)
        written = f"has({text})" if expr.op == "!=" else f"!has({text})"
        return self.report(
            "PGX108",
            expr.span,
            "'undefined' does not exist in CEL; an absent field is tested with has().",
            actual="undefined",
            fix=f"Write {written}.",
            replacement=edit(self.text, expr.span, written),
        )

    def null_test(self, expr: Binary, other: Expr, scope: Scope) -> Result:  # noqa: PLR0911 - one return for each case
        result = self.check(other, scope, lenient=True)
        found = result.type
        if isinstance(found, Error):
            return FAILED
        text = self.src(other)
        is_nullable = isinstance(found, Nullable) or found == NULL
        if result.optional and not is_nullable:
            return self.absent_is_not_null(expr, other, scope)
        if result.optional:
            return self.report(
                "PGX205",
                other.span,
                f"The field {text} is optional; test its presence with has({text}) before "
                "reading it.",
                actual=text,
                fix=f"Write has({text}) && {self.src(expr)}.",
            )
        if not is_nullable:
            return self.report(
                "PGX215",
                expr.span,
                f"{text} is {a(found)}, which is never null.",
                actual=describe(found),
            )
        if result.path is None:
            return Result(BOOL)
        facts = Facts(not_null=frozenset({result.path}))
        if expr.op == "==":
            return Result(BOOL, when_false=facts)
        return Result(BOOL, when_true=facts)

    def testable(self, expr: Expr, scope: Scope) -> bool:
        """Whether has() tests the presence of ``expr``: its last field is the only optional one."""
        return (
            isinstance(expr, Select)
            and not self.quietly(expr.operand, scope, lenient=True).optional
        )

    def absent_is_not_null(self, expr: Binary, other: Expr, scope: Scope) -> Result:
        """Report ``PGX114``: a null test of a path that reads an optional field."""
        text = self.src(other)
        message = (
            f"{text} reads an optional field: when the field is absent it is not null, and reading "
            "it is an error; test presence with has()."
        )
        if self.testable(other, scope):
            written = f"!has({text})" if expr.op == "==" else f"has({text})"
            return self.report(
                "PGX114",
                expr.span,
                message,
                actual=text,
                fix=f"Write {written}.",
                replacement=edit(self.text, expr.span, written),
            )
        return self.report(
            "PGX114",
            expr.span,
            message,
            actual=text,
            fix="Test the presence of each optional field on the path with has().",
        )

    def membership(self, expr: Binary, scope: Scope) -> Result:
        left = self.check(expr.left, scope)
        right = self.check(expr.right, scope)
        if isinstance(left.type, Error) or isinstance(right.type, Error):
            return FAILED
        for side, result in ((expr.left, left), (expr.right, right)):
            if isinstance(result.type, Nullable):
                return self.nullable_operand(side, result.type)
        container = right.type
        if not _fits(left.type, container):
            return self.report(
                "PGX214",
                expr.op_span,
                f"'in' cannot test {a(left.type)} in {a(container)}; the right "
                "operand is a list of values like the left one, or a map with string keys.",
            )
        if isinstance(left.type, Enum) and isinstance(expr.right, ListLit):
            for element in expr.right.elements:
                if isinstance(element, Literal) and element.kind == "string":
                    problem = self.enum_literal(left.type, expr.left, element)
                    if problem is not None:
                        return problem
        if (
            isinstance(container, ListOf)
            and isinstance(container.element, Enum)
            and isinstance(expr.left, Literal)
            and expr.left.kind == "string"
        ):
            problem = self.enum_literal(container.element, expr.right, expr.left)
            if problem is not None:
                return problem
        return Result(BOOL, when_true=self.tag_list_facts(expr, scope))

    def tag_list_facts(self, expr: Binary, scope: Scope) -> Facts:
        if not isinstance(expr.right, ListLit):
            return NO_FACTS
        values: list[str] = []
        for element in expr.right.elements:
            if not (isinstance(element, Literal) and element.kind == "string"):
                return NO_FACTS
            values.append(str(element.value))
        tags = self.union_tags(expr.left, scope)
        if tags is None:
            return NO_FACTS
        return Facts(variants=((tags[0], frozenset(values)),))

    def ordering(self, expr: Binary, scope: Scope) -> Result:
        left = self.check(expr.left, scope)
        right = self.check(expr.right, scope)
        if isinstance(left.type, Error) or isinstance(right.type, Error):
            return FAILED
        for side, result in ((expr.left, left), (expr.right, right)):
            if isinstance(result.type, Nullable):
                return self.nullable_operand(side, result.type)
        pair = (left.type, right.type)
        if (
            (pair[0] in _NUMBERS and pair[1] in _NUMBERS)
            or (is_string(pair[0]) and is_string(pair[1]))
            or pair in ((TIMESTAMP, TIMESTAMP), (DURATION, DURATION))
        ):
            return Result(BOOL)
        return self.report(
            "PGX203",
            expr.op_span,
            f"'{expr.op}' cannot order {a(pair[0])} and {a(pair[1])}.",
            expected=["num, num", "string, string", "timestamp, timestamp", "duration, duration"],
            actual=[describe(pair[0]), describe(pair[1])],
        )

    def coalesce(self, expr: Binary, scope: Scope) -> Result:
        left = self.check(expr.left, scope, lenient=True)
        self.check(expr.right, scope)
        if isinstance(left.type, Error):
            return FAILED
        text, default = self.src(expr.left), self.src(expr.right)
        fix = (
            f"Write has({text}) ? {text} : {default}, or {text} != null ? {text} : {default} for "
            "a nullable field."
        )
        written: str | None = None
        if left.optional:
            if self.testable(expr.left, scope):
                written = f"has({text}) ? {text} : {default}"
        elif isinstance(left.type, Nullable):
            written = f"{text} != null ? {text} : {default}"
        return self.report(
            "PGX104",
            expr.op_span,
            "'??' does not exist in CEL; choose a default with has() and '?:'.",
            actual="??",
            fix=fix,
            replacement=None if written is None else edit(self.text, expr.span, written),
        )

    def hyphenated(self, expr: Binary, scope: Scope) -> Result | None:
        """``steps.check-stock``: an unknown field minus an unknown variable (``PGX119``)."""
        left = expr.left
        root = expr.right
        while isinstance(root, Select | Index | Call) and not (
            isinstance(root, Call) and root.target is None
        ):
            operand = root.target if isinstance(root, Call) else root.operand
            assert operand is not None  # noqa: S101 - a method has a target
            root = operand
        if not (isinstance(left, Select) and isinstance(root, Ident)):
            return None
        if root.name in self.variables or scope.local(root.name) is not None:
            return None
        owner = self.quietly(left.operand, scope).type
        if not isinstance(owner, Object) or owner.get(left.name) is not None:
            return None
        joined = f"{left.name}-{root.name}"
        camel = left.name + root.name[:1].upper() + root.name[1:]
        if isinstance(left.operand, Ident) and left.operand.name == "steps" and owner.get(camel):
            whole, text = self.corrected(expr, Span(left.name_span.start, root.span.end), camel)
            message = (
                f"'{joined}' is read as '{left.name}' minus '{root.name}'; step identifiers are "
                "lower camelCase."
            )
        elif owner.get(joined) is not None:
            span = Span(left.operand.span.end, root.span.end)
            whole, text = self.corrected(expr, span, f"['{joined}']")
            message = (
                f"'{joined}' is read as '{left.name}' minus '{root.name}'; a field whose name is "
                "not an identifier is read with an index."
            )
        else:
            return None
        return self.report(
            "PGX119",
            Span(left.name_span.start, root.span.end),
            message,
            actual=joined,
            fix=f"Write {text}.",
            replacement=whole,
        )

    def arithmetic(self, expr: Binary, scope: Scope) -> Result:  # noqa: PLR0911 - one return for each case
        if expr.op == "-":
            hyphenated = self.hyphenated(expr, scope)
            if hyphenated is not None:
                return hyphenated
        left = self.check(expr.left, scope)
        right = self.check(expr.right, scope)
        if isinstance(left.type, Error) or isinstance(right.type, Error):
            return FAILED
        for side, result in ((expr.left, left), (expr.right, right)):
            if isinstance(result.type, Nullable):
                return self.nullable_operand(side, result.type)
        found = _arithmetic(expr.op, left.type, right.type)
        if found is not None:
            return Result(found)
        if _mixed(left.type, right.type):
            return self.mixed(expr, left.type)
        if expr.op == "+" and (is_string(left.type) or is_string(right.type)):
            return self.string_plus(expr, left.type, right.type)
        return self.report(
            "PGX203",
            expr.op_span,
            f"'{expr.op}' cannot be applied to {a(left.type)} and {a(right.type)}.",
            actual=[describe(left.type), describe(right.type)],
        )

    def mixed(self, expr: Binary, left: PType) -> Result:
        """``PGX115``: arithmetic on an ``int`` and a ``double``."""
        double_side, int_side = (
            (expr.left, expr.right) if left == DOUBLE else (expr.right, expr.left)
        )
        message = (
            f"Arithmetic does not mix double and int: {self.src(double_side)} is a double and "
            f"{self.src(int_side)} is an int."
        )
        if isinstance(int_side, Literal):
            return self.report(
                "PGX115",
                expr.op_span,
                message,
                actual=["double", "int"] if left == DOUBLE else ["int", "double"],
                fix=f"Write the literal as {int_side.value}.0.",
                replacement=edit(self.text, int_side.span, f"{int_side.value}.0"),
            )
        return self.report(
            "PGX115",
            expr.op_span,
            message,
            actual=["double", "int"] if left == DOUBLE else ["int", "double"],
            fix=f"Convert it with double({self.src(int_side)}).",
        )

    def string_plus(self, expr: Binary, left: PType, right: PType) -> Result:
        """``PGX112``: a string added to a value that is not a string."""
        other, found, side = (
            (expr.right, right, "right") if is_string(left) else (expr.left, left, "left")
        )
        message = f"'+' joins two strings; the {side} operand is {a(found)}."
        if found not in _STRINGABLE:
            return self.report("PGX112", other.span, message, actual=describe(found))
        text = self.src(other)
        return self.report(
            "PGX112",
            other.span,
            message,
            actual=describe(found),
            fix=f"Convert it with string({text}).",
            replacement=edit(self.text, other.span, f"string({text})"),
        )

    def conditional(self, expr: Conditional, scope: Scope) -> Result:
        condition = self.check(expr.condition, scope)
        if not isinstance(condition.type, Error) and condition.type != BOOL:
            self.condition(expr.condition, condition, "{}")
            condition = FAILED
        then = self.check(expr.then, scope.with_facts(condition.when_true))
        otherwise = self.check(expr.otherwise, scope.with_facts(condition.when_false))
        if any(isinstance(r.type, Error) for r in (condition, then, otherwise)):
            return FAILED
        found = common(then.type, otherwise.type)
        if found is None:
            return self.report(
                "PGX208",
                expr.otherwise.span,
                f"The branches of '?:' have no common type: {self.src(expr.then)} is "
                f"{a(then.type)} and {self.src(expr.otherwise)} is "
                f"{a(otherwise.type)}.",
                expected=describe(then.type),
                actual=describe(otherwise.type),
            )
        return Result(found)

    def list_literal(self, expr: ListLit, scope: Scope) -> Result:
        results = [self.check(element, scope) for element in expr.elements]
        if any(isinstance(r.type, Error) for r in results):
            return FAILED
        if not results:
            return Result(EmptyList())
        element = results[0].type
        for part, result in map(_pair, expr.elements[1:], results[1:]):
            joined = common(element, result.type)
            if joined is None:
                return self.report(
                    "PGX208",
                    part.span,
                    f"The elements of a list have one type; {self.src(part)} is "
                    f"{a(result.type)} and the elements before it are "
                    f"{describe(element)}.",
                    expected=describe(element),
                    actual=describe(result.type),
                )
            element = joined
        return Result(ListOf(element))

    def map_literal(self, expr: MapLit, scope: Scope) -> Result:
        keys = [k for k, _ in expr.entries if isinstance(k, Literal) and k.kind == "string"]
        if len(keys) == len(expr.entries):
            values = [self.check(value, scope) for _, value in expr.entries]
            if any(isinstance(r.type, Error) for r in values):
                return FAILED
            fields = tuple(
                (str(key.value), Field(result.type, required=True))
                for key, result in map(_pair, keys, values)
            )
            return Result(Object(fields))
        value_type: PType | None = None
        for key, value in expr.entries:
            key_result = self.check(key, scope)
            result = self.check(value, scope)
            if isinstance(key_result.type, Error) or isinstance(result.type, Error):
                return FAILED
            if not is_string(key_result.type):
                return self.report(
                    "PGX208",
                    key.span,
                    f"The keys of a map are strings; {self.src(key)} is {a(key_result.type)}.",
                    expected="string",
                    actual=describe(key_result.type),
                )
            joined = result.type if value_type is None else common(value_type, result.type)
            if joined is None:
                assert value_type is not None  # noqa: S101 - the first value always joins
                return self.report(
                    "PGX208",
                    value.span,
                    f"The values of a map have one type; {self.src(value)} is "
                    f"{a(result.type)} and the values before it are "
                    f"{describe(value_type)}.",
                    expected=describe(value_type),
                    actual=describe(result.type),
                )
            value_type = joined
        assert value_type is not None  # noqa: S101 - a map literal without entries is an object
        return Result(MapOf(value_type))

    # --- Strings of a manifest ---------------------------------------------------------------

    def embedded(self, expr: Expr) -> Result:
        """Check an expression embedded in a template: its type must convert to a string."""
        result = self.check(expr, Scope())
        found = result.type
        if isinstance(found, Error) or is_embeddable(found):
            return result
        return self.report(
            "PGX216",
            expr.span,
            f"{self.src(expr)} is {a(found)}, which is not put into a string; "
            "only a string, an int, a double or a bool is.",
            expected=["string", "int", "double", "bool"],
            actual=describe(found),
        )


_LITERAL_TYPES: dict[str, PType] = {
    "int": INT,
    "double": DOUBLE,
    "string": STRING,
    "bool": BOOL,
    "null": NULL,
}


def _pair[First, Second](first: First, second: Second) -> tuple[First, Second]:
    return first, second


_VOWEL_TYPES = ("int", "object", "error")
"""The types whose description begins with a vowel sound."""


def a(found: PType) -> str:
    """Write ``found`` with its indefinite article, as in "an int" or "a string"."""
    text = describe(found)
    return ("an " if text.startswith(_VOWEL_TYPES) else "a ") + text


def _mixed(first: PType, second: PType) -> bool:
    """Whether one of the two types is ``int`` and the other ``double``."""
    return first != second and first in _NUMBERS and second in _NUMBERS


def _fits(element: PType, container: PType) -> bool:
    """Whether ``element in container`` has an overload: ``A in list(A)`` or ``string in map(A)``.

    Unlike ``==``, membership makes no exception for an ``int`` and a ``double``.
    """
    if isinstance(container, ListOf):
        return common(element, container.element) is not None
    if isinstance(container, MapOf):
        return is_string(element)
    return isinstance(container, EmptyList)


def _conversion(name: str, found: PType) -> PType | None:
    """Return the type of the conversion ``name(found)``, if there is one."""
    match name:
        case "int" if found in _NUMBERS or is_string(found):
            return INT
        case "double" if found in _NUMBERS or is_string(found):
            return DOUBLE
        case "string" if found in _STRINGABLE or is_string(found):
            return STRING
        case "timestamp" if is_string(found):
            return TIMESTAMP
        case "duration" if is_string(found):
            return DURATION
        case _:  # pragma: no mutate - without this case the function returns None all the same
            return None


def _arithmetic(op: str, left: PType, right: PType) -> PType | None:  # noqa: PLR0911 - one return for each case
    """Return the type of ``left op right`` for an arithmetic operator, if it has an overload."""
    if left == right and left in _NUMBERS and (op != "%" or left == INT):
        return left
    if op == "+":
        if is_string(left) and is_string(right):
            return STRING
        if is_list(left) and is_list(right):
            return common(left, right)
        if {left, right} == {TIMESTAMP, DURATION}:
            return TIMESTAMP
        if left == right == DURATION:
            return DURATION
    if op == "-":
        if left == TIMESTAMP and right in (TIMESTAMP, DURATION):
            return DURATION if right == TIMESTAMP else TIMESTAMP
        if left == right == DURATION:
            return DURATION
    return None


# --- Checking a string ---------------------------------------------------------------------------


@dataclass(frozen=True, slots=True, eq=False)
class Checked:
    """An expression, template or literal that type checking accepted, ready to be evaluated.

    ``lenient`` is set for a whole value of the form ``member`` that is a plain path: a field on
    the path that is absent makes the value absent. ``fields`` are the selections and indexes that
    read a field of an object or a union (by ``id``). ``variables`` are the declared schemas of the
    variables, and ``types`` their profile types.
    """

    shape: Shape
    result: Result
    types: Mapping[str, PType]
    variables: Mapping[str, Type]
    lenient: bool
    fields: frozenset[int]
    pointer: str
    source: str | None

    def schema(self) -> JsonValue:
        """Return the schema of the value, by the rules of "The schema of an expression"."""
        if self.result.declared is not None:
            return export(self.result.declared)
        return to_schema(self.result.type)


@dataclass(frozen=True, slots=True)
class Rejected:
    """A string whose expressions have syntax or type errors, one diagnostic per mistake."""

    diagnostics: tuple[Diagnostic, ...]


def check(
    expression: str,
    variables: Mapping[str, Type],
    *,
    form: Form = "expression",
    pointer: str = "",
    source: str | None = None,
) -> Checked | Rejected:
    """Check ``expression``, a string of ``form``, against the types of ``variables``.

    ``pointer`` and ``source`` name the string in the diagnostics: the pointer of the manifest
    string in its document, or the empty string for an expression given on its own.
    """
    reading = read(expression, form)
    problems = list(reading.problems)
    shape = reading.shape
    if shape is None:
        return Rejected(tuple(p.diagnostic(pointer, source) for p in problems))
    checker = _Checker(expression, variables)
    result = Result(STRING)
    lenient = form == "member" and isinstance(shape, Whole) and plain_path(shape.expr)
    if isinstance(shape, Whole):
        result = checker.check(shape.expr, Scope(), lenient=lenient)
    elif isinstance(shape, Template):
        for part in shape.parts:
            if not isinstance(part, str):
                checker.embedded(part)
    problems.extend(checker.problems)
    if problems:
        ordered = sorted(problems, key=lambda p: (p.span.start, p.span.end))
        return Rejected(tuple(p.diagnostic(pointer, source) for p in ordered))
    return Checked(
        shape,
        result,
        checker.types,
        variables,
        lenient,
        frozenset(checker.fields),
        pointer,
        source,
    )
