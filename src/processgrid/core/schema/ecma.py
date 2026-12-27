r"""Regular expressions of ECMA-262 read with the flag ``u``, as JSON Schema 2020-12 reads them.

``translate`` reads a pattern by the grammar of ECMA-262 with the flag ``u`` and no other, and
writes a pattern that ``re.search`` matches as ECMA-262 does: on the code points
of the string, unanchored; ``.`` any code point but a line terminator; ``^`` and ``$`` the start and
the end of the input; ``\d``, ``\w`` and ``\b`` ASCII; ``\s`` the white space and line terminators
of ECMA-262, U+00A0 among them; ``\p{...}`` a general category. A pattern outside the grammar raises
``InvalidPatternError``, with the code-point offset where it leaves it.

A few patterns of the grammar have no translation that ``re`` can match: a lookbehind whose
alternatives differ in length, a property of scripts or a binary property other than ``Any``,
``ASCII`` and ``Assigned``, a group name used twice, a count beyond what ``re`` repeats. They raise
``UnsupportedPatternError``, which says nothing of the pattern: this engine cannot decide it. Two
meanings are not reproduced: the captures of a group inside a repeated group are not cleared at each
repetition, and a lookbehind is matched left to right; they change what a backreference matches in
such patterns only.
"""

import re
import unicodedata
from dataclasses import dataclass, field
from decimal import Decimal
from functools import cache

type Intervals = tuple[tuple[int, int], ...]
"""A set of code points: ranges of first and last code point, sorted, apart and not adjacent."""

