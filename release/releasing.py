"""Commit lint, changelog, schema compatibility and version-bump check.

Called by ``release/check.sh``; not meant to be run on its own. Standard library
only, so it runs with any Python 3.11 or later, whatever the repository's language.
"""

from __future__ import annotations

import datetime as dt
import json
import os
import re
import subprocess
import sys
import tomllib
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import cast

TYPES = (
    "feat",
    "fix",
    "docs",
    "test",
    "refactor",
    "perf",
    "build",
    "ci",
    "chore",
    "style",
    "revert",
)
SUBJECT = re.compile(
    r"^(?P<type>[a-z]+)(?:\((?P<scope>[a-z0-9][a-z0-9._/-]*)\))?(?P<bang>!)?"
    r": (?P<text>\S.*)$"
)
BREAKING_FOOTER = re.compile(r"^BREAKING[ -]CHANGE: \S", re.MULTILINE)
SEMVER = re.compile(
    r"^v(?P<major>0|[1-9]\d*)\.(?P<minor>0|[1-9]\d*)\.(?P<patch>0|[1-9]\d*)"
    r"(?:-(?P<pre>[0-9A-Za-z.-]+))?$"
)
SCHEMA_DIR = "schemas"
SCHEMA_SUFFIX = ".schema.json"
LEVELS = ("none", "patch", "minor", "major")
SEPARATOR = "\x1e"


class ReleaseError(Exception):
    """A problem that makes a check fail."""


def git(*args: str) -> str:
    """Run git in the current directory and return its output."""
    done = subprocess.run(  # noqa: S603 -- git with fixed arguments
        ["git", *args],  # noqa: S607 -- git from PATH
        capture_output=True,
        text=True,
        check=False,
    )
    if done.returncode != 0:
        message = f"git {' '.join(args)} failed: {done.stderr.strip()}"
        raise ReleaseError(message)
    return done.stdout


@dataclass(frozen=True)
class Commit:
    """A commit as the release tools see it."""

    sha: str
    subject: str
    body: str

    @property
    def parsed(self) -> re.Match[str] | None:
        """Return the match of the subject against the conventional form."""
        return SUBJECT.match(self.subject)

    @property
    def breaking(self) -> bool:
        """Tell whether the commit declares a breaking change."""
        match = self.parsed
        bang = bool(match and match.group("bang"))
        return bang or bool(BREAKING_FOOTER.search(self.body))


def commits(revision_range: str) -> list[Commit]:
    """Return the non-merge commits of a range, oldest first."""
    fmt = f"%H%x00%s%x00%b{SEPARATOR}"
    out = git("log", "--no-merges", "--reverse", f"--format={fmt}", revision_range)
    result: list[Commit] = []
    for record in out.split(SEPARATOR):
        text = record.strip("\n")
        if not text:
            continue
        sha, subject, body = text.split("\x00", 2)
        result.append(Commit(sha, subject, body))
    return result


def lint_subject(subject: str, limit: int, *, accepted: bool = False) -> str | None:
    """Return why a subject is not a conventional commit, or ``None``.

    An ``accepted`` subject is exempt from the length rule, and from no other.
    """
    match = SUBJECT.match(subject)
    if match is None:
        return "not '<type>(<scope>)!: <subject>' (scope and ! optional)"
    if match.group("type") not in TYPES:
        return f"type '{match.group('type')}' is not one of {', '.join(TYPES)}"
    if len(subject) > limit and not accepted:
        return f"subject is {len(subject)} characters, more than {limit}"
    if subject.endswith("."):
        return "subject ends with a period"
    return None


ACCEPTED_SUBJECTS = Path(__file__).resolve().parent / "accepted-subjects.txt"
FULL_HASH = re.compile(r"^(?:[0-9a-f]{40}|[0-9a-f]{64})$")


def accepted_subjects(path: Path) -> list[str] | None:
    """Return the commits listed in ``path``, or ``None`` when there is no such file.

    One full commit hash per line; blank lines and lines that start with ``#`` are
    left out. A file that lists no commit, a line that is not a full hash and a hash
    listed twice are errors.
    """
    if not path.exists():
        return None
    hashes: list[str] = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
        text = line.strip()
        if not text or text.startswith("#"):
            continue
        if not FULL_HASH.match(text):
            message = f"{path.name}:{number}: {text!r} is not a full commit hash"
            raise ReleaseError(message)
        if text in hashes:
            message = f"{path.name}:{number}: {text} is listed twice"
            raise ReleaseError(message)
        hashes.append(text)
    if not hashes:
        message = f"{path.name} lists no commit; remove the file when none is accepted"
        raise ReleaseError(message)
    return hashes


