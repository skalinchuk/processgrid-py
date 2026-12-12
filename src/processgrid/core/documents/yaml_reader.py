"""Reading a YAML document by the YAML 1.2 core schema, as the specification requires.

PyYAML is used only to split the text into events: its own resolver and constructor, which follow
YAML 1.1, are never used. The events are composed here into JSON data; every plain scalar is
resolved by the core schema (``scalars``), and every rule of the specification's "Reading a
manifest" is applied: one document, no duplicate key, string keys only, core tags only, no
infinity or not-a-number, no recursive alias, explicit tags with the form of their type.

The parser of libyaml (the C loader) is used where PyYAML was built with it, the pure parser
otherwise; both give the same data and the same diagnostics.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Protocol

import yaml
from yaml.error import Mark
from yaml.events import (
    AliasEvent,
    DocumentStartEvent,
    Event,
    MappingEndEvent,
    MappingStartEvent,
    ScalarEvent,
    SequenceEndEvent,
    SequenceStartEvent,
)
from yaml.parser import Parser
from yaml.reader import Reader
from yaml.scanner import Scanner, ScannerError
from yaml.tokens import ScalarToken, Token

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import Diagnostic, Fix, child, error
from processgrid.core.documents import scalars
from processgrid.core.documents.result import (
    DUPLICATE_KEY,
    MAX_DEPTH,
    NOT_JSON_DATA,
    NOT_ONE_DOCUMENT,
    Parsed,
    Reading,
    Unreadable,
)
from processgrid.core.documents.text import decode, lone_surrogate


class _Events(Protocol):
    def check_event(self) -> bool: ...

    def get_event(self) -> Event | None: ...


class _CEvents(_Events, Protocol):
    def check_token(self) -> bool: ...

    def get_token(self) -> Token | None: ...

    def dispose(self) -> None: ...


def _c_parser() -> Callable[[str], _CEvents] | None:
    try:
        from yaml._yaml import CParser  # noqa: PLC0415 - present only where libyaml was built
    except ImportError:  # pragma: no cover - PyYAML built without libyaml
        return None
    return CParser


_C_PARSER = _c_parser()

C_LOADER_AVAILABLE = _C_PARSER is not None
"""Whether the parser of libyaml is available; it is used by default when it is."""


class _ScannerState(Protocol):
    """The part of the pure scanner's state that the overridden scanning reads, typed."""

    buffer: str
    pointer: int
    index: int
    column: int
    indent: int
    flow_level: int
    allow_simple_key: bool

    def peek(self, index: int = 0) -> str: ...

    def get_mark(self) -> Mark: ...

    def forward(self, length: int = 1) -> None: ...

    def scan_line_break(self) -> str: ...


