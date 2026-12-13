"""The recognised formats of the type profile, each asserted as the RFC it names defines it.

A format is a predicate on strings. Only the grammar of each RFC is checked, with the ranges of its
numbers (a month from 01 to 12, a day that exists in its month, a byte of at most 255); limits
that the RFCs set outside their grammars, such as the length of a mailbox, are not.
"""

import re
from collections.abc import Callable

_DIGITS = re.compile(r"[0-9]+")
_DATE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_TIME = re.compile(
    r"([0-9]{2}):([0-9]{2}):([0-9]{2})(?:\.[0-9]+)?(?:[Zz]|([+-])([0-9]{2}):([0-9]{2}))"
)
_DURATION_TIME = r"T(?:[0-9]+H(?:[0-9]+M(?:[0-9]+S)?)?|[0-9]+M(?:[0-9]+S)?|[0-9]+S)"
_DURATION_DATE = r"(?:[0-9]+D|[0-9]+M(?:[0-9]+D)?|[0-9]+Y(?:[0-9]+M(?:[0-9]+D)?)?)"
_DURATION = re.compile(rf"P(?:{_DURATION_DATE}(?:{_DURATION_TIME})?|{_DURATION_TIME}|[0-9]+W)")
_HEX_GROUP = re.compile(r"[0-9A-Fa-f]{1,4}")
_UUID = re.compile(r"[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}")
_LABEL = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?")
_ATOM = r"[A-Za-z0-9!#$%&'*+/=?^_`{|}~-]+"
_LOCAL_PART = re.compile(rf'{_ATOM}(?:\.{_ATOM})*|"(?:[ !#-\[\]-~]|\\[ -~])*"')
_SUB_DOMAIN = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?")
_GENERAL_LITERAL = re.compile(r"(?:[A-Za-z0-9-]*[A-Za-z0-9]):[!-Z^-~]+")
_SCHEME = re.compile(r"[A-Za-z][A-Za-z0-9+.-]*")
_PCHAR = r"(?:[A-Za-z0-9._~!$&'()*+,;=:@-]|%[0-9A-Fa-f]{2})"
_PATH = re.compile(rf"(?:{_PCHAR}|/)*")
_QUERY = re.compile(rf"(?:{_PCHAR}|[/?])*")
_USER_INFO = re.compile(r"(?:[A-Za-z0-9._~!$&'()*+,;=:-]|%[0-9A-Fa-f]{2})*")
_REG_NAME = re.compile(r"(?:[A-Za-z0-9._~!$&'()*+,;=-]|%[0-9A-Fa-f]{2})*")
_IP_FUTURE = re.compile(r"[Vv][0-9A-Fa-f]+\.[A-Za-z0-9._~!$&'()*+,;=:-]+")
_PORT = re.compile(r"[0-9]*")

_LAST_HOUR, _LAST_MINUTE, _LAST_SECOND = 23, 59, 60
# The minute of a leap second in UTC, counted from the start of the day of the local date: 23:59
# of that day, or of the day before it (the local date is then the first of a month).
_LEAP_MINUTE, _LEAP_MINUTE_BEFORE = 23 * 60 + 59, -1
_MONTHS, _LAST_BYTE, _BYTES, _GROUPS = 12, 255, 4, 8
_MAX_HOSTNAME = 253


def _match(pattern: re.Pattern[str], text: str) -> re.Match[str] | None:
    return pattern.fullmatch(text)


def _days(year: int, month: int) -> int:
    if month == 2:
        leap = year % 4 == 0 and (year % 100 != 0 or year % 400 == 0)
        return 29 if leap else 28
    return 30 if month in (4, 6, 9, 11) else 31


def date(text: str) -> bool:
    """``full-date`` of RFC 3339."""
    found = _match(_DATE, text)
    if found is None:
        return False
    year, month, day = int(found[1]), int(found[2]), int(found[3])
    return 1 <= month <= _MONTHS and 1 <= day <= _days(year, month)


def _clock(text: str) -> tuple[int, int] | None:
    """Read a ``full-time``: its minute in UTC and its second; ``None`` if it is not one.

    The minute is counted from the start of the local day: the local one less the offset, from
    -1439 to 2878.
    """
    found = _match(_TIME, text)
    if found is None:
        return None
    hour, minute, second = int(found[1]), int(found[2]), int(found[3])
    if hour > _LAST_HOUR or minute > _LAST_MINUTE or second > _LAST_SECOND:
        return None
    hours, minutes = int(found[5] or "00"), int(found[6] or "00")
    if hours > _LAST_HOUR or minutes > _LAST_MINUTE:
        return None
    offset = hours * 60 + minutes
    return hour * 60 + minute - (-offset if found[4] == "-" else offset), second


def time(text: str) -> bool:
    """``full-time`` of RFC 3339, with its offset; ``Z`` may be lower case.

    Second 60, a leap second, is only in the last minute of a day in UTC (RFC 3339, section 5.7):
    the local time less the offset is 23:59.
    """
    clock = _clock(text)
    if clock is None:
        return False
    minute, second = clock
    return second < _LAST_SECOND or minute in (_LEAP_MINUTE, _LEAP_MINUTE_BEFORE)


