"""The registry of static rules: one function for each rule, found without a list to edit.

A rule is a function of the shared ``Context`` (``processgrid.core.validator.context``) that yields
a ``Finding`` for every violation it finds. It is registered with the decorator ``rule``, which
states its code, the contexts it needs beyond the manifests and its severity::

    @rule("PGV013")
    def name_too_long(context: Context) -> Iterator[Finding]:
        for manifest in context.manifests:
            ...
            yield Finding(manifest.source, pointer, message, fix)

A finding carries no code and no severity: those of its rule are given to it when it becomes a
``Diagnostic`` (``Rule.diagnostic``), so that a rule cannot report another rule's code. A code may
have more than one function, each with the contexts it needs: ``PGV006`` of a reference inside a
type needs only the manifests, and of a reference to a schema file the files of the package. The
one exception to the code of the rule is a code of another area that a rule passes on, such as a
code of the expression profile (``PGX``) for an expression that is not well typed at its place:
the finding then names it.

The rules are found by importing every module of a package (``discover``), by default
``processgrid.core.validator.rules``: a module added there is found without editing another file.
``Catalogue`` sets them beside the codes of the specification's ``diagnostic-codes.json``: every
code of the area ``V`` is implemented or pending, and ``Catalogue.describe`` gives the count.
"""

import importlib
import pkgutil
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from types import ModuleType
from typing import TYPE_CHECKING, Literal

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import ABSENT, Absent, Diagnostic, Fix, Severity, Span

if TYPE_CHECKING:
    from processgrid.core.validator.context import Context

type Need = Literal["files", "environment", "registry", "now", "engine"]
"""A context beyond the manifests: **P**, **E**, **R**, the time of the check or **N**."""

NEEDS: tuple[Need, ...] = ("files", "environment", "registry", "now", "engine")

AREA = "PGV"
"""The prefix of the codes of static validation."""

_MARK = "__validator_rule__"


@dataclass(frozen=True, slots=True, kw_only=True)
class Finding:
    """One violation a rule found: where, and what to tell the person who fixes it.

    ``pointer`` points into the document named ``source``, the manifest whose rule is broken.
    ``fix`` is the suggested correction, a sentence or a ``Fix`` with a replacement. ``code`` is
    set only for a code of another area that the rule passes on; never for a code of the area V.
    """

    source: str
    pointer: str
    message: str
    fix: str | Fix | None = None
    span: Span | None = None
    expected: JsonValue | Absent = ABSENT
    actual: JsonValue | Absent = ABSENT
    code: str | None = None

    @classmethod
    def of(cls, diagnostic: Diagnostic, source: str) -> "Finding":
        """Return the finding a diagnostic made elsewhere reports, about the document ``source``."""
        return cls(
            source=source,
            pointer=diagnostic.pointer,
            message=diagnostic.message,
            fix=diagnostic.fix,
            span=diagnostic.span,
            expected=diagnostic.expected,
            actual=diagnostic.actual,
        )


type Check = Callable[["Context"], Iterable[Finding]]
"""The function of a rule."""


@dataclass(frozen=True, slots=True)
class Rule:
    """A registered rule: its code, the contexts it needs, its severity and its function."""

    code: str
    needs: frozenset[Need]
    severity: Severity
    check: Check

    @property
    def name(self) -> str:
        """The name of the rule's function, with its module."""
        return f"{self.check.__module__}.{self.check.__qualname__}"

    def diagnostic(self, finding: Finding) -> Diagnostic:
        """Return ``finding`` as a diagnostic of this rule's code and severity.

        A finding that names a code of its own, of another area, keeps it; one that names a code of
        the area V is refused with ``ValueError``, since only its rule reports such a code.
        """
        if finding.code is not None and finding.code.startswith(AREA):
            raise ValueError(f"{self.name} passes on the code {finding.code} of static validation")
        fix = Fix(finding.fix) if isinstance(finding.fix, str) else finding.fix
        return Diagnostic(
            code=self.code if finding.code is None else finding.code,
            severity=self.severity,
            pointer=finding.pointer,
            message=finding.message,
            source=finding.source,
            span=finding.span,
            expected=finding.expected,
            actual=finding.actual,
            fix=fix,
        )