def range_tip(revision_range: str) -> str:
    """Return the revision whose history a range is part of: its end, or ``HEAD``."""
    _, dots, end = revision_range.rpartition("..")
    if not dots:
        return revision_range
    return end.removeprefix(".") or "HEAD"


def stale_acceptances(hashes: list[str], tip: str, limit: int) -> list[str]:
    """Say why each listed commit no longer needs its exception, if any does."""
    problems: list[str] = []
    for sha in hashes:
        done = subprocess.run(  # noqa: S603 -- git with fixed arguments
            ["git", "merge-base", "--is-ancestor", sha, tip],  # noqa: S607 -- git from PATH
            capture_output=True,
            text=True,
            check=False,
        )
        if done.returncode != 0:
            problems.append(f"  {sha}: not a commit in the history of {tip}")
            continue
        subject = git("log", "-1", "--format=%s", sha).rstrip("\n")
        if len(subject) <= limit:
            problems.append(
                f"  {sha}: its subject is {len(subject)} characters, within {limit};"
                " the exception is stale"
            )
    return problems


def cmd_commits(args: list[str]) -> int:
    """Lint every commit of a range."""
    revision_range = args[0]
    limit = int(os.environ.get("COMMIT_SUBJECT_MAX", "72"))
    listed = accepted_subjects(ACCEPTED_SUBJECTS)
    accepted = set(listed or [])
    if listed is not None:
        stale = stale_acceptances(listed, range_tip(revision_range), limit)
        if stale:
            print(*stale, sep="\n")
            print(
                f"commits: FAIL ({len(stale)} of the {len(listed)} commits listed in"
                f" {ACCEPTED_SUBJECTS.name} need no exception)"
            )
            return 1
    found = commits(revision_range)
    bad = 0
    exempted = 0
    for commit in found:
        exempt = commit.sha in accepted
        problem = lint_subject(commit.subject, limit, accepted=exempt)
        if problem:
            bad += 1
            print(f"  {commit.sha[:12]} {commit.subject!r}: {problem}")
        elif exempt and len(commit.subject) > limit:
            exempted += 1
    if listed is not None:
        print(
            f"commits: {exempted} subject(s) over {limit} characters accepted,"
            f" as listed in {ACCEPTED_SUBJECTS.name} ({len(listed)} listed)"
        )
    if bad:
        print(
            f"commits: FAIL ({bad} of {len(found)} not conventional"
            f" in {revision_range})"
        )
        return 1
    print(f"commits: OK ({len(found)} conventional commits in {revision_range})")
    return 0


SECTIONS = (
    ("breaking", "Breaking changes"),
    ("feat", "Features"),
    ("fix", "Fixes"),
    ("perf", "Performance"),
    ("revert", "Reverts"),
)


def cmd_changelog(args: list[str]) -> int:
    """Print the changelog section of a range in Markdown."""
    revision_range, title = args[0], args[1]
    groups: dict[str, list[str]] = {key: [] for key, _ in SECTIONS}
    for commit in commits(revision_range):
        match = commit.parsed
        if match is None:
            continue
        scope = match.group("scope")
        prefix = f"**{scope}:** " if scope else ""
        line = f"- {prefix}{match.group('text')} ({commit.sha[:7]})"
        if commit.breaking:
            groups["breaking"].append(line)
        kind = match.group("type")
        if kind in groups:
            groups[kind].append(line)
    date = dt.datetime.now(dt.UTC).date().isoformat()
    out = [f"## {title} ({date})", ""]
    for key, heading in SECTIONS:
        if groups[key]:
            out += [f"### {heading}", "", *groups[key], ""]
    if len(out) == 2:  # noqa: PLR2004 -- only the heading and its blank line
        out += ["No user-facing changes.", ""]
    print("\n".join(out), end="")
    return 0