class _PureParser(Reader, Scanner, Parser):
    """The pure parser of PyYAML, made to read the same documents as the parser of libyaml.

    YAML 1.2 allows a tab between tokens of a line, though never as indentation. The pure scanner
    of PyYAML refuses it everywhere; this one skips it where the scanner of libyaml does, inside a
    flow collection, wherever a simple key cannot begin and in the header of a block scalar. A
    ``?`` inside a plain scalar of a flow collection is part of the scalar, as in YAML 1.2 and
    libyaml, not the end of it as in YAML 1.1. And like libyaml it refuses a document whose block
    and flow levels together are nested more than ``MAX_DEPTH`` deep.

    The text is scanned with regular expressions over the reader's buffer, which holds the whole
    text followed by a NUL character; every loop is bounded by the length of the text.
    """

    def __init__(self, text: str) -> None:
        Reader.__init__(self, text)
        Scanner.__init__(self)
        Parser.__init__(self)

    def scan_to_next_token(self) -> None:
        """Skip separation, comments and line breaks before the next token."""
        _skip_to_next_token(self)

    def scan_plain(self) -> ScalarToken:
        """Scan a plain scalar by YAML 1.2, where ``?`` ends no plain scalar."""
        return _plain(self)

    def scan_block_scalar_indicators(self, start_mark: Mark) -> tuple[bool | None, int | None]:
        """Scan the indicators of a block scalar header; separation after them may be a tab."""
        return _block_indicators(self)

    def scan_block_scalar_ignored_line(self, start_mark: Mark) -> None:
        """Skip the rest of a block scalar header: separation, a comment and the line break."""
        _block_header_end(self)

    def scan_flow_scalar_non_spaces(self, double: bool, start_mark: Mark) -> list[str]:
        """Scan text of a quoted scalar, refusing an escape beyond U+10FFFF as libyaml does."""
        try:
            # The stubs of PyYAML leave the method untyped; it returns the chunks of the text.
            chunks: list[str] = Scanner.scan_flow_scalar_non_spaces(  # pyright: ignore[reportUnknownMemberType]
                self,
                double,
                # The mark only gives the context of the scanner's own errors, never in a message.
                start_mark,  # pragma: no mutate
            )
        except ValueError:
            # chr() of the code of an escape beyond U+10FFFF; the scanner stands at its digits.
            raise _error(_INVALID_ESCAPE, self) from None
        return chunks

    def add_indent(self, column: int) -> bool:
        """Open a block level at ``column``, refusing one beyond the nesting libyaml allows."""
        # The stubs of PyYAML leave the parameter of add_indent untyped; it is the column, an int.
        added = Scanner.add_indent(self, column)  # pyright: ignore[reportUnknownMemberType]
        # A block level opens only outside flow collections: the flow level is 0 here.
        if added and len(self.indents) >= MAX_DEPTH:
            raise _error(_TOO_DEEP, self)
        return added

    def fetch_flow_collection_start(self, TokenClass: type[Token]) -> None:  # noqa: N803 - PyYAML's name
        """Open a flow level, refusing one beyond the nesting libyaml allows."""
        if len(self.indents) + self.flow_level >= MAX_DEPTH:
            raise _error(_TOO_DEEP, self)
        # The stubs of PyYAML leave the parameter untyped; it is the class of the start token.
        Scanner.fetch_flow_collection_start(self, TokenClass)  # pyright: ignore[reportUnknownMemberType]


_TOO_DEEP = "exceeded maximum nesting depth"
_INVALID_ESCAPE = "found invalid Unicode character escape code"
_BREAKS = "\r\n\x85\u2028\u2029"
_LINE_END = "\0" + _BREAKS
_BLANK_OR_END = " \t" + _LINE_END
_SPACES = re.compile(" *")
_BLANKS = re.compile("[ \t]*")
_COMMENT = re.compile(f"#[^{_LINE_END}]*")
_DOCUMENT_MARKER = re.compile(f"(---|\\.\\.\\.)[{_BLANK_OR_END}]")
# A word of a plain scalar: up to white space, or a ':' that white space follows; in a flow
# collection also up to a flow indicator, or a ':' that one follows. It never begins with '#'.
_FLOW_INDICATORS = ",\\[\\]{}"
_BLOCK_WORD = re.compile(f"(?!#)([^:{_BLANK_OR_END}]|:(?![{_BLANK_OR_END}]))+")
_FLOW_WORD = re.compile(
    f"(?!#)([^:{_FLOW_INDICATORS}{_BLANK_OR_END}]|:(?![{_FLOW_INDICATORS}{_BLANK_OR_END}]))+"
)
_INDICATORS = re.compile("[+-][1-9]?|[1-9][+-]?")


def _error(problem: str, state: _ScannerState) -> ScannerError:
    """Return the error ``problem`` at the current place of the scanner."""
    return ScannerError(None, None, problem, state.get_mark())


def _match(pattern: re.Pattern[str], state: _ScannerState) -> str:
    """Return the text that ``pattern`` matches at the current place of the scanner, if any."""
    found = pattern.match(state.buffer, state.pointer)
    return found.group() if found else ""


def _skip(pattern: re.Pattern[str], state: _ScannerState) -> str:
    """Move past the text that ``pattern`` matches at the current place; return it."""
    text = _match(pattern, state)
    state.forward(len(text))
    return text


def _skip_to_next_token(state: _ScannerState) -> None:
    if state.index == 0 and state.peek() == "\ufeff":
        state.forward()
    # Each round but the last moves past a line break.
    for _ in range(len(state.buffer)):  # pragma: no branch - a round returns first
        tabs_separate = state.flow_level > 0 or not state.allow_simple_key
        _skip(_BLANKS if tabs_separate else _SPACES, state)
        _skip(_COMMENT, state)
        if not state.scan_line_break():
            return
        if not state.flow_level:
            state.allow_simple_key = True


def _at_document_marker(state: _ScannerState) -> bool:
    return _match(_DOCUMENT_MARKER, state) != ""


