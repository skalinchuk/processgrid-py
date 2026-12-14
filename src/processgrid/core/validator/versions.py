"""Versions and version ranges, as the specification's shared definitions give them.

A version is a version number of Semantic Versioning 2.0.0, ordered by its precedence: major,
minor and patch as numbers, a pre-release below the same version without one, pre-release
identifiers from left to right, numeric ones as numbers and below alphanumeric ones; build metadata
takes no part in the order (``Version.key``).

A range is a list of comparators separated by single spaces, every one of which must hold, in the
grammar of "Version ranges" (``parse_range``). Each comparator is rewritten into a lower and an
upper bound, a partial version completed with zeroes. A version with a pre-release satisfies a
range only when a comparator of the range, as written, has a version with the same major, minor and
patch and a pre-release. ``Range.is_empty`` decides whether any version at all satisfies a range.
"""

import re
from dataclasses import dataclass, replace

type Identifier = int | str
"""A pre-release identifier: a number, or a string with a letter or a hyphen."""

_NUMBER = r"0|[1-9][0-9]*"
_IDENTIFIER = r"0|[1-9][0-9]*|[0-9]*[A-Za-z-][0-9A-Za-z-]*"
_PRE = rf"(?:{_IDENTIFIER})(?:\.(?:{_IDENTIFIER}))*"
_BUILD = r"[0-9A-Za-z-]+(?:\.[0-9A-Za-z-]+)*"
_VERSION = re.compile(
    rf"(?P<major>{_NUMBER})\.(?P<minor>{_NUMBER})\.(?P<patch>{_NUMBER})"
    rf"(?:-(?P<pre>{_PRE}))?(?:\+(?P<build>{_BUILD}))?"
)
_COMPARATOR = re.compile(
    rf"(?P<operator>\^|~|>=|<=|>|<|=)?(?P<major>{_NUMBER})"
    rf"(?:\.(?P<minor>{_NUMBER})(?:\.(?P<patch>{_NUMBER})(?:-(?P<pre>{_PRE}))?)?)?"
)


def _identifier(text: str) -> Identifier:
    return int(text) if text.isdigit() else text


def _identifiers(text: str | None) -> tuple[Identifier, ...]:
    return tuple(_identifier(part) for part in text.split(".")) if text else ()


@dataclass(frozen=True, slots=True)
class Version:
    """A version: major, minor and patch, pre-release identifiers and build metadata."""

    major: int
    minor: int
    patch: int
    pre: tuple[Identifier, ...] = ()
    build: str = ""

    @classmethod
    def parse(cls, text: str) -> "Version | None":
        """Return the version ``text`` stands for, or ``None`` when it is not a version."""
        match = _VERSION.fullmatch(text)
        if match is None:
            return None
        return cls(
            int(match["major"]),
            int(match["minor"]),
            int(match["patch"]),
            _identifiers(match["pre"]),
            match["build"] or "",
        )

    @property
    def release(self) -> tuple[int, int, int]:
        """The major, minor and patch."""
        return (self.major, self.minor, self.patch)

    def key(self) -> tuple[int, int, int, bool, tuple[tuple[bool, int | str], ...]]:
        """Return the key of the version's precedence: build metadata takes no part in it."""
        # A numeric identifier is below an alphanumeric one; a release is above its pre-releases.
        pre = tuple((isinstance(i, str), i) for i in self.pre)
        return (*self.release, not self.pre, pre)

    def __str__(self) -> str:
        """Return the version as it is written."""
        text = ".".join(map(str, self.release))
        if self.pre:
            text += "-" + ".".join(map(str, self.pre))
        return text + ("+" + self.build if self.build else "")


@dataclass(frozen=True, slots=True)
class Bound:
    """A bound of a range: ``version`` itself is admitted when ``inclusive``."""

    version: Version
    inclusive: bool = False

    def admits_from_below(self, version: Version) -> bool:
        """Whether ``version`` is at or above this bound, as a lower bound."""
        if self.inclusive:
            return version.key() >= self.version.key()
        return version.key() > self.version.key()

    def admits_from_above(self, version: Version) -> bool:
        """Whether ``version`` is at or below this bound, as an upper bound."""
        if self.inclusive:
            return version.key() <= self.version.key()
        return version.key() < self.version.key()


@dataclass(frozen=True, slots=True)
class Comparator:
    """One comparator of a range, rewritten into its bounds.

    ``named`` is the major, minor and patch of the version it is written with when that version
    has a pre-release: the pre-releases of that release are the only ones the range may admit.
    """

    lower: Bound | None
    upper: Bound | None
    named: tuple[int, int, int] | None

    def admits(self, version: Version) -> bool:
        """Whether ``version`` lies within the bounds, the rule of pre-releases aside."""
        return (self.lower is None or self.lower.admits_from_below(version)) and (
            self.upper is None or self.upper.admits_from_above(version)
        )