# --- Schema compatibility -------------------------------------------------------------
# A change is breaking (major) when a document valid under the old schema can be invalid
# under the new one; additive (minor) when the new schema accepts more; a change to an
# annotation (descriptions, titles, examples) is a patch. What the comparison does not
# understand is breaking: an unknown keyword, or a keyword whose effect it cannot judge.

LOWER_BOUNDS = ("minimum", "exclusiveMinimum", "minLength", "minItems", "minProperties")
UPPER_BOUNDS = ("maximum", "exclusiveMaximum", "maxLength", "maxItems", "maxProperties")
# Assertions compared as a whole: any change breaks, unless the keyword was dropped,
# which only removes a constraint.
OPAQUE = (
    "$ref",
    "$dynamicRef",
    "$recursiveRef",
    "pattern",
    "format",
    "const",
    "multipleOf",
    "uniqueItems",
    "not",
    "if",
    "then",
    "else",
    "dependentRequired",
    "dependentSchemas",
    "dependencies",
    "unevaluatedProperties",
    "unevaluatedItems",
    "minContains",
    "maxContains",
)
# Keywords that change how the schema is read: any change breaks.
IDENTITY = (
    "$schema",
    "$id",
    "$anchor",
    "$dynamicAnchor",
    "$recursiveAnchor",
    "$vocabulary",
)
# Keywords that never change which documents are valid: a change is a patch.
ANNOTATIONS = (
    "title",
    "description",
    "examples",
    "default",
    "$comment",
    "deprecated",
    "readOnly",
    "writeOnly",
    "contentMediaType",
    "contentEncoding",
    "contentSchema",
)
NESTED_MAPS = ("properties", "$defs", "definitions", "patternProperties")
NESTED_ONE = ("items", "additionalProperties", "contains", "propertyNames")


@dataclass
class Changes:
    """The changes found between two versions of the schemas."""

    found: list[tuple[str, str]]

    def add(self, level: str, where: str, what: str) -> None:
        """Record one change."""
        self.found.append((level, f"{where}: {what}"))

    @property
    def level(self) -> str:
        """Return the highest level of change."""
        return max((lv for lv, _ in self.found), key=LEVELS.index, default="none")


def as_dict(value: object) -> dict[str, object] | None:
    """Return ``value`` as a JSON object, or ``None``."""
    if isinstance(value, dict):
        # cast: JSON objects hold only JSON values; they are checked on use.
        items = cast("dict[object, object]", value)
        return {str(k): v for k, v in items.items()}
    return None


def as_list(value: object) -> list[object]:
    """Return ``value`` as a JSON array, or an empty list."""
    if isinstance(value, list):
        # cast: a JSON array holds only JSON values, checked on use.
        return cast("list[object]", value)
    return []


def type_set(schema: dict[str, object]) -> set[str] | None:
    """Return the set of allowed JSON types, or ``None`` when any type is allowed."""
    value = schema.get("type")
    if value is None:
        return None
    names = {value} if isinstance(value, str) else {str(v) for v in as_list(value)}
    if "number" in names:
        names.add("integer")
    return names


def compare_bounds(
    old: dict[str, object], new: dict[str, object], where: str, c: Changes
) -> None:
    """Compare numeric bounds: a tighter bound breaks, a looser one adds."""
    for key, tighter_if_larger in [(k, True) for k in LOWER_BOUNDS] + [
        (k, False) for k in UPPER_BOUNDS
    ]:
        before, after = old.get(key), new.get(key)
        if before == after:
            continue
        if not isinstance(before, (int, float)) or isinstance(before, bool):
            c.add("major" if after is not None else "minor", where, f"'{key}' added")
            continue
        if not isinstance(after, (int, float)) or isinstance(after, bool):
            c.add("minor", where, f"'{key}' removed")
            continue
        tighter = after > before if tighter_if_larger else after < before
        c.add("major" if tighter else "minor", where, f"'{key}' {before} -> {after}")


def compare_subschemas(
    old: dict[str, object], new: dict[str, object], where: str, c: Changes
) -> None:
    """Compare the nested schemas of two schema objects."""
    compare_maps(old, new, where, c)
    for key in NESTED_ONE:
        if key in old or key in new:
            compare(old.get(key, True), new.get(key, True), f"{where}/{key}", c)
    compare_lists(old, new, where, c)