def _plain_spaces(state: _ScannerState, indent: int) -> list[str] | None:
    """Return the white space and line folding between two parts of a plain scalar.

    ``None`` ends the scalar at a document marker. A tab is white space here, as in libyaml,
    except in the indentation of a continuation line.
    """
    whitespaces = _skip(_BLANKS, state)
    if state.peek() not in _BREAKS:
        return [whitespaces]
    # Every line break reads as a newline: the breaks of YAML 1.1 are hidden (_hide_breaks).
    state.scan_line_break()
    state.allow_simple_key = True
    breaks: list[str] = []
    # Each round but the last moves past a line break.
    for _ in range(len(state.buffer)):  # pragma: no branch - a round ends it first
        if _at_document_marker(state):
            return None
        _skip(_SPACES, state)
        if state.peek() == "\t" and state.column < indent:
            raise _error("found a tab character that violates indentation", state)
        _skip(_BLANKS, state)
        if state.peek() not in _BREAKS:
            break
        breaks.append(state.scan_line_break())
    # Folding: one line break is a space, and the first of several is dropped.
    return breaks or [" "]


def _plain(state: _ScannerState) -> ScalarToken:
    """Scan a plain scalar: the words and the white space and line folding between them."""
    chunks: list[str] = []
    start_mark = state.get_mark()
    end_mark = start_mark  # pragma: no mutate - the end mark of a token is in no diagnostic
    indent = state.indent + 1
    word_pattern = _FLOW_WORD if state.flow_level else _BLOCK_WORD
    word = _match(word_pattern, state)
    if not word:  # pragma: no cover - the scanner scans a plain scalar only where one begins
        raise _error("expected a plain scalar", state)  # pragma: no mutate - as above
    spaces: list[str] = []
    # Each round moves past a word.
    for _ in range(len(state.buffer)):  # pragma: no branch - a round ends it first
        # No simple key begins after a word on its line ("None" reads as False alike; "True" is
        # refused by the tests of the messages of the pure parser).
        state.allow_simple_key = False  # pragma: no mutate
        chunks.extend(spaces)
        chunks.append(word)
        state.forward(len(word))
        end_mark = state.get_mark()  # pragma: no mutate - as above
        found = _plain_spaces(state, indent)
        # A document marker (None) ends the scalar, as does a line that is not indented enough.
        if found is None or (not state.flow_level and state.column < indent):
            break
        spaces = found
        word = _match(word_pattern, state)
        if not word:
            break
    return ScalarToken(
        "".join(chunks),
        True,  # pragma: no mutate - "plain" only makes a tag implicit, which composing ignores
        start_mark,
        end_mark,  # pragma: no mutate - the end mark of a token is in no diagnostic
    )


def _block_indicators(state: _ScannerState) -> tuple[bool | None, int | None]:
    """Return the chomping and the indentation indicator of a block scalar header."""
    indicators = _skip(_INDICATORS, state)
    if state.peek() not in _BLANK_OR_END:
        raise _error(
            f"expected chomping or indentation indicators, but found {state.peek()!r}", state
        )
    chomping = True if "+" in indicators else (False if "-" in indicators else None)
    increment = next((int(character) for character in indicators if character.isdigit()), None)
    return chomping, increment


def _block_header_end(state: _ScannerState) -> None:
    """Skip separation, a comment after it, and the line break that end a block scalar header."""
    _skip(_BLANKS, state)
    _skip(_COMMENT, state)
    if state.peek() not in _LINE_END:
        raise _error(f"expected a comment or a line break, but found {state.peek()!r}", state)
    state.scan_line_break()


def _events(text: str, *, pure: bool) -> list[Event]:
    """Return every event of ``text``; raises ``yaml.YAMLError`` when it is not YAML."""
    if pure or _C_PARSER is None:
        return _drain(_PureParser(text))
    c_parser = _C_PARSER(text)
    try:
        events = _drain(c_parser)
    except yaml.MarkedYAMLError as problem:
        if problem.problem not in _READ_BY_THE_PURE_PARSER:
            raise
        # libyaml refuses a tab that follows the detected indentation of a block scalar, which
        # YAML 1.2 reads as content, and the escape of a surrogate, which is half of a pair in
        # JSON; the pure parser reads the first as YAML 1.2 does and yields the surrogates.
        return _drain(_PureParser(text))
    finally:
        c_parser.dispose()
    if any(isinstance(event, ScalarEvent) and event.style in ("|", ">") for event in events):
        _check_block_headers(text, _C_PARSER)
    return events