MAX_CODE_POINT = 0x10FFFF
_SYNTAX = frozenset("^$\\.*+?()[]{}|")
_CONTROL = {"f": 0x0C, "n": 0x0A, "r": 0x0D, "t": 0x09, "v": 0x0B}
_LINE_TERMINATORS: Intervals = ((0x0A, 0x0A), (0x0D, 0x0D), (0x2028, 0x2029))
_DIGITS: Intervals = ((0x30, 0x39),)
_WORD: Intervals = ((0x30, 0x39), (0x41, 0x5A), (0x5F, 0x5F), (0x61, 0x7A))
_SPACE: Intervals = (
    (0x09, 0x0D),
    (0x20, 0x20),
    (0xA0, 0xA0),
    (0x1680, 0x1680),
    (0x2000, 0x200A),
    (0x2028, 0x2029),
    (0x202F, 0x202F),
    (0x205F, 0x205F),
    (0x3000, 0x3000),
    (0xFEFF, 0xFEFF),
)
_CATEGORY_GROUPS = {
    "C": ("Cc", "Cf", "Cn", "Co", "Cs"),
    "L": ("Lu", "Ll", "Lt", "Lm", "Lo"),
    "LC": ("Lu", "Ll", "Lt"),
    "M": ("Mn", "Mc", "Me"),
    "N": ("Nd", "Nl", "No"),
    "P": ("Pc", "Pd", "Ps", "Pe", "Pi", "Pf", "Po"),
    "S": ("Sm", "Sc", "Sk", "So"),
    "Z": ("Zs", "Zl", "Zp"),
}
_CATEGORY_NAMES = {
    "Other": "C",
    "Control": "Cc",
    "cntrl": "Cc",
    "Format": "Cf",
    "Unassigned": "Cn",
    "Private_Use": "Co",
    "Surrogate": "Cs",
    "Letter": "L",
    "Cased_Letter": "LC",
    "Lowercase_Letter": "Ll",
    "Modifier_Letter": "Lm",
    "Other_Letter": "Lo",
    "Titlecase_Letter": "Lt",
    "Uppercase_Letter": "Lu",
    "Mark": "M",
    "Combining_Mark": "M",
    "Spacing_Mark": "Mc",
    "Enclosing_Mark": "Me",
    "Nonspacing_Mark": "Mn",
    "Number": "N",
    "Decimal_Number": "Nd",
    "digit": "Nd",
    "Letter_Number": "Nl",
    "Other_Number": "No",
    "Punctuation": "P",
    "punct": "P",
    "Connector_Punctuation": "Pc",
    "Dash_Punctuation": "Pd",
    "Close_Punctuation": "Pe",
    "Final_Punctuation": "Pf",
    "Initial_Punctuation": "Pi",
    "Other_Punctuation": "Po",
    "Open_Punctuation": "Ps",
    "Symbol": "S",
    "Currency_Symbol": "Sc",
    "Modifier_Symbol": "Sk",
    "Math_Symbol": "Sm",
    "Other_Symbol": "So",
    "Separator": "Z",
    "Line_Separator": "Zl",
    "Paragraph_Separator": "Zp",
    "Space_Separator": "Zs",
}
_BINARY = frozenset(
    [
        "ASCII_Hex_Digit",
        "AHex",
        "Alphabetic",
        "Alpha",
        "Bidi_Control",
        "Bidi_C",
        "Bidi_Mirrored",
        "Bidi_M",
        "Case_Ignorable",
        "CI",
        "Cased",
        "Changes_When_Casefolded",
        "CWCF",
        "Changes_When_Casemapped",
        "CWCM",
        "Changes_When_Lowercased",
        "CWL",
        "Changes_When_NFKC_Casefolded",
        "CWKCF",
        "Changes_When_Titlecased",
        "CWT",
        "Changes_When_Uppercased",
        "CWU",
        "Dash",
        "Default_Ignorable_Code_Point",
        "DI",
        "Deprecated",
        "Dep",
        "Diacritic",
        "Dia",
        "Emoji",
        "Emoji_Component",
        "EComp",
        "Emoji_Modifier",
        "EMod",
        "Emoji_Modifier_Base",
        "EBase",
        "Emoji_Presentation",
        "EPres",
        "Extended_Pictographic",
        "ExtPict",
        "Extender",
        "Ext",
        "Grapheme_Base",
        "Gr_Base",
        "Grapheme_Extend",
        "Gr_Ext",
        "Hex_Digit",
        "Hex",
        "IDS_Binary_Operator",
        "IDSB",
        "IDS_Trinary_Operator",
        "IDST",
        "ID_Continue",
        "IDC",
        "ID_Start",
        "IDS",
        "Ideographic",
        "Ideo",
        "Join_Control",
        "Join_C",
        "Logical_Order_Exception",
        "LOE",
        "Lowercase",
        "Lower",
        "Math",
        "Noncharacter_Code_Point",
        "NChar",
        "Pattern_Syntax",
        "Pat_Syn",
        "Pattern_White_Space",
        "Pat_WS",
        "Quotation_Mark",
        "QMark",
        "Radical",
        "Regional_Indicator",
        "RI",
        "Sentence_Terminal",
        "STerm",
        "Soft_Dotted",
        "SD",
        "Terminal_Punctuation",
        "Term",
        "Unified_Ideograph",
        "UIdeo",
        "Uppercase",
        "Upper",
        "Variation_Selector",
        "VS",
        "White_Space",
        "space",
        "XID_Continue",
        "XIDC",
        "XID_Start",
        "XIDS",
    ]
)
"""The binary properties of ECMA-262 that this engine cannot decide: valid, and unsupported."""
_SCRIPTS = frozenset({"Script", "sc", "Script_Extensions", "scx"})
_GENERAL = frozenset({"General_Category", "gc"})
_MAX_REPEAT = 4_294_967_294
"""The largest count ``re`` repeats an item."""


class InvalidPatternError(ValueError):
    """A pattern that is not a regular expression of ECMA-262 read with the flag ``u``."""

    def __init__(self, reason: str, position: int) -> None:
        """Say why, and at which code-point offset."""
        super().__init__(f"{reason} at {position}")
        self.reason = reason
        self.position = position


