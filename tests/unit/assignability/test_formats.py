"""The recognised formats, each asserted by the grammar of the RFC it names."""

import pytest

from processgrid.core.schema.assignability.formats import FORMATS

VALID = {
    "date": [
        "2024-02-29",
        "2000-02-29",
        "2023-07-31",
        "2023-10-31",
        "2023-08-31",
        "2023-12-31",
        "0000-01-01",
        "2023-04-30",
        "2023-01-01",
    ],
    "time": ["23:59:60Z", "00:00:00z", "12:30:15.123+05:30", "23:59:59-23:59", "10:00:00+00:00"],
    "date-time": ["2024-01-01T10:00:00Z", "2024-01-01t10:00:00.5+01:00"],
    "duration": [
        "P1D",
        "P1M",
        "P1Y",
        "P1Y2M",
        "P1Y2M3D",
        "P1M2D",
        "PT1H",
        "PT1M",
        "PT1S",
        "PT1H2M",
        "PT1H2M3S",
        "PT1M2S",
        "P1DT1H",
        "P2W",
        "P10Y10M10DT10H10M10S",
    ],
    "email": [
        "a@b",
        "a.b@c.d",
        "!#$%&'*+/=?^_`{|}~-@x",
        '"a b"@c',
        '"a\\"b"@c',
        '""@c',
        '"a@b"@c',
        "a@[1.2.3.4]",
        "a@[IPv6:::1]",
        "a@[tag:x]",
        "a@a-b.c",
        "a@1",
    ],
    "uri": [
        "a:",
        "http://example.com",
        "http://u:p@h:80/p?q#f",
        "urn:isbn:0451450523",
        "http://[::1]/",
        "http://[::1]:8080",
        "http://[v1.x]/",
        "a://",
        "s:/a%20b?x/y?#z",
        "h://h:",
        "x-y+z.w:",
    ],
    "uuid": ["123e4567-e89b-12d3-a456-426614174000", "ABCDEF01-2345-6789-ABCD-EF0123456789"],
    "ipv4": [".".join(["0"] * 4), "255.255.255.255", "1.2.3.4", "01.002.3.4"],
    "ipv6": [
        "::",
        "::1",
        "1::",
        "1:2:3:4:5:6:7:8",
        "1:2:3:4:5:6:7::",
        "::2:3:4:5:6:7:8",
        "1:2:3:4:5:6:1.2.3.4",
        "::1.2.3.4",
        "fe80::1",
        "ABCD:ef01::",
    ],
    "hostname": ["a", "a.b", "a-b.c", "0a", "a" * 63, ".".join(["a" * 63] * 3 + ["a" * 61])],
}

INVALID = {
    "date": [
        "2023-02-29",
        "2024-02-30",
        "1900-02-29",
        "2023-06-31",
        "2023-09-31",
        "2023-11-30 ",
        "2023-11-31",
        "2023-04-31",
        "2023-13-01",
        "2023-00-10",
        "2023-01-00",
        "2023-01-32",
        "2023-1-01",
        "02023-01-01",
        "2023-01-01 ",
        "\uff12\uff10\uff12\uff13-01-01",
    ],
    "time": [
        "24:00:00Z",
        "23:60:00Z",
        "23:59:61Z",
        "10:00:00",
        "10:00:00+24:00",
        "10:00:00+00:60",
        "10:00:00.Z",
        "1:00:00Z",
        "10:00:00+0000",
    ],
    "date-time": [
        "2024-01-01 10:00:00Z",
        "2024-01-0110:00:00Z",
        "2024-13-01T10:00:00Z",
        "2024-01-01T25:00:00Z",
        "2024-01-01T",
    ],
    "duration": ["P", "PT", "P1H", "PT1D", "P1W1D", "P1D1M", "1D", "P1.5D", "p1d", "P1DT"],
    "email": [
        "",
        "a",
        "@b",
        "a@",
        "a@b..c",
        "a@-b",
        "a@b-",
        ".a@b",
        "a.@b",
        "a..b@c",
        '"a"b"@c',
        "a b@c",
        "a@[1.2.3]",
        "a@[IPv6:1]",
        "a@[:x]",
        "a@[tag:]",
        "a@[tag-:x]",
        '"\\\x01"@c',
        "a@[1.2.3.4",
        "a@[1.2.3.45",
    ],
    "uri": [
        "",
        ":",
        "1a:b",
        "a b:c",
        "/relative",
        "a:b c",
        "a:%zz",
        "a:?%",
        "a:#%",
        "h://u@@h",
        "h://[::g]/",
        "h://h:x",
        "h://h h",
        "h://[v.x]/",
        "a:[",
        "h://u%@h",
        "h://[v1.xy",
    ],
    "uuid": [
        "123e4567e89b12d3a456426614174000",
        "123e4567-e89b-12d3-a456-42661417400",
        "g23e4567-e89b-12d3-a456-426614174000",
        "{123e4567-e89b-12d3-a456-426614174000}",
    ],
    "ipv4": [
        "1.2.3",
        "1.2.3.4.5",
        "256.0.0.0",
        "1.2.3.-4",
        "1.2.3.a",
        "0255.0.0.0",
        "1..2.3",
        "",
        "1.2.3.4 ",
        "\u0661.2.3.4",
    ],
    "ipv6": [
        "",
        ":",
        ":::",
        "1:2:3:4:5:6:7",
        "1:2:3:4:5:6:7:8:9",
        "1::2::3",
        "1::2:3::",
        "::1:2:3:4:5:6:7:8",
        "12345::",
        "g::",
        "1:2:3:4:5:6:7:1.2.3.4",
        "1.2.3.4::",
        "::1%0",
        ":1:2:3:4:5:6:7:8",
        "1:2:3:4:5:6:7:8:",
        "1:2:3:4:5:1.2.3.4",
        "::256.1.1.1",
    ],
    "hostname": [
        "",
        "-a",
        "a-",
        "a..b",
        "a.",
        "a_b",
        "a" * 64,
        "a.b c",
        ".".join(["a" * 63] * 3 + ["a" * 62]),
    ],
}


@pytest.mark.parametrize(
    ("name", "text"), [(name, text) for name, texts in VALID.items() for text in texts]
)
def test_a_string_of_the_format_is_valid(name: str, text: str) -> None:
    assert FORMATS[name](text)


@pytest.mark.parametrize(
    ("name", "text"), [(name, text) for name, texts in INVALID.items() for text in texts]
)
def test_a_string_outside_the_format_is_invalid(name: str, text: str) -> None:
    assert not FORMATS[name](text)


def test_every_recognised_format_is_asserted() -> None:
    names = {"date", "time", "date-time", "duration", "email", "uri", "uuid", "ipv4", "ipv6"}
    assert set(FORMATS) == names | {"hostname"}
    assert set(VALID) == set(FORMATS) == set(INVALID)