def other_property_schema(schema: dict[str, object], name: str) -> object | None:
    """Return the schema a property not in ``properties`` is validated against.

    That is ``additionalProperties`` (absent: any value), unless a pattern of
    ``patternProperties`` may match the name; then ``None``, since the comparison does
    not judge patterns.
    """
    for pattern in as_dict(schema.get("patternProperties")) or {}:
        try:
            if re.search(pattern, name):
                return None
        except re.error:
            return None
    return schema.get("additionalProperties", True)


def compare_properties(
    old: dict[str, object], new: dict[str, object], where: str, c: Changes
) -> None:
    """Compare ``properties``, including what an added or removed name meant before.

    In an object that allows other properties, a value under a newly listed name was
    valid before whatever it was; the new property's schema can reject it. So an added
    property is compared with the schema that validated the name before, and a removed
    one with the schema that validates it now.
    """
    before = as_dict(old.get("properties")) or {}
    after = as_dict(new.get("properties")) or {}
    for name in sorted(before.keys() - after.keys()):
        now = other_property_schema(new, name)
        if now is None:
            c.add("major", where, f"'properties/{name}' removed (a pattern may apply)")
        else:
            compare(before[name], now, f"{where}/properties/{name} (removed)", c)
    for name in sorted(after.keys() - before.keys()):
        then = other_property_schema(old, name)
        if then is None:
            c.add("major", where, f"'properties/{name}' added (a pattern may apply)")
        elif then is False or after[name] is True or after[name] == {}:
            c.add("minor", where, f"'properties/{name}' added")
        elif then is True:
            c.add(
                "major",
                where,
                f"'properties/{name}' added to an object that allowed any value"
                " under that name",
            )
        else:
            compare(then, after[name], f"{where}/properties/{name} (added)", c)
    for name in sorted(before.keys() & after.keys()):
        compare(before[name], after[name], f"{where}/properties/{name}", c)


def compare_maps(
    old: dict[str, object], new: dict[str, object], where: str, c: Changes
) -> None:
    """Compare the maps of named subschemas, such as ``properties``."""
    compare_properties(old, new, where, c)
    for key in NESTED_MAPS:
        if key == "properties":
            continue
        before = as_dict(old.get(key)) or {}
        after = as_dict(new.get(key)) or {}
        for name in sorted(before.keys() - after.keys()):
            c.add("major", where, f"'{key}/{name}' removed")
        for name in sorted(after.keys() - before.keys()):
            level = "major" if key == "patternProperties" else "minor"
            c.add(level, where, f"'{key}/{name}' added")
        for name in sorted(before.keys() & after.keys()):
            compare(before[name], after[name], f"{where}/{key}/{name}", c)


def compare_lists(
    old: dict[str, object], new: dict[str, object], where: str, c: Changes
) -> None:
    """Compare the lists of subschemas, such as ``anyOf``, position by position."""
    for key, removing_breaks in (
        ("allOf", False),
        ("anyOf", True),
        ("oneOf", True),
        ("prefixItems", True),
    ):
        before_list, after_list = as_list(old.get(key)), as_list(new.get(key))
        for index in range(min(len(before_list), len(after_list))):
            compare(before_list[index], after_list[index], f"{where}/{key}/{index}", c)
        if len(after_list) < len(before_list):
            c.add(
                "major" if removing_breaks else "minor", where, f"'{key}' lost entries"
            )
        elif len(after_list) > len(before_list):
            c.add(
                "minor" if removing_breaks else "major",
                where,
                f"'{key}' gained entries",
            )


def compare_keywords(
    old: dict[str, object], new: dict[str, object], where: str, c: Changes
) -> None:
    """Compare the keywords of one schema object that constrain it directly."""
    before_types, after_types = type_set(old), type_set(new)
    if before_types != after_types:
        narrower = after_types is not None and (
            before_types is None or not before_types <= after_types
        )
        c.add(
            "major" if narrower else "minor",
            where,
            f"'type' {before_types} -> {after_types}",
        )
    before_req = {str(v) for v in as_list(old.get("required"))}
    after_req = {str(v) for v in as_list(new.get("required"))}
    for name in sorted(after_req - before_req):
        c.add("major", where, f"'{name}' became required")
    for name in sorted(before_req - after_req):
        c.add("minor", where, f"'{name}' is no longer required")
    if "enum" in old or "enum" in new:
        before_enum = [json.dumps(v, sort_keys=True) for v in as_list(old.get("enum"))]
        after_enum = [json.dumps(v, sort_keys=True) for v in as_list(new.get("enum"))]
        if "enum" not in old or ("enum" in new and set(before_enum) - set(after_enum)):
            c.add("major", where, "'enum' lost values or was added")
        elif "enum" not in new or set(after_enum) - set(before_enum):
            c.add("minor", where, "'enum' gained values or was removed")
    compare_opaque(old, new, where, c)
    compare_bounds(old, new, where, c)


