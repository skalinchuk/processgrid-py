"""Reading a YAML document by the YAML 1.2 core schema, as the specification requires.

PyYAML is used only to split the text into events: its own resolver and constructor, which follow
YAML 1.1, are never used. The events are composed here into JSON data; every plain scalar is
resolved by the core schema (``scalars``), and every rule of the specification's "Reading a
manifest" is applied: one document, no duplicate key, string keys only, core tags only, no
infinity or not-a-number, no recursive alias, explicit tags with the form of their type.

The parser of libyaml (the C loader) is used where PyYAML was built with it, the pure parser
otherwise; both give the same data and the same diagnostics.
"""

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
from processgrid.core.diagnostics import Diagnostic, child, error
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

    index: int
    column: int
    indent: int
    flow_level: int
    allow_simple_key: bool

    def peek(self, index: int = 0) -> str: ...

    def prefix(self, length: int = 1) -> str: ...

    def get_mark(self) -> Mark: ...

    def forward(self, length: int = 1) -> None: ...

    def scan_line_break(self) -> str: ...

    def scan_plain_spaces(self, indent: int, start_mark: Mark) -> list[str] | None: ...


class _PureParser(Reader, Scanner, Parser):
    """The pure parser of PyYAML, made to read the same documents as the parser of libyaml.

    YAML 1.2 allows a tab between tokens of a line, though never as indentation. The pure scanner
    of PyYAML refuses it everywhere; this one skips it where the scanner of libyaml does, inside a
    flow collection, wherever a simple key cannot begin and in the header of a block scalar. A
    ``?`` inside a plain scalar of a flow collection is part of the scalar, as in YAML 1.2 and
    libyaml, not the end of it as in YAML 1.1. And like libyaml it refuses a document whose block
    and flow levels together are nested more than ``MAX_DEPTH`` deep.
    """

    def __init__(self, text: str) -> None:
        Reader.__init__(self, text)
        Scanner.__init__(self)
        Parser.__init__(self)

    def scan_to_next_token(self) -> None:
        """Skip separation, comments and line breaks before the next token."""
        _skip_to_next_token(self)

    def scan_plain_spaces(self, indent: int, start_mark: Mark) -> list[str] | None:
        """Scan the white space inside a plain scalar, tabs included, as libyaml does."""
        return _plain_spaces(self, indent, start_mark)

    def scan_plain(self) -> ScalarToken:
        """Scan a plain scalar by YAML 1.2, where ``?`` ends no plain scalar."""
        return _plain(self)

    def scan_block_scalar_indicators(self, start_mark: Mark) -> tuple[bool | None, int | None]:
        """Scan the indicators of a block scalar header; separation after them may be a tab."""
        return _block_indicators(self, start_mark)

    def scan_block_scalar_ignored_line(self, start_mark: Mark) -> None:
        """Skip the rest of a block scalar header: separation, a comment and the line break."""
        _block_header_end(self, start_mark)

    def add_indent(self, column: int) -> bool:
        """Open a block level at ``column``, refusing one beyond the nesting libyaml allows."""
        # The stubs of PyYAML leave the parameter of add_indent untyped; it is the column, an int.
        added = Scanner.add_indent(self, column)  # pyright: ignore[reportUnknownMemberType]
        if added and len(self.indents) + self.flow_level >= MAX_DEPTH:
            raise _too_deep("while increasing block level", self.get_mark())
        return added

    def fetch_flow_collection_start(self, TokenClass: type[Token]) -> None:  # noqa: N803 - PyYAML's name
        """Open a flow level, refusing one beyond the nesting libyaml allows."""
        if len(self.indents) + self.flow_level >= MAX_DEPTH:
            raise _too_deep("while increasing flow level", self.get_mark())
        # The stubs of PyYAML leave the parameter untyped; it is the class of the start token.
        Scanner.fetch_flow_collection_start(self, TokenClass)  # pyright: ignore[reportUnknownMemberType]


def _too_deep(context: str, mark: Mark) -> ScannerError:
    return ScannerError(context, None, "exceeded maximum nesting depth", mark)


def _skip_to_next_token(state: _ScannerState) -> None:
    if state.index == 0 and state.peek() == "\ufeff":
        state.forward()
    while True:
        while _separation(state):
            state.forward()
        if state.peek() == "#":
            while state.peek() not in "\0\r\n\x85\u2028\u2029":
                state.forward()
        if not state.scan_line_break():
            return
        if not state.flow_level:
            state.allow_simple_key = True


_BREAKS = "\r\n\x85\u2028\u2029"


def _document_marker(state: _ScannerState) -> bool:
    return state.prefix(3) in ("---", "...") and state.peek(3) in "\0 \t" + _BREAKS