def date_time(text: str) -> bool:
    """``date-time`` of RFC 3339: a ``full-date``, ``T`` (or ``t``) and a ``full-time``.

    Second 60, a leap second, is only at the end of a month in UTC (RFC 3339, section 5.7, and
    Appendix D): the local date and time less the offset are 23:59 of the last day of a month.
    Which months had one is not checked: that is a table of the past, which a format cannot keep
    up to date.
    """
    day, separator, rest = text[:10], text[10:11], text[11:]
    clock = _clock(rest)
    if separator not in ("T", "t") or not date(day) or clock is None:
        return False
    minute, second = clock
    if second < _LAST_SECOND:
        return True
    year, month, of_month = int(day[:4]), int(day[5:7]), int(day[8:])
    if minute == _LEAP_MINUTE:
        return of_month == _days(year, month)
    # 23:59 of the day before, which is the last of its month if this one is the first.
    return minute == _LEAP_MINUTE_BEFORE and of_month == 1


def duration(text: str) -> bool:
    """``duration`` of RFC 3339, Appendix A."""
    return _match(_DURATION, text) is not None


def ipv4(text: str) -> bool:
    """``dotted-quad`` of RFC 2673: four decimal bytes of one to three digits, at most 255."""
    parts = text.split(".")
    return len(parts) == _BYTES and all(
        len(part) <= 3 and _match(_DIGITS, part) is not None and int(part) <= _LAST_BYTE
        for part in parts
    )


def ipv6(text: str) -> bool:
    """Tell whether the text is an IPv6 address of RFC 4291, section 2.2, without a zone."""
    # A second "::" leaves an empty group in the tail, which is not a group.
    # Searching from the end finds the same addresses.
    head, compressed, tail = text.partition("::")  # pragma: no mutate - see above
    groups = [*_groups(head), *_groups(tail)]
    embedded = ipv4(text.rpartition(":")[2])
    hexadecimal = groups[:-1] if embedded else groups
    if not all(_match(_HEX_GROUP, group) for group in hexadecimal):
        return False
    size = len(hexadecimal) + (2 if embedded else 0)
    return size < _GROUPS if compressed else size == _GROUPS


def _groups(text: str) -> list[str]:
    return text.split(":") if text else []


def _domain(text: str) -> bool:
    return all(_match(_SUB_DOMAIN, label) for label in text.split("."))


def _address_literal(text: str) -> bool:
    if text.startswith("IPv6:"):
        return ipv6(text[5:])
    return ipv4(text) or _match(_GENERAL_LITERAL, text) is not None


def email(text: str) -> bool:
    """``Mailbox`` of RFC 5321: a local part, ``@``, and a domain or an address literal."""
    # Without "@" the local part is empty, which is not a local part.
    local, _, domain = text.rpartition("@")
    if _match(_LOCAL_PART, local) is None:
        return False
    if domain.startswith("[") and domain.endswith("]"):
        return _address_literal(domain[1:-1])
    return _domain(domain)


def _host(text: str) -> bool:
    if text.startswith("[") and text.endswith("]"):
        inside = text[1:-1]
        return ipv6(inside) or _match(_IP_FUTURE, inside) is not None
    return _match(_REG_NAME, text) is not None


def _authority(text: str) -> bool:
    user, at, rest = text.rpartition("@")
    if at and _match(_USER_INFO, user) is None:
        return False
    if rest.endswith("]") or ":" not in rest:
        host, port = rest, ""
    else:
        host, _, port = rest.rpartition(":")
    return _host(host) and _match(_PORT, port) is not None


def uri(text: str) -> bool:
    """``URI`` of RFC 3986: absolute, with a scheme."""
    scheme, colon, rest = text.partition(":")
    if not colon or _match(_SCHEME, scheme) is None:
        return False
    rest, hashed, fragment = rest.partition("#")
    rest, asked, query = rest.partition("?")
    if hashed and _match(_QUERY, fragment) is None:
        return False
    if asked and _match(_QUERY, query) is None:
        return False
    if rest.startswith("//"):
        authority, slash, path = rest[2:].partition("/")
        return _authority(authority) and _match(_PATH, slash + path) is not None
    return _match(_PATH, rest) is not None


def uuid(text: str) -> bool:
    """``UUID`` of RFC 9562: 32 hexadecimal digits in groups of 8, 4, 4, 4 and 12."""
    return _match(_UUID, text) is not None


def hostname(text: str) -> bool:
    """Tell whether the text is a host name of RFC 1123, of at most 253 characters."""
    return len(text) <= _MAX_HOSTNAME and all(_match(_LABEL, label) for label in text.split("."))


FORMATS: dict[str, Callable[[str], bool]] = {
    "date": date,
    "time": time,
    "date-time": date_time,
    "duration": duration,
    "email": email,
    "uri": uri,
    "uuid": uuid,
    "ipv4": ipv4,
    "ipv6": ipv6,
    "hostname": hostname,
}
"""The recognised formats, by name."""