def compare_opaque(
    old: dict[str, object], new: dict[str, object], where: str, c: Changes
) -> None:
    """Compare the keywords judged as a whole: any change breaks, but dropping one."""
    for key in OPAQUE:
        if old.get(key) != new.get(key):
            level = "minor" if key not in new else "major"
            c.add(level, where, f"'{key}' changed")
    for key in IDENTITY:
        if old.get(key) != new.get(key):
            c.add("major", where, f"'{key}' changed")


def compare(old: object, new: object, where: str, c: Changes) -> None:
    """Compare two schemas (objects or booleans) at one location."""
    if old == new:
        return
    old_obj, new_obj = as_dict(old), as_dict(new)
    if old_obj is None or new_obj is None:
        # Boolean schemas: true accepts everything, false nothing. Anything else that is
        # not an object is not a schema the comparison understands.
        accepts_all = new is True or (new_obj is not None and not new_obj)
        accepted_nothing = old is False
        level = "minor" if accepts_all or accepted_nothing else "major"
        c.add(level, where, "schema replaced")
        return
    compare_keywords(old_obj, new_obj, where, c)
    compare_subschemas(old_obj, new_obj, where, c)
    structural = set(
        LOWER_BOUNDS + UPPER_BOUNDS + OPAQUE + IDENTITY + NESTED_MAPS + NESTED_ONE
    )
    structural |= {"type", "required", "enum", "allOf", "anyOf", "oneOf", "prefixItems"}
    for key in sorted((old_obj.keys() | new_obj.keys()) - structural):
        if old_obj.get(key) == new_obj.get(key):
            continue
        if key in ANNOTATIONS:
            c.add("patch", where, f"'{key}' changed")
        else:
            c.add(
                "major", where, f"'{key}' changed (a keyword the check does not judge)"
            )


def schemas_at(ref: str | None) -> dict[str, object]:
    """Read the published schemas at a git ref, or in the working tree for ``None``."""
    result: dict[str, object] = {}
    if ref is None:
        base = Path(SCHEMA_DIR)
        for path in sorted(base.rglob(f"*{SCHEMA_SUFFIX}")) if base.is_dir() else []:
            result[path.as_posix()] = load(
                path.read_text(encoding="utf-8"), path.as_posix()
            )
        return result
    listing = git("ls-tree", "-r", "--name-only", ref, "--", SCHEMA_DIR)
    for name in listing.splitlines():
        if PurePosixPath(name).name.endswith(SCHEMA_SUFFIX):
            result[name] = load(git("show", f"{ref}:{name}"), f"{ref}:{name}")
    return result


def load(text: str, where: str) -> object:
    """Parse one schema."""
    try:
        data: object = json.loads(text)
    except json.JSONDecodeError as error:
        message = f"{where} is not valid JSON: {error}"
        raise ReleaseError(message) from error
    return data


def schema_changes(base: str | None, head: str | None) -> Changes:
    """Compare the published schemas of two revisions (``None``: the working tree)."""
    before, after = schemas_at(base), schemas_at(head)
    c = Changes([])
    for name in sorted(before.keys() - after.keys()):
        c.add("major", name, "schema removed")
    for name in sorted(after.keys() - before.keys()):
        c.add("minor", name, "schema added")
    for name in sorted(before.keys() & after.keys()):
        compare(before[name], after[name], name, c)
    return c


def cmd_schemas(args: list[str]) -> int:
    """Report the schema changes since a base revision; never fails on the changes."""
    base = args[0]
    c = schema_changes(base, None)
    for level, text in c.found:
        print(f"  [{level}] {text}")
    print(
        f"schemas: OK (change level since {base}: {c.level}; {len(c.found)} change(s))"
    )
    return 0