_READ_BY_THE_PURE_PARSER = (
    "found a tab character where an indentation space is expected",
    _INVALID_ESCAPE,
)


_HEADER_WITH_COMMENT = re.compile("[|>][-+1-9]*#")


def _check_block_headers(text: str, parser_class: Callable[[str], _CEvents]) -> None:
    """Refuse a block scalar header with a comment that no white space separates from it.

    libyaml accepts ``|#c``; YAML 1.2 requires separation before a comment, as the pure scanner.
    """
    offset = 1 if text.startswith("\ufeff") else 0  # libyaml does not count the byte order mark
    parser = parser_class(text)
    try:
        token = parser.get_token()
        while token is not None:
            where = token.start_mark.index + offset
            if isinstance(token, ScalarToken) and _HEADER_WITH_COMMENT.match(text, where):
                problem = "expected chomping or indentation indicators, but found '#'"
                raise ScannerError(None, None, problem, token.start_mark)
            token = parser.get_token()
    finally:
        parser.dispose()


def _drain(parser: _Events) -> list[Event]:
    events: list[Event] = []
    event = parser.get_event()
    while event is not None:
        events.append(event)
        event = parser.get_event()
    return events


# A problem that libyaml words differently from the pure parser, in the words of the latter.
_SAME_PROBLEM = {
    "mapping values are not allowed in this context": "mapping values are not allowed here",
}
_LINE_BREAK = re.compile("\r\n|\r|\n")


def _not_well_formed(problem: yaml.YAMLError, text: str, source: str | None) -> Unreadable:
    """Return the diagnostic of ``text``, which is not well-formed YAML.

    When the line on which the parser reports the error holds ``${``, the diagnostic carries the
    fix the specification gives such a line: quote the string that holds the expression.
    """
    if not isinstance(problem, yaml.MarkedYAMLError) or problem.problem_mark is None:
        return _not_one_document(f"it is not well-formed YAML: {problem}", source)
    mark = problem.problem_mark
    words = _SAME_PROBLEM.get(str(problem.problem), problem.problem)
    where = f"(line {mark.line + 1}, column {mark.column + 1})"
    fix = None
    # The parsers count the line breaks of YAML 1.2 only: the others are hidden (_hide_breaks).
    # libyaml may report an error at the end of the text, on a line after the last.
    lines = _LINE_BREAK.split(text)
    if mark.line < len(lines) and "${" in lines[mark.line]:
        fix = Fix(
            f"Quote the string that holds the expression on line {mark.line + 1}: "
            "write it between double quotes."
        )
    return _not_one_document(f"it is not well-formed YAML: {words} {where}", source, fix)


@dataclass
class _Sequence:
    """A sequence being composed.

    A ``detached`` collection has no place in the data of the document: it is a key, or the value
    of a refused key. Every mistake inside it is reported at ``pointer``, the mapping it is in.
    """

    pointer: str
    anchor: str | None
    detached: bool
    items: list[JsonValue] = field(default_factory=list[JsonValue])

    def next_pointer(self) -> str:
        """Return the pointer of the item that comes next."""
        return self.pointer if self.detached else child(self.pointer, len(self.items))


@dataclass
class _Mapping:
    """A mapping being composed: the members so far and the key waiting for its value.

    ``key`` is the key of the member whose value comes next, or ``None`` when a key comes next
    or the waiting key was refused (``refused``): the value of a refused key is composed, so that
    every mistake in it is found, but not kept.
    """

    pointer: str
    anchor: str | None
    detached: bool
    members: JsonObject = field(default_factory=dict[str, JsonValue])
    key: str | None = None
    waiting: bool = False

    def next_pointer(self) -> str:
        """Return the pointer of the node that comes next; a key is reported at the mapping."""
        return self.pointer if self.detached or self.key is None else child(self.pointer, self.key)