def _plain_spaces(state: _ScannerState, indent: int, start_mark: Mark) -> list[str] | None:
    """Return the white space and line folding between two parts of a plain scalar.

    ``None`` ends the scalar at a document marker. A tab is white space here, as in libyaml,
    except in the indentation of a continuation line.
    """
    length = 0
    while state.peek(length) in " \t":
        length += 1
    whitespaces = state.prefix(length)
    state.forward(length)
    if state.peek() not in _BREAKS:
        return [whitespaces] if whitespaces else []
    line_break = state.scan_line_break()
    state.allow_simple_key = True
    if _document_marker(state):
        return None
    breaks: list[str] = []
    while state.peek() in " \t" + _BREAKS:
        if state.peek() == "\t" and state.column < indent:
            raise ScannerError(
                "while scanning a plain scalar",
                start_mark,
                "found a tab character that violates indentation",
                state.get_mark(),
            )
        if state.peek() in " \t":
            state.forward()
            continue
        breaks.append(state.scan_line_break())
        if _document_marker(state):
            return None
    chunks: list[str] = []
    if line_break != "\n":
        chunks.append(line_break)
    elif not breaks:
        chunks.append(" ")
    chunks.extend(breaks)
    return chunks


_BLANK_OR_END = "\0 \t" + _BREAKS


def _ends_plain(state: _ScannerState, offset: int) -> bool:
    """Whether the character at ``offset`` is not part of the plain scalar being scanned."""
    character = state.peek(offset)
    if character in _BLANK_OR_END:
        return True
    if character == ":":
        after = _BLANK_OR_END + (",[]{}" if state.flow_level else "")
        return state.peek(offset + 1) in after
    return bool(state.flow_level) and character in ",[]{}"


def _plain(state: _ScannerState) -> ScalarToken:
    """Scan a plain scalar: the words and the white space and line folding between them."""
    chunks: list[str] = []
    start_mark = state.get_mark()
    end_mark = start_mark
    indent = state.indent + 1
    spaces: list[str] = []
    while state.peek() != "#":
        length = 0
        while not _ends_plain(state, length):
            length += 1
        if length == 0:
            break
        state.allow_simple_key = False
        chunks.extend(spaces)
        chunks.append(state.prefix(length))
        state.forward(length)
        end_mark = state.get_mark()
        found = state.scan_plain_spaces(indent, start_mark)
        # No white space, or a document marker (None), ends the scalar, as does a dedent.
        if not found or (not state.flow_level and state.column < indent):
            break
        spaces = found
    return ScalarToken("".join(chunks), True, start_mark, end_mark)


def _block_indicators(state: _ScannerState, start_mark: Mark) -> tuple[bool | None, int | None]:
    """Return the chomping and the indentation indicator of a block scalar header."""
    chomping: bool | None = None
    increment: int | None = None
    for _ in range(2):
        character = state.peek()
        if character in "+-" and chomping is None:
            chomping = character == "+"
        elif character in "123456789" and increment is None:
            increment = int(character)
        else:
            break
        state.forward()
    if state.peek() not in _BLANK_OR_END:
        raise ScannerError(
            "while scanning a block scalar",
            start_mark,
            f"expected chomping or indentation indicators, but found {state.peek()!r}",
            state.get_mark(),
        )
    return chomping, increment


def _block_header_end(state: _ScannerState, start_mark: Mark) -> None:
    """Skip separation, a comment after it, and the line break that end a block scalar header."""
    while state.peek() in " \t":
        state.forward()
    if state.peek() == "#":
        while state.peek() not in "\0" + _BREAKS:
            state.forward()
    if state.peek() not in "\0" + _BREAKS:
        raise ScannerError(
            "while scanning a block scalar",
            start_mark,
            f"expected a comment or a line break, but found {state.peek()!r}",
            state.get_mark(),
        )
    state.scan_line_break()


def _separation(state: _ScannerState) -> bool:
    """Whether the next character separates tokens: a space, or a tab where libyaml skips one."""
    character = state.peek()
    return character == " " or (
        character == "\t" and (state.flow_level > 0 or not state.allow_simple_key)
    )


def _events(text: str, *, pure: bool) -> list[Event]:
    """Return every event of ``text``; raises ``yaml.YAMLError`` when it is not YAML."""
    if pure or _C_PARSER is None:
        return _drain(_PureParser(text))
    c_parser = _C_PARSER(text)
    try:
        events = _drain(c_parser)
    except yaml.MarkedYAMLError as problem:
        if problem.problem != _TAB_IN_BLOCK_INDENTATION:
            raise
        # libyaml refuses a tab that follows the detected indentation of a block scalar, which
        # YAML 1.2 reads as content; the pure parser reads it as YAML 1.2 does.
        return _drain(_PureParser(text))
    finally:
        c_parser.dispose()
    if any(isinstance(event, ScalarEvent) and event.style in ("|", ">") for event in events):
        _check_block_headers(text, _C_PARSER)
    return events