class UnsupportedPatternError(ValueError):
    """A valid pattern that this engine cannot match as ECMA-262 does."""


def _union(*sets: Intervals) -> Intervals:
    merged: list[tuple[int, int]] = []
    for low, high in sorted(item for ranges in sets for item in ranges):
        if merged and low <= merged[-1][1] + 1:
            merged[-1] = (merged[-1][0], max(merged[-1][1], high))
        else:
            merged.append((low, high))
    return tuple(merged)


def _complement(ranges: Intervals) -> Intervals:
    found: list[tuple[int, int]] = []
    following = 0
    for low, high in ranges:
        if low > following:
            found.append((following, low - 1))
        following = high + 1
    if following <= MAX_CODE_POINT:
        found.append((following, MAX_CODE_POINT))
    return tuple(found)


@cache
def _categories() -> dict[str, Intervals]:
    """Return the code points of each general category, by its short name."""
    found: dict[str, list[tuple[int, int]]] = {}
    for code_point in range(MAX_CODE_POINT + 1):
        ranges = found.setdefault(unicodedata.category(chr(code_point)), [])
        if ranges and ranges[-1][1] == code_point - 1:
            ranges[-1] = (ranges[-1][0], code_point)
        else:
            ranges.append((code_point, code_point))
    return {name: tuple(ranges) for name, ranges in found.items()}


def _category(name: str) -> Intervals | None:
    short = _CATEGORY_NAMES.get(name, name)
    table = _categories()
    if short not in _CATEGORY_GROUPS and short not in table:
        return None
    return _union(*(table[member] for member in _CATEGORY_GROUPS.get(short, (short,))))


def _property(text: str, position: int) -> Intervals:
    r"""Return the code points of the property ``text`` of ``\p{text}``."""
    name, equals, value = text.partition("=")
    if equals:
        if name in _SCRIPTS:
            raise UnsupportedPatternError(f"the property {text} of scripts is not supported")
        found = _category(value) if name in _GENERAL else None
    elif name == "Any":
        found = ((0, MAX_CODE_POINT),)
    elif name == "ASCII":
        found = ((0, 0x7F),)
    elif name == "Assigned":
        found = _complement(_categories()["Cn"])
    elif name in _BINARY:
        raise UnsupportedPatternError(f"the binary property {name} is not supported")
    else:
        found = _category(name)
    if found is None:
        raise InvalidPatternError(f"no property {text}", position)
    return found


def _number(digits: str) -> int:
    """Return the number of a text of decimal digits, of any length."""
    # A Decimal is read from a text of any length; an int is not, past the limit of Python.
    return int(Decimal(digits))


def _identifier(char: str, *, first: bool) -> bool:
    """Whether ``char`` can stand in a group name, at its start when ``first``."""
    if char == "$":
        return True
    if first:
        return char.isidentifier()
    continued = ("a" + char).isidentifier()  # pragma: no mutate - any start of one does
    return continued or char in ("\u200c", "\u200d")


def _single(ranges: Intervals) -> int | None:
    """Return the one code point of ``ranges``, ``None`` when it has another number of them."""
    if len(ranges) != 1:
        return None
    low, high = ranges[0]
    return low if low == high else None  # pragma: no mutate - low is high when it is returned


def _render(ranges: Intervals) -> str:
    """Return a class of ``re`` that matches exactly the code points of ``ranges``."""
    if not ranges:
        return "(?!)"
    items = [
        f"\\U{low:08x}" if low == high else f"\\U{low:08x}-\\U{high:08x}" for low, high in ranges
    ]
    return "[" + "".join(items) + "]"