def parse_version(tag: str) -> tuple[int, int, int, str]:
    """Parse ``v<major>.<minor>.<patch>[-<pre>]``."""
    match = SEMVER.match(tag)
    if match is None:
        message = (
            f"'{tag}' is not a version tag v<major>.<minor>.<patch>[-<pre-release>]"
        )
        raise ReleaseError(message)
    major, minor, patch = (int(match.group(k)) for k in ("major", "minor", "patch"))
    return major, minor, patch, match.group("pre") or ""


def precedence(tag: str) -> tuple[int, int, int, int, int, int]:
    """Return the order of a version tag, as PEP 440 orders the version it stands for.

    A release comes after each of its pre-releases, and ``alpha`` before ``beta`` before
    ``rc``, each by its number: ``v1.0.0-alpha.2`` < ``v1.0.0-rc.1`` < ``v1.0.0``. A
    pre-release label without a PEP 440 form cannot be placed, and is refused.
    """
    major, minor, patch, pre = parse_version(tag)
    if not pre:
        return major, minor, patch, 1, 0, 0
    match = PRE_RELEASE.match(pre)
    if match is None:
        message = (
            f"the pre-release label '{pre}' of {tag} has no PEP 440 form;"
            " use alpha.N, beta.N or rc.N"
        )
        raise ReleaseError(message)
    rank = list(PEP440_LABELS).index(match.group("label"))
    return major, minor, patch, 0, rank, int(match.group("number"))


def earlier_tags(tag: str) -> tuple[str | None, str | None]:
    """Return the release and the version before ``tag``: ``None`` where there is none.

    The first is the highest release tag (pre-releases left out) whose commit is in
    the history of ``tag``, other than ``tag`` itself, even when it marks the same
    commit; the second the highest version tag there, pre-releases included. Releases
    are made in one line, on ``main``: a candidate that is not above every earlier
    version tag of its history, pre-releases included, fails, since it would go back
    behind a version that was published.
    """
    current = precedence(tag)
    best: tuple[tuple[int, int, int], str] | None = None
    highest: tuple[tuple[int, int, int, int, int, int], str] | None = None
    for name in git("tag", "--merged", tag, "--list", "v*").split():
        if name == tag or not SEMVER.match(name):
            continue
        order = precedence(name)
        if highest is None or order > highest[0]:
            highest = (order, name)
        major, minor, patch, pre = parse_version(name)
        if not pre and (best is None or (major, minor, patch) > best[0]):
            best = ((major, minor, patch), name)
    if highest is not None and highest[0] >= current:
        message = (
            f"{tag} is not above {highest[1]}, an earlier version in its history;"
            " versions are made in one line, each above the one before"
        )
        raise ReleaseError(message)
    return (
        None if best is None else best[1],
        None if highest is None else highest[1],
    )


def previous_tag(tag: str) -> str | None:
    """Return the release before ``tag``, or ``None`` if it is the first release."""
    return earlier_tags(tag)[0]


def cmd_previous(args: list[str]) -> int:
    """Print the release before a tag, or nothing for the first release."""
    previous = previous_tag(args[0])
    if previous:
        print(previous)
    return 0


def cmd_latest(args: list[str]) -> int:
    """Print the version before a tag, a pre-release included, or nothing."""
    latest = earlier_tags(args[0])[1]
    if latest:
        print(latest)
    return 0


def metadata_version() -> tuple[str, str]:
    """Return the version in the package metadata and the file it was read from."""
    pyproject, package = Path("pyproject.toml"), Path("package.json")
    if pyproject.is_file():
        data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
        version = (as_dict(data.get("project")) or {}).get("version")
        source = pyproject.name
    elif package.is_file():
        package_data = json.loads(package.read_text(encoding="utf-8"))
        version = (as_dict(package_data) or {}).get("version")
        source = package.name
    else:
        message = "no pyproject.toml or package.json at the repository root"
        raise ReleaseError(message)
    if not isinstance(version, str):
        message = "the package metadata has no static version"
        raise ReleaseError(message)
    return version, source


# The pre-release labels of Semantic Versioning that have a PEP 440 form, and that form.
PRE_RELEASE = re.compile(r"^(?P<label>alpha|beta|rc)\.(?P<number>0|[1-9]\d*)$")
PEP440_LABELS = {"alpha": "a", "beta": "b", "rc": "rc"}