_TAB_IN_BLOCK_INDENTATION = "found a tab character where an indentation space is expected"


def _check_block_headers(text: str, parser_class: Callable[[str], _CEvents]) -> None:
    """Refuse a block scalar header with a comment that no white space separates from it.

    libyaml accepts ``|#c``; YAML 1.2 requires separation before a comment, as the pure scanner.
    """
    offset = 1 if text.startswith("\ufeff") else 0  # libyaml does not count the byte order mark
    parser = parser_class(text)
    try:
        while parser.check_token():
            token = parser.get_token()
            if isinstance(token, ScalarToken) and token.style in ("|", ">"):
                at = token.start_mark.index + offset + 1
                while at < len(text) and text[at] in "+-123456789":
                    at += 1
                if text[at : at + 1] == "#":
                    raise ScannerError(
                        "while scanning a block scalar",
                        token.start_mark,
                        "expected chomping or indentation indicators, but found '#'",
                        token.start_mark,
                    )
    finally:
        parser.dispose()


def _drain(parser: _Events) -> list[Event]:
    events: list[Event] = []
    while parser.check_event():
        event = parser.get_event()
        if event is not None:  # pragma: no branch - check_event says there is one
            events.append(event)
    return events


def _where(problem: yaml.YAMLError) -> str:
    if isinstance(problem, yaml.MarkedYAMLError) and problem.problem_mark is not None:
        mark = problem.problem_mark
        return f"{problem.problem} (line {mark.line + 1}, column {mark.column + 1})"
    return str(problem)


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


class _InProgress:
    """The value of an anchor whose node is still being composed: an alias to it is a cycle."""


_IN_PROGRESS = _InProgress()


class _Composer:
    """Composes the events of one document into JSON data, collecting diagnostics."""

    def __init__(self, source: str | None) -> None:
        self.source = source
        self.diagnostics: list[Diagnostic] = []
        self.anchors: dict[str, JsonValue | _InProgress] = {}
        self.stack: list[_Sequence | _Mapping] = []
        self.result: JsonValue = None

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
        if event.tag is not None:
            value = scalars.resolve_tagged(event.value, event.tag)
        elif event.style in (None, ""):
            value = scalars.resolve_plain(event.value)
        else:
            value = event.value
        if isinstance(value, scalars.Refused):
            self.not_json(self.pointer(), value.reason)
            value = None
        self.add(event.anchor, value)

    def alias(self, event: AliasEvent) -> None:
        name = event.anchor or ""
        value = self.anchors[name]
        if isinstance(value, _InProgress):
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
            self.anchors[event.anchor] = _IN_PROGRESS
        self.stack.append(collection)

    def end(self) -> None:
        collection = self.stack.pop()
        value = collection.items if isinstance(collection, _Sequence) else collection.members
        self.add(collection.anchor, value)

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
            parent.waiting = False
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
                return event.anchor or ""
        elif (
            isinstance(event, ScalarEvent | MappingStartEvent | SequenceStartEvent)
            and event.anchor is not None
        ):
            defined.add(event.anchor)
    return None


def _refusal(events: list[Event]) -> str | None:
    """Return why the events are not one YAML document of JSON strings, or None when they are."""
    documents = sum(isinstance(event, DocumentStartEvent) for event in events)
    if documents != 1:
        return f"it holds {documents} documents"
    for event in events:
        if isinstance(event, ScalarEvent) and lone_surrogate(event.value) is not None:
            # libyaml refuses an escaped surrogate as a parse error; the pure parser yields it.
            return "a string holds a lone surrogate"
    undefined = _undefined_alias(events)
    if undefined is not None:
        return f"the alias '*{undefined}' names no anchor before it"
    return None


def read_yaml(data: bytes, *, source: str | None = None, pure: bool = False) -> Reading:
    """Read ``data`` as one YAML document by the YAML 1.2 core schema.

    ``source`` names the document in the diagnostics. ``pure`` uses the pure parser even where
    the parser of libyaml is available.
    """
    try:
        events = _events(decode(data), pure=pure)
    except UnicodeDecodeError as problem:
        return _not_one_document(f"the bytes are not text: {problem.reason}", source)
    except yaml.YAMLError as problem:
        return _not_one_document(f"it is not well-formed YAML: {_where(problem)}", source)
    refusal = _refusal(events)
    if refusal is not None:
        return _not_one_document(refusal, source)
    composer = _Composer(source)
    value = composer.compose(events)
    if composer.diagnostics:
        return Unreadable(tuple(composer.diagnostics))
    return Parsed(value)


def _not_one_document(reason: str, source: str | None) -> Unreadable:
    message = f"The file is not one YAML document: {reason}."
    return Unreadable((error(NOT_ONE_DOCUMENT, "", message, source=source),))
