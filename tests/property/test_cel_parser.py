"""Laws of the parser of the restricted CEL profile."""

from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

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
    parts,
    unparse,
)
from processgrid.core.cel.lexer import KEYWORDS, MAX_INT, RESERVED
from processgrid.core.cel.parser import MAX_DEPTH, parse

OPERATORS: list[BinaryOp] = [
    "||",
    "&&",
    "==",
    "!=",
    "<",
    "<=",
    ">",
    ">=",
    "in",
    "+",
    "-",
    "*",
    "/",
    "%",
    "??",
]
CONTEXT_WORDS = {"and", "or", "not", "typeof"}

names = st.from_regex(r"[_a-zA-Z][_a-zA-Z0-9]{0,6}", fullmatch=True).filter(
    lambda name: name not in KEYWORDS and name not in RESERVED and name not in CONTEXT_WORDS
)
selectors = st.from_regex(r"[_a-zA-Z][_a-zA-Z0-9]{0,6}", fullmatch=True).filter(
    lambda name: name not in KEYWORDS
)
text = st.text(st.characters(exclude_categories=["Cs"]), max_size=8)

literals: st.SearchStrategy[Expr] = st.one_of(
    st.integers(0, MAX_INT).map(lambda value: Literal("int", value)),
    st.floats(min_value=0, allow_infinity=False, allow_nan=False).map(
        lambda value: Literal("double", value)
    ),
    text.map(lambda value: Literal("string", value)),
    st.booleans().map(lambda value: Literal("bool", value)),
    st.just(Literal("null", None)),
)
leaves: st.SearchStrategy[Expr] = st.one_of(names.map(Ident), literals)


def compound(children: st.SearchStrategy[Expr]) -> st.SearchStrategy[Expr]:
    arguments = st.lists(children, max_size=3).map(tuple)
    return st.one_of(
        st.builds(Select, children, selectors),
        st.builds(Index, children, children),
        st.builds(Call, names, arguments),
        st.builds(Call, selectors, arguments, children),
        st.builds(Unary, st.sampled_from(["!", "-"]), children),
        st.builds(Binary, st.sampled_from(OPERATORS), children, children),
        st.builds(Conditional, children, children, children),
        st.builds(ListLit, arguments),
        st.builds(MapLit, st.lists(st.tuples(children, children), max_size=3).map(tuple)),
    )


def without_duplicate_keys(expr: Expr) -> bool:
    """A map literal whose literal string keys repeat is refused by the parser."""
    stack = [expr]
    while stack:
        node = stack.pop()
        if isinstance(node, MapLit):
            keys = [
                k.value for k, _ in node.entries if isinstance(k, Literal) and k.kind == "string"
            ]
            if len(keys) != len(set(keys)):
                return False
        stack.extend(parts(node))
    return True


# Trees are slow to generate on a loaded machine; that is not a failure of the parser.
GENERATION = settings(suppress_health_check=[HealthCheck.too_slow])

trees = st.recursive(leaves, compound, max_leaves=12).filter(
    lambda expr: depth(expr) <= MAX_DEPTH and without_duplicate_keys(expr)
)


@GENERATION
@given(trees)
def test_printing_a_tree_and_parsing_it_again_gives_the_same_tree(expr: Expr) -> None:
    parsed = parse(unparse(expr))
    assert parsed.mistakes == ()
    assert parsed.expr == expr


@GENERATION
@given(trees)
def test_printing_is_a_fixed_point_after_one_round(expr: Expr) -> None:
    printed = unparse(expr)
    assert unparse(parse(printed).expr) == printed


@GENERATION
@given(trees)
def test_the_spans_of_a_parsed_tree_lie_within_the_text(expr: Expr) -> None:
    printed = unparse(expr)
    parsed = parse(printed).expr
    assert 0 <= parsed.span.start <= parsed.span.end <= len(printed)