def rule(
    code: str, *, needs: Iterable[Need] = (), severity: Severity = "error"
) -> Callable[[Check], Check]:
    """Register the decorated function as the rule of ``code`` that needs the contexts ``needs``."""
    if not code.startswith(AREA):
        raise ValueError(f"a static rule has a code of the area V, got {code!r}")
    wanted = frozenset(needs)
    unknown = wanted - set(NEEDS)
    if unknown:
        raise ValueError(f"unknown contexts: {', '.join(sorted(unknown))}")

    def register(check: Check) -> Check:
        setattr(check, _MARK, Rule(code, wanted, severity, check))
        return check

    return register


def rules_of(module: ModuleType) -> list[Rule]:
    """Return the rules registered by the functions of ``module``, in the order they are defined."""
    found: list[Rule] = []
    for value in vars(module).values():
        registered = getattr(value, _MARK, None)
        if isinstance(registered, Rule) and registered.check.__module__ == module.__name__:
            found.append(registered)
    return found


def discover(package: str = "processgrid.core.validator.rules") -> tuple[Rule, ...]:
    """Import every module of ``package`` and return their rules, by code and then by name."""
    imported = importlib.import_module(package)
    found = rules_of(imported)
    for module in pkgutil.iter_modules(imported.__path__, package + "."):
        found += rules_of(importlib.import_module(module.name))
    return tuple(sorted(found, key=lambda r: (r.code, r.name)))


@dataclass(frozen=True, slots=True)
class CodeEntry:
    """A code of the specification's list: its title and severity."""

    code: str
    title: str
    severity: str


@dataclass(frozen=True, slots=True)
class Catalogue:
    """The codes of static validation, each implemented by registered rules or pending."""

    codes: tuple[CodeEntry, ...]
    rules: tuple[Rule, ...]

    @classmethod
    def of(cls, listed: JsonValue, rules: Iterable[Rule]) -> "Catalogue":
        """Return the catalogue of the codes of ``diagnostic-codes.json`` and ``rules``.

        A list with no code of the area ``V``, and a rule whose code the list lacks or whose
        severity differs from the list's, are refused with ``ValueError``.
        """
        entries = listed.get("codes") if isinstance(listed, dict) else None
        if not isinstance(entries, dict):
            raise ValueError("the list of codes has no codes")
        codes = tuple(
            CodeEntry(code, str(entry.get("title")), str(entry.get("severity")))
            for code, entry in sorted(entries.items())
            if code.startswith(AREA) and isinstance(entry, dict)
        )
        if not codes:
            raise ValueError("the list of codes has no code of static validation")
        known: Mapping[str, CodeEntry] = {entry.code: entry for entry in codes}
        registered = tuple(rules)
        for registered_rule in registered:
            entry = known.get(registered_rule.code)
            if entry is None:
                raise ValueError(
                    f"{registered_rule.name} has the unknown code {registered_rule.code}"
                )
            if entry.severity != registered_rule.severity:
                raise ValueError(
                    f"{registered_rule.name} reports {registered_rule.code} as a"
                    f" {registered_rule.severity}, the list as a {entry.severity}"
                )
        return cls(codes, registered)

    def implemented(self) -> tuple[str, ...]:
        """Return the codes that a registered rule implements, in order."""
        done = {registered.code for registered in self.rules}
        return tuple(entry.code for entry in self.codes if entry.code in done)

    def pending(self) -> tuple[str, ...]:
        """Return the codes that no registered rule implements yet, in order."""
        done = set(self.implemented())
        return tuple(entry.code for entry in self.codes if entry.code not in done)

    def describe(self) -> str:
        """Return the count of the codes: how many are implemented and how many pending."""
        return (
            f"static rules: {len(self.codes)} codes, {len(self.implemented())} implemented,"
            f" {len(self.pending())} pending"
        )