def pep440_version(tag: str) -> str:
    """Return the PEP 440 version of a release tag, in its normal form.

    ``v1.2.3`` is ``1.2.3``; the pre-releases ``-alpha.N``, ``-beta.N`` and ``-rc.N``
    are ``aN``, ``bN`` and ``rcN``. Any other pre-release label has no agreed PEP 440
    form and is refused rather than guessed.
    """
    major, minor, patch, pre = parse_version(tag)
    release = f"{major}.{minor}.{patch}"
    if not pre:
        return release
    match = PRE_RELEASE.match(pre)
    if match is None:
        message = (
            f"the pre-release label '{pre}' of {tag} has no PEP 440 form;"
            " use alpha.N, beta.N or rc.N"
        )
        raise ReleaseError(message)
    return f"{release}{PEP440_LABELS[match.group('label')]}{match.group('number')}"


def bump_level(old: tuple[int, int, int], new: tuple[int, int, int]) -> str:
    """Return the level of the step from ``old`` to ``new``."""
    if new[0] != old[0]:
        return "major"
    if new[1] != old[1]:
        return "minor"
    return "patch"


def cmd_version(args: list[str]) -> int:
    """Check that a release tag matches the metadata and is a large enough bump."""
    tag = args[0]
    major, minor, patch, _pre = parse_version(tag)
    actual, source = metadata_version()
    # A Python package's version is PEP 440: the tag is compared in that form, and its
    # semantic-versioning pre-release label is mapped to the PEP 440 one.
    expected = pep440_version(tag) if source == "pyproject.toml" else tag[1:]
    if actual != expected:
        print(
            f"version: FAIL (tag {tag} is version {expected}"
            f" but {source} says {actual})"
        )
        return 1
    print(f"version: {tag} is version {actual} of {source}")
    previous = previous_tag(tag)
    if previous is None:
        print(f"version: OK ({tag} is the first release)")
        return 0
    found = commits(f"{previous}..{tag}")
    needed = "patch"
    reasons: list[str] = []
    if any(c.breaking for c in found):
        needed = "major"
        reasons.append("a commit declares a breaking change")
    elif any((m := c.parsed) and m.group("type") == "feat" for c in found):
        needed = "minor"
        reasons.append("a commit adds a feature")
    schema = schema_changes(previous, tag)
    if LEVELS.index(schema.level) > LEVELS.index(needed):
        needed = schema.level
    if schema.level in {"major", "minor"}:
        reasons.append(f"the published schemas changed at level {schema.level}")
        reasons += [
            f"  [{lv}] {text}" for lv, text in schema.found if lv == schema.level
        ]
    old = parse_version(previous)[:3]
    new = (major, minor, patch)
    effective = needed
    if old[0] == 0 and needed == "major":
        # Before 1.0.0 a minor step may break (Semantic Versioning, item 4).
        effective = "minor"
    made = bump_level(old, new)
    if LEVELS.index(made) < LEVELS.index(effective):
        print(
            f"version: FAIL ({previous} -> {tag} is a {made} step; {effective} needed)"
        )
        for reason in reasons:
            print(f"  {reason}")
        return 1
    print(f"version: OK ({previous} -> {tag} is a {made} step; {effective} needed)")
    return 0


RELEASE_TAGS = "v*"


def approval_problems(environment: str, data: object) -> list[str]:
    """Return why a GitHub environment does not hold a release for a person's approval.

    ``data`` is the environment as the GitHub REST API returns it
    (``GET /repos/{owner}/{repo}/environments/{name}``). Its deployment rules are judged
    separately, by ``deployment_rule_problems``.
    """
    env = as_dict(data)
    if env is None or env.get("name") != environment:
        return [f"the answer is not the description of the environment {environment!r}"]
    problems: list[str] = []
    rules = [as_dict(rule) or {} for rule in as_list(env.get("protection_rules"))]
    reviewers = [
        reviewer
        for rule in rules
        if rule.get("type") == "required_reviewers"
        for reviewer in as_list(rule.get("reviewers"))
    ]
    if not reviewers:
        problems.append(
            f"the environment {environment!r} has no required reviewers, so nobody"
            " approves the release"
        )
    policy = as_dict(env.get("deployment_branch_policy"))
    if policy is None:
        problems.append(
            f"the environment {environment!r} accepts deployments from any branch or"
            f" tag; limit it to the release tags {RELEASE_TAGS}"
        )
    elif policy.get("protected_branches") is not False:
        problems.append(
            f"the environment {environment!r} accepts deployments from protected"
            f" branches; limit it to the release tags {RELEASE_TAGS} (selected"
            " branches and tags)"
        )
    elif policy.get("custom_branch_policies") is not True:
        problems.append(
            f"the environment {environment!r} does not use selected branches and tags;"
            f" limit it to the release tags {RELEASE_TAGS}"
        )
    return problems