@dataclass
class _Parser:
    pattern: str
    at: int = 0
    groups: int = 0
    names: dict[str, int] = field(default_factory=dict[str, int])
    closed: set[int] = field(default_factory=set[int])
    """The groups closed before the place being read."""
    references: list[tuple[int | str, int, frozenset[int]]] = field(
        default_factory=list[tuple[int | str, int, frozenset[int]]]
    )
    """Each backreference: the group it names, where it is, and the groups closed before it."""
    # Every loop of the parser looks ahead before it goes on, and no correct parse looks ahead
    # more than a few times for each character: a parser that stops making progress (a defect)
    # is stopped here instead of running for ever.
    looks: int = 0  # pragma: no mutate - see above: no correct parse reaches the budget

    def fail(self, reason: str, position: int | None = None) -> InvalidPatternError:
        return InvalidPatternError(reason, self.at if position is None else position)

    def peek(self, offset: int = 0) -> str:
        self.looks += 1  # pragma: no mutate - see the budget above
        if self.looks > 16 * len(self.pattern) + 64:  # pragma: no mutate - see the budget above
            raise RuntimeError("the parser of patterns makes no progress")
        index = self.at + offset
        return self.pattern[index] if index < len(self.pattern) else ""

    def take(self, expected: str) -> bool:
        if self.pattern.startswith(expected, self.at):
            self.at += len(expected)
            return True
        return False

    def need(self, expected: str) -> None:
        if not self.take(expected):
            raise self.fail(f"'{expected}' is expected")

    def disjunction(self) -> str:
        alternatives = [self.alternative()]
        while self.take("|"):
            alternatives.append(self.alternative())
        return "|".join(alternatives)

    def alternative(self) -> str:
        terms: list[str] = []
        while self.peek() not in ("", "|", ")"):
            terms.append(self.term())
        return "".join(terms)

    def term(self) -> str:
        start = self.at
        char = self.peek()
        if char == "^":
            self.at += 1
            return self.unquantified(r"\A", start)
        if char == "$":
            self.at += 1
            return self.unquantified(r"\Z", start)
        if self.take(r"\b"):
            return self.unquantified(r"\b", start)
        if self.take(r"\B"):
            return self.unquantified(r"\B", start)
        for opening in ("(?=", "(?!", "(?<=", "(?<!"):
            if self.take(opening):
                inner = self.disjunction()
                self.need(")")
                return self.unquantified(f"{opening}{inner})", start)
        return self.quantified(self.atom())

    def unquantified(self, written: str, start: int) -> str:
        if self.peek() in ("*", "+", "?") or self.quantifier_ahead():
            raise self.fail("an assertion cannot be repeated", start)
        return written

    def quantifier_ahead(self) -> bool:
        return re.match(r"\{[0-9]+(,[0-9]*)?\}", self.pattern[self.at :]) is not None

    def quantified(self, atom: str) -> str:
        char = self.peek()
        if char in ("*", "+", "?"):
            self.at += 1
            written = char
        elif char == "{":
            found = re.match(r"\{([0-9]+)(,([0-9]*))?\}", self.pattern[self.at :])
            if found is None:
                raise self.fail("a '{' that is not a quantifier")
            low = _number(found[1])
            high = _number(found[3]) if found[3] else None
            if high is not None and high < low:
                raise self.fail("a quantifier whose maximum is below its minimum")
            if low > _MAX_REPEAT or (high is not None and high > _MAX_REPEAT):
                raise UnsupportedPatternError("a count beyond what this engine repeats")
            self.at += found.end()
            written = found[0]
        else:
            return atom
        if self.take("?"):
            written += "?"
        return f"(?:{atom}){written}"

    def atom(self) -> str:
        start = self.at
        char = self.peek()
        if char == ".":
            self.at += 1
            return _render(_complement(_LINE_TERMINATORS))
        if char == "[":
            return self.character_class()
        if char == "(":
            return self.group()
        if char == "\\":
            self.at += 1
            return self.atom_escape(start)
        if char in _SYNTAX:
            raise self.fail(f"'{char}' cannot stand here")
        self.at += 1
        return _render(((ord(char), ord(char)),))

    def group(self) -> str:
        start = self.at
        self.at += 1
        if self.take("?:"):
            inner = self.disjunction()
            self.need(")")
            return f"(?:{inner})"
        if self.take("?<"):
            name = self.group_name(start)
            if name in self.names:
                raise UnsupportedPatternError(f"the group name {name} is used twice")
            self.groups += 1
            self.names[name] = self.groups
        elif re.match(r"\?[ims]*(-[ims]*)?:", self.pattern[self.at :]):
            raise UnsupportedPatternError("a group with modifiers of flags is not supported")
        elif self.peek() == "?":
            raise self.fail("an unknown kind of group")
        else:
            self.groups += 1
        number = self.groups
        inner = self.disjunction()
        self.need(")")
        self.closed.add(number)
        return f"({inner})"

    def group_name(self, start: int) -> str:
        name = ""
        while not self.take(">"):
            place = self.at
            char = self.peek()
            if char == "\\":
                escape = self.at
                self.at += 1
                if not self.take("u"):
                    raise self.fail("only a Unicode escape can stand in a group name", escape)
                char = chr(self.unicode_escape())
            elif char == "":
                raise self.fail("a group name is not closed", start)
            else:
                self.at += 1
            if not _identifier(char, first=not name):
                raise self.fail("a group name is not an identifier", place)
            name += char
        if not name:
            raise self.fail("a group name is empty")
        return name

    def atom_escape(self, start: int) -> str:
        char = self.peek()
        if "1" <= char <= "9":
            digits = ""
            while "0" <= self.peek() <= "9":
                digits += self.peek()
                self.at += 1
            number = _number(digits)
            return self.reference(number, start)
        if self.take("k"):
            if not self.take("<"):
                raise self.fail("'\\k' is not followed by a group name", start)
            return self.reference(self.group_name(start), start)
        found = self.class_escape(start)
        if isinstance(found, str):
            raise self.fail(f"the escape '\\{found}' is not one of ECMA-262", start)
        return _render(found)

    def class_escape(self, start: int, *, in_class: bool = False) -> Intervals | str:
        """Return the code points of an escape after its backslash, or the letter it lacks."""
        char = self.peek()
        self.at += 1
        if char in ("d", "D", "w", "W", "s", "S"):
            ranges = {"d": _DIGITS, "w": _WORD, "s": _SPACE}[char.lower()]
            return ranges if char.islower() else _complement(ranges)
        if char in ("p", "P"):
            found = re.match(r"\{([A-Za-z_]+(=[A-Za-z0-9_]+)?)\}", self.pattern[self.at :])
            if found is None:
                raise self.fail("a property escape is not '{name}' or '{name=value}'", start)
            self.at += found.end()
            ranges = _property(found[1], start)
            return ranges if char == "p" else _complement(ranges)
        code_point = self.character_escape(char, start, in_class=in_class)
        if code_point is None:
            return char
        return ((code_point, code_point),)

    def character_escape(self, char: str, start: int, *, in_class: bool) -> int | None:
        """Return the code point of a character escape after its backslash; ``None`` for none."""
        if char in _CONTROL:
            return _CONTROL[char]
        if char in ("c", "0", "x", "u"):
            return self.numbered_escape(char, start)
        if char in _SYNTAX or char == "/" or (in_class and char == "-"):
            return ord(char)
        if in_class and char == "b":
            return 0x08
        return None

    def numbered_escape(self, char: str, start: int) -> int:
        r"""Return the code point of ``\c``, ``\0``, ``\x`` or ``\u`` after its letter."""
        if char == "c":
            letter = self.peek()
            if not ("a" <= letter <= "z" or "A" <= letter <= "Z"):
                raise self.fail("'\\c' is not followed by a letter", start)
            self.at += 1
            return ord(letter) % 32
        if char == "0":
            if "0" <= self.peek() <= "9":
                raise self.fail("an octal escape", start)
            return 0
        if char == "x":
            found = re.match(r"[0-9A-Fa-f]{2}", self.pattern[self.at :])
            if found is None:
                raise self.fail("'\\x' needs two hexadecimal digits", start)
            self.at += 2
            return int(found[0], 16)
        return self.unicode_escape()

    def unicode_escape(self) -> int:
        r"""Return the code point of ``\u`` after its ``u``: four digits, a pair or ``{...}``."""
        start = self.at - 2
        braced = re.match(r"\{([0-9A-Fa-f]+)\}", self.pattern[self.at :])
        if braced is not None:
            value = int(braced[1], 16)
            if value > MAX_CODE_POINT:
                raise self.fail("a code point beyond U+10FFFF", start)
            self.at += braced.end()
            return value
        found = re.match(r"[0-9A-Fa-f]{4}", self.pattern[self.at :])
        if found is None:
            raise self.fail("'\\u' needs four hexadecimal digits or a code point in braces", start)
        self.at += 4
        value = int(found[0], 16)
        trail = re.match(r"\\u([Dd][C-Fc-f][0-9A-Fa-f]{2})", self.pattern[self.at :])
        if 0xD800 <= value <= 0xDBFF and trail is not None:
            self.at += 6
            return 0x10000 + ((value - 0xD800) << 10) + int(trail[1], 16) - 0xDC00
        return value

    def character_class(self) -> str:
        self.at += 1
        negated = self.take("^")
        ranges: list[Intervals] = []
        while not self.take("]"):
            if self.peek() == "":
                raise self.fail("a class is not closed")
            first_at = self.at
            first = self.class_atom()
            if self.peek() == "-" and self.peek(1) not in ("]", ""):
                self.at += 1
                last = self.class_atom()
                low, high = _single(first), _single(last)
                if low is None or high is None:
                    raise self.fail("a range of a class escape", first_at)
                if high < low:
                    raise self.fail("a range out of order", first_at)
                ranges.append(((low, high),))
            else:
                ranges.append(first)
        found = _union(*ranges)
        return _render(_complement(found) if negated else found)

    def class_atom(self) -> Intervals:
        start = self.at
        char = self.peek()
        self.at += 1
        if char != "\\":
            return ((ord(char), ord(char)),)
        found = self.class_escape(start, in_class=True)
        if isinstance(found, str):
            raise self.fail(f"the escape '\\{found}' is not one of ECMA-262 in a class", start)
        return found

    def reference(self, group: int | str, start: int) -> str:
        """Return the place of a backreference, written once every group is known."""
        self.references.append((group, start, frozenset(self.closed)))
        return f"\0{len(self.references) - 1}\0"

    def pattern_text(self) -> str:
        written = self.disjunction()
        if self.at < len(self.pattern):
            raise self.fail(f"'{self.peek()}' closes no group")
        for index, (group, position, closed) in enumerate(self.references):
            if isinstance(group, str):
                if group not in self.names:
                    raise self.fail(f"no group is named {group}", position)
                number = self.names[group]
            elif group > self.groups:
                raise self.fail(f"no group {Decimal(group)}", position)
            else:
                number = group
            # A group that is not closed before the reference, one after it or one around it, has
            # captured nothing when the reference is matched: the reference matches the empty
            # string, as it does in ECMA-262.
            text = f"(?({number})(?:\\{number})|)" if number in closed else "(?:)"
            written = written.replace(f"\0{index}\0", text)
        return written


def translate(pattern: str) -> str:
    """Return the pattern ``re.search`` matches with as ``pattern`` matches in ECMA-262 with ``u``.

    The pattern carries its flag (``(?a)``, ASCII word boundaries), so that it needs no other.
    ``InvalidPatternError`` when ``pattern`` is not one of ECMA-262; ``UnsupportedPatternError``
    when this engine cannot match it.
    """
    written = "(?a)" + _Parser(pattern).pattern_text()
    try:
        re.compile(written)
    except re.error as problem:
        raise UnsupportedPatternError(f"the pattern cannot be matched here: {problem}") from None
    return written