class _Composer:
    """Composes the events of one document into JSON data, collecting diagnostics."""

    def __init__(self, source: str | None, restore: dict[int, str]) -> None:
        self.source = source
        self.restore = restore
        """The translation from the stand-ins of ``_hide_breaks`` back to the characters."""
        self.diagnostics: list[Diagnostic] = []
        self.anchors: dict[str, JsonValue | _Sequence | _Mapping] = {}
        """The node each anchor names now: a collection still being composed, or its value."""
        self.stack: list[_Sequence | _Mapping] = []
        self.result: JsonValue = None  # pragma: no mutate - every document has a root node

    def refuse(self, code: str, pointer: str, message: str) -> None:
        self.diagnostics.append(error(code, pointer, message, source=self.source))

    def not_json(self, pointer: str, reason: str) -> None:
        self.refuse(NOT_JSON_DATA, pointer, f"The value is not JSON data: {reason}.")

    def pointer(self) -> str:
        return self.stack[-1].next_pointer() if self.stack else ""

    def detached(self) -> bool:
        """Whether the node that comes next has no place in the data of the document."""
        if not self.stack:
            return False
        parent = self.stack[-1]
        return parent.detached or (isinstance(parent, _Mapping) and parent.key is None)

    def compose(self, events: list[Event]) -> JsonValue:
        for event in events:
            if isinstance(event, ScalarEvent):
                self.scalar(event)
            elif isinstance(event, AliasEvent):
                self.alias(event)
            elif isinstance(event, MappingStartEvent):
                self.start(
                    event, _Mapping(self.pointer(), event.anchor, self.detached()), scalars.MAP
                )
            elif isinstance(event, SequenceStartEvent):
                self.start(
                    event, _Sequence(self.pointer(), event.anchor, self.detached()), scalars.SEQ
                )
            elif isinstance(event, MappingEndEvent | SequenceEndEvent):
                self.end()
        return self.result

    def scalar(self, event: ScalarEvent) -> None:
        text = event.value.translate(self.restore)
        if event.tag is not None:
            value = scalars.resolve_tagged(text, event.tag)
        elif event.style in (None, ""):
            value = scalars.resolve_plain(text)
        else:
            value = text
        if isinstance(value, scalars.Refused):
            self.not_json(self.pointer(), value.reason)
            value = None
        self.add(event.anchor, value)

    def alias(self, event: AliasEvent) -> None:
        name = str(event.anchor)
        value = self.anchors[name]
        if isinstance(value, _Sequence | _Mapping):
            self.not_json(self.pointer(), f"the alias '*{name}' makes the data recursive")
            value = None
        self.add(None, value)

    def start(
        self,
        event: MappingStartEvent | SequenceStartEvent,
        collection: _Sequence | _Mapping,
        own: str,
    ) -> None:
        refused = scalars.collection_tag_refused(event.tag, own)
        if refused is not None:
            self.not_json(collection.pointer, refused.reason)
        if event.anchor is not None:
            # An alias to the collection while it is being composed makes the data recursive.
            self.anchors[event.anchor] = collection
        self.stack.append(collection)

    def end(self) -> None:
        collection = self.stack.pop()
        value = collection.items if isinstance(collection, _Sequence) else collection.members
        anchor = collection.anchor
        # The anchor names the value now, unless a node inside was given the same anchor since.
        if anchor is not None and self.anchors[anchor] is collection:
            self.anchors[anchor] = value
        self.add(None, value)

    def add(self, anchor: str | None, value: JsonValue) -> None:
        if anchor is not None:
            self.anchors[anchor] = value
        if not self.stack:
            self.result = value
            return
        parent = self.stack[-1]
        if isinstance(parent, _Sequence):
            parent.items.append(value)
        elif not parent.waiting:
            parent.waiting = True
            parent.key = self.key(parent, value)
        else:
            if parent.key is not None:
                parent.members[parent.key] = value
            parent.waiting = False  # pragma: no mutate - "None" reads as False alike
            parent.key = None

    def key(self, mapping: _Mapping, key: JsonValue) -> str | None:
        """Return ``key`` as the key of the next member, or ``None`` when it is refused."""
        if not isinstance(key, str):
            self.not_json(mapping.pointer, "a key of the mapping is not a string")
            return None
        if key in mapping.members:
            self.refuse(DUPLICATE_KEY, mapping.pointer, f"The key '{key}' appears more than once.")
            return None
        return key


def _undefined_alias(events: list[Event]) -> str | None:
    """Return the name of the first alias that no earlier anchor defines, if any."""
    defined: set[str] = set()
    for event in events:
        if isinstance(event, AliasEvent):
            if event.anchor not in defined:
                return str(event.anchor)
        elif (
            isinstance(event, ScalarEvent | MappingStartEvent | SequenceStartEvent)
            and event.anchor is not None
        ):
            defined.add(event.anchor)
    return None


