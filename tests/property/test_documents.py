"""Any JSON value, written as JSON or as block YAML, reads back as the same data.

The values are generated with exact numbers (integers of any size and decimals), strings of any
Unicode scalar values and nesting; each is written by a writer of this test and read by the
engine, with the parser of libyaml and with the pure parser, which agree.
"""

from decimal import Decimal

from hypothesis import given
from hypothesis import strategies as st

from processgrid.core.documents import JsonValue, Parsed, read_json, read_yaml

# Characters YAML may hold as themselves in a double-quoted scalar; every other is escaped.
_LINE_BREAKS = {"\x85", "\u2028", "\u2029"}


def _printable(character: str) -> bool:
    code = ord(character)
    return (
        code in (0x9,)
        or 0x20 <= code <= 0x7E
        or 0xA0 <= code <= 0xD7FF
        or 0xE000 <= code <= 0xFFFD
        or code >= 0x10000
    ) and character not in _LINE_BREAKS


def yaml_string(text: str) -> str:
    out = ['"']
    for character in text:
        if character in '"\\':
            out.append("\\" + character)
        elif _printable(character):
            out.append(character)
        elif ord(character) <= 0xFFFF:
            out.append(f"\\u{ord(character):04x}")
        else:  # pragma: no cover - every character above the BMP is printable
            out.append(f"\\U{ord(character):08x}")
    out.append('"')
    return "".join(out)


def json_string(text: str, *, for_yaml: bool = False) -> str:
    """Write a JSON string; ``for_yaml`` escapes too what YAML parsers refuse as raw text."""
    out = ['"']
    for character in text:
        if character in '"\\':
            out.append("\\" + character)
        elif ord(character) < 0x20 or (for_yaml and not _printable(character)):
            out.append(f"\\u{ord(character):04x}")
        else:
            out.append(character)
    out.append('"')
    return "".join(out)


def yaml_json_string(text: str) -> str:
    return json_string(text, for_yaml=True)


def scalar(value: JsonValue, string: object) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, int | Decimal):
        return str(value)
    assert isinstance(value, str)
    assert callable(string)
    text = string(value)
    assert isinstance(text, str)
    return text


def write_json(value: JsonValue, *, for_yaml: bool = False) -> str:
    string = yaml_json_string if for_yaml else json_string
    if isinstance(value, list):
        return "[" + ", ".join(write_json(item, for_yaml=for_yaml) for item in value) + "]"
    if isinstance(value, dict):
        members = (
            f"{string(key)}: {write_json(item, for_yaml=for_yaml)}" for key, item in value.items()
        )
        return "{" + ", ".join(members) + "}"
    return scalar(value, string)


def _block(value: JsonValue, indent: int) -> list[str]:
    pad = " " * indent
    lines: list[str] = []
    if isinstance(value, dict):
        for key, item in value.items():
            if isinstance(item, list | dict) and item:
                lines.append(f"{pad}{yaml_string(key)}:")
                lines.extend(_block(item, indent + 2))
            else:
                lines.append(f"{pad}{yaml_string(key)}: {_inline(item)}")
    else:
        assert isinstance(value, list)
        for item in value:
            if isinstance(item, list | dict) and item:
                lines.append(f"{pad}-")
                lines.extend(_block(item, indent + 2))
            else:
                lines.append(f"{pad}- {_inline(item)}")
    return lines


def _inline(value: JsonValue) -> str:
    if isinstance(value, list | dict):
        return "[]" if isinstance(value, list) else "{}"
    return scalar(value, yaml_string)


def write_block_yaml(value: JsonValue) -> str:
    if isinstance(value, list | dict) and value:
        return "\n".join(_block(value, 0)) + "\n"
    return _inline(value) + "\n"


def same(left: JsonValue, right: JsonValue) -> bool:
    """Whether two values are the same JSON data: numbers by value, booleans apart from numbers."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, int | Decimal) and isinstance(right, int | Decimal):
        return Decimal(left) == Decimal(right)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(map(same, left, right))
    if isinstance(left, dict) and isinstance(right, dict):
        return list(left) == list(right) and all(same(left[key], right[key]) for key in left)
    return type(left) is type(right) and left == right


texts = st.text(st.characters(exclude_categories=["Cs"]))
numbers = st.integers() | st.decimals(allow_nan=False, allow_infinity=False)
scalars = st.none() | st.booleans() | numbers | texts
json_values = st.recursive(
    scalars,
    lambda inner: st.lists(inner, max_size=5) | st.dictionaries(texts, inner, max_size=5),
    max_leaves=30,
)


def read(reading: object) -> JsonValue:
    assert isinstance(reading, Parsed), reading
    return reading.value


@given(json_values)
def test_a_value_written_as_json_reads_back_the_same(value: JsonValue) -> None:
    text = write_json(value).encode()
    assert same(read(read_json(text)), value)


@given(json_values)
def test_a_value_written_as_json_reads_the_same_as_yaml_on_both_parsers(value: JsonValue) -> None:
    # YAML parsers refuse raw control characters even inside a quoted string; JSON escapes them.
    text = write_json(value, for_yaml=True).encode()
    assert same(read(read_yaml(text)), value)
    assert same(read(read_yaml(text, pure=True)), value)


@given(json_values)
def test_a_value_written_as_block_yaml_reads_back_the_same_on_both_parsers(
    value: JsonValue,
) -> None:
    text = write_block_yaml(value).encode()
    assert same(read(read_yaml(text)), value)
    assert same(read(read_yaml(text, pure=True)), value)