def deployment_rules(data: object) -> list[dict[str, object]]:
    """Return the deployment rules of an environment from the API's listing.

    ``data`` is the answer of
    ``GET /repos/{owner}/{repo}/environments/{name}/deployment-branch-policies``:
    ``{"total_count": n, "branch_policies": [{"name": ..., "type": "tag"|"branch"}]}``.
    """
    listing = as_dict(data)
    if listing is None or not isinstance(listing.get("branch_policies"), list):
        message = "the deployment rules of the environment could not be read"
        raise ReleaseError(message)
    rules = [as_dict(rule) or {} for rule in as_list(listing.get("branch_policies"))]
    total = listing.get("total_count")
    if total != len(rules):
        message = (
            f"the listing holds {len(rules)} of {total} deployment rules;"
            " the rest were not read"
        )
        raise ReleaseError(message)
    return rules


def deployment_rule_problems(
    environment: str, rules: list[dict[str, object]]
) -> list[str]:
    """Return why the deployment rules do not limit the environment to release tags."""
    if not rules:
        message = (
            f"the environment {environment!r} has no deployment rule; add the one tag"
            f" rule {RELEASE_TAGS}"
        )
        return [message]
    return [
        f"the environment {environment!r} has the {rule.get('type') or 'branch'} rule"
        f" {rule.get('name')!r}; the only rule allowed is the tag rule {RELEASE_TAGS}"
        for rule in rules
        if rule.get("type") != "tag" or rule.get("name") != RELEASE_TAGS
    ]


def read_json(path: Path, what: str) -> object:
    """Read the JSON document at ``path``, an answer of the API."""
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        message = f"cannot read {what} {path}: {error}"
        raise ReleaseError(message) from error
    return data


def cmd_approval(args: list[str]) -> int:
    """Check that the release environment requires a person's approval.

    ``args``: the environment's name, then the files holding the API's description of
    the environment and the listing of its deployment rules.
    """
    environment = args[0]
    data = read_json(Path(args[1]), "the environment description")
    problems = approval_problems(environment, data)
    rules: list[dict[str, object]] = []
    if not problems:
        rules = deployment_rules(
            read_json(Path(args[2]), "the deployment rules of the environment")
        )
        problems = deployment_rule_problems(environment, rules)
    if problems:
        for problem in problems:
            print(f"  {problem}")
        print(
            f"approval: FAIL (publishing needs the protected environment {environment},"
            f" deployed only from the release tags {RELEASE_TAGS})"
        )
        return 1
    print(
        f"approval: OK (the environment {environment} requires a reviewer's approval;"
        f" {len(rules)} deployment rule(s): tag {RELEASE_TAGS})"
    )
    return 0


COMMANDS = {
    "commits": (cmd_commits, 1),
    "changelog": (cmd_changelog, 2),
    "schemas": (cmd_schemas, 1),
    "version": (cmd_version, 1),
    "previous": (cmd_previous, 1),
    "latest": (cmd_latest, 1),
    "approval": (cmd_approval, 3),
}


def main(argv: list[str]) -> int:
    """Dispatch to one command; see ``release/check.sh`` for the arguments."""
    command = argv[0] if argv else ""
    if command not in COMMANDS or len(argv) - 1 != COMMANDS[command][1]:
        print(f"usage: releasing.py {'|'.join(COMMANDS)} <arguments>", file=sys.stderr)
        return 2
    try:
        return COMMANDS[command][0](argv[1:])
    except ReleaseError as error:
        print(f"{command}: FAIL ({error})")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