def _bump(numbers: tuple[int, int, int], index: int) -> Version:
    """Return the release that increases component ``index`` and sets those after it to zero."""
    raised = [*numbers[:index], numbers[index] + 1, 0, 0]
    return Version(raised[0], raised[1], raised[2])


def _comparator(text: str) -> Comparator | None:
    match = _COMPARATOR.fullmatch(text)
    if match is None:
        return None
    operator = match["operator"] or ""
    given = [match[name] for name in ("major", "minor", "patch") if match[name] is not None]
    count = len(given)
    if not operator and count < 3:  # a bare partial version would have to be guessed
        return None
    padded = [*given, "0", "0"]
    numbers = (int(padded[0]), int(padded[1]), int(padded[2]))
    pre = _identifiers(match["pre"])
    completed = Version(*numbers, pre)
    named = numbers if pre else None
    full = count == 3
    exact = Bound(completed, inclusive=True)
    # The release after the partial version: the first that a partial upper bound excludes.
    after = _bump(numbers, count - 1)
    # "^": the leftmost given component that is not zero, or the last given one.
    nonzero = [index for index in range(count) if numbers[index] != 0]
    caret = _bump(numbers, nonzero[0] if nonzero else count - 1)
    tilde = _bump(numbers, min(count, 2) - 1)
    within = (exact, exact) if full else (exact, Bound(after))
    bounds: dict[str, tuple[Bound | None, Bound | None]] = {
        "": within,
        "=": within,
        ">=": (exact, None),
        "<": (None, Bound(completed)),
        ">": (Bound(completed) if full else Bound(after, inclusive=True), None),
        "<=": (None, exact if full else Bound(after)),
        "~": (exact, Bound(tilde)),
        "^": (exact, Bound(caret)),
    }
    lower, upper = bounds[operator]
    return Comparator(lower, upper, named)


def _higher(first: Bound | None, second: Bound) -> Bound:
    """Return the tighter of two lower bounds."""
    if first is None or second.version.key() > first.version.key():
        return second
    if second.version.key() == first.version.key() and not second.inclusive:
        return second
    return first


def _lower(first: Bound | None, second: Bound) -> Bound:
    """Return the tighter of two upper bounds."""
    if first is None or second.version.key() < first.version.key():
        return second
    if second.version.key() == first.version.key() and not second.inclusive:
        return second
    return first


@dataclass(frozen=True, slots=True)
class Range:
    """A version range: the comparators that must all hold."""

    text: str
    comparators: tuple[Comparator, ...]

    def admits(self, version: Version) -> bool:
        """Whether ``version`` satisfies the range, the rule of pre-releases included."""
        if not all(comparator.admits(version) for comparator in self.comparators):
            return False
        return not version.pre or version.release in self.named()

    def named(self) -> frozenset[tuple[int, int, int]]:
        """Return the releases whose pre-releases the range may admit."""
        return frozenset(c.named for c in self.comparators if c.named is not None)

    def is_empty(self) -> bool:
        """Whether no version at all satisfies the range."""
        lower: Bound | None = None
        upper: Bound | None = None
        for comparator in self.comparators:
            if comparator.lower is not None:
                lower = _higher(lower, comparator.lower)
            if comparator.upper is not None:
                upper = _lower(upper, comparator.upper)
        candidates = [_least_release(lower), *_least_pre_releases(lower, self.named())]
        return not any(
            (lower is None or lower.admits_from_below(candidate))
            and (upper is None or upper.admits_from_above(candidate))
            for candidate in candidates
        )


def _least_release(lower: Bound | None) -> Version:
    """Return the least version without a pre-release at or above ``lower``."""
    if lower is None:
        return Version(0, 0, 0)
    bound = lower.version
    if bound.pre or lower.inclusive:
        # A release is above each of its pre-releases.
        return Version(*bound.release)
    return Version(bound.major, bound.minor, bound.patch + 1)


def _least_pre_releases(
    lower: Bound | None, named: frozenset[tuple[int, int, int]]
) -> list[Version]:
    """Return the versions among which is the least pre-release of ``named`` above ``lower``.

    It is the least pre-release of a release, with the one identifier 0, unless ``lower`` is above
    that: then it is the bound itself, a pre-release whose release a range names, or the one after
    it, the bound with the identifier 0 appended. The caller checks each against the bounds.
    """
    least = [Version(*release, (0,)) for release in named]
    if lower is None or not lower.version.pre:
        return least
    bound = lower.version
    return [*least, bound if lower.inclusive else replace(bound, pre=(*bound.pre, 0))]


def parse_range(text: str) -> Range | None:
    """Return the range ``text`` stands for, or ``None`` when it is not in the grammar."""
    comparators: list[Comparator] = []
    for part in text.split(" "):
        comparator = _comparator(part)
        if comparator is None:
            return None
        comparators.append(comparator)
    return Range(text, tuple(comparators))