def _paired(value: str) -> str | None:
    r"""Return ``value`` with each pair of surrogates as the character it stands for, if any.

    Only an escape writes a surrogate. A high surrogate followed by a low one, as JSON writes a
    character beyond the basic plane (``"\ud83d\ude00"``), is that character; ``None`` when a
    surrogate is not part of such a pair.
    """
    codec = "utf-16-le"  # pragma: no mutate - codec names are case-insensitive
    try:
        return value.encode(codec, "surrogatepass").decode(codec)
    except UnicodeDecodeError:
        return None


def _refusal(events: list[Event]) -> str | None:
    """Return why the events are not one YAML document of JSON strings, or None when they are.

    A pair of surrogates in a scalar is replaced by the character it stands for.
    """
    documents = sum(isinstance(event, DocumentStartEvent) for event in events)
    if documents != 1:
        return f"it holds {documents} documents"
    for event in events:
        if isinstance(event, ScalarEvent) and lone_surrogate(event.value) is not None:
            paired = _paired(event.value)
            if paired is None:
                return "a string holds a lone surrogate"
            event.value = paired
    undefined = _undefined_alias(events)
    if undefined is not None:
        return f"the alias '*{undefined}' names no anchor before it"
    return None


_YAML_1_1_BREAKS = "\x85\u2028\u2029"
_PRIVATE_USE = range(0xE000, 0xF900)  # pragma: no mutate - any private-use characters serve
# Every escape of a double-quoted scalar that can write a character of _PRIVATE_USE; "\x" writes
# none, and a pair of surrogate escapes writes a character beyond the basic plane.
_WIDE_ESCAPE = re.compile(r"\\(?:u([0-9A-Fa-f]{4})|U([0-9A-Fa-f]{8}))")


def _hide_breaks(text: str) -> tuple[str, dict[int, str]]:
    r"""Return ``text`` with stand-ins for the line breaks of YAML 1.1, and how to restore them.

    YAML 1.2 reads U+0085, U+2028 and U+2029 as ordinary characters; both parsers read them as
    line breaks, as YAML 1.1 does. Each is replaced by a private-use character, which both parsers
    read as an ordinary character, and restored in every scalar. A stand-in is a character that
    nothing in ``text`` can write: ``text`` does not hold it, and no escape in it names it (read
    as if every ``\u`` were an escape, which only leaves out more characters), so that every
    stand-in in a scalar comes from a line break and is restored to it.
    """
    named = {int(match.group(1) or match.group(2), 16) for match in _WIDE_ESCAPE.finditer(text)}
    # Any private-use character that nothing writes serves: where the search starts is free.
    free = (chr(code) for code in _PRIVATE_USE if code not in named and chr(code) not in text)
    stand_ins = {character: next(free) for character in _YAML_1_1_BREAKS if character in text}
    restore = {ord(stand_in): character for character, stand_in in stand_ins.items()}
    hide = {ord(character): stand_in for character, stand_in in stand_ins.items()}
    return text.translate(hide), restore


def read_yaml(
    data: bytes,
    *,
    source: str | None = None,
    # Both parsers give the same data and diagnostics: the default changes no result.
    pure: bool = False,  # pragma: no mutate
) -> Reading:
    """Read ``data`` as one YAML document by the YAML 1.2 core schema.

    ``source`` names the document in the diagnostics. ``pure`` uses the pure parser even where
    the parser of libyaml is available.
    """
    try:
        text, restore = _hide_breaks(decode(data))
    except UnicodeDecodeError as problem:
        return _not_one_document(f"the bytes are not text: {problem.reason}", source)
    try:
        events = _events(text, pure=pure)
    except yaml.YAMLError as problem:
        return _not_well_formed(problem, text, source)
    refusal = _refusal(events)
    if refusal is not None:
        return _not_one_document(refusal, source)
    composer = _Composer(source, restore)
    value = composer.compose(events)
    if composer.diagnostics:
        return Unreadable(tuple(composer.diagnostics))
    return Parsed(value)


def _not_one_document(reason: str, source: str | None, fix: Fix | None = None) -> Unreadable:
    message = f"The file is not one YAML document: {reason}."
    return Unreadable(
        (
            Diagnostic(
                code=NOT_ONE_DOCUMENT,
                severity="error",
                pointer="",
                message=message,
                source=source,
                fix=fix,
            ),
        )
    )
