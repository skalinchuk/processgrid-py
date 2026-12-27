"""Check that an unpacked specification archive is whole and is the release it claims.

Called by ``conformance/check.sh candidate``; not meant to be run on its own. Standard
library only, so it runs with any Python 3.11 or later, whatever the repository's
language.

``release.py <spec-dir> <version>`` checks, in the specification in ``<spec-dir>``:

- every file against the release's own ``SHA256SUMS``: a file it lists that is missing
  or whose SHA-256 differs, a file it does not list, a link, and a malformed or
  repeated line each fail the check, and so does a list that names no file;
- the version: the first heading of a version in ``CHANGELOG.md``, ``## [X.Y.Z]``,
  with ``## [Unreleased]`` passed over, is the release's version; it must be
  ``<version>``.
"""

from __future__ import annotations

import hashlib
import re
import sys
from pathlib import Path

SUMS = "SHA256SUMS"
CHANGELOG = "CHANGELOG.md"
SUM_LINE = re.compile(r"(?P<digest>[0-9a-f]{64}) [ *](?P<path>.+)")
HEADING = re.compile(r"## \[(?P<version>[^\]]+)\]")
UNRELEASED = "Unreleased"
ARGS = 2
SHOWN = 50
"""The most problems printed one by one."""


def listed_files(sums: Path) -> tuple[dict[str, str], list[str]]:
    """Return the SHA-256 of each file ``sums`` lists, by path, and its bad lines."""
    listed: dict[str, str] = {}
    problems: list[str] = []
    try:
        text = sums.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as error:
        return {}, [f"cannot read {SUMS}: {error}"]
    for number, line in enumerate(text.splitlines(), 1):
        match = SUM_LINE.fullmatch(line)
        if match is None:
            problems.append(
                f"{SUMS} line {number} is not '<sha256>  <path>': {line[:80]!r}"
            )
        elif match["path"] in listed:
            problems.append(f"{SUMS} lists {match['path']} more than once")
        else:
            listed[match["path"]] = match["digest"]
    if not listed:
        problems.append(f"{SUMS} lists no file")
    return listed, problems


def file_problems(spec: Path) -> tuple[int, list[str]]:
    """Return the number of files ``SHA256SUMS`` lists, and why they are not those."""
    sums = spec / SUMS
    if not sums.is_file():
        return 0, [f"the archive has no {SUMS}"]
    listed, problems = listed_files(sums)
    present: set[str] = set()
    for path in sorted(spec.rglob("*")):
        name = path.relative_to(spec).as_posix()
        if path.is_symlink():
            problems.append(f"{name} is a link, not a file")
        elif path.is_file() and name != SUMS:
            present.add(name)
    for name in sorted(set(listed) - present):
        problems.append(f"{name}, listed in {SUMS}, is missing")
    for name in sorted(present - set(listed)):
        problems.append(f"{name} is not listed in {SUMS}")
    for name in sorted(present & set(listed)):
        digest = hashlib.sha256((spec / name).read_bytes()).hexdigest()
        if digest != listed[name]:
            problems.append(
                f"{name} has the SHA-256 {digest}, {SUMS} lists {listed[name]}"
            )
    return len(listed), problems


def changelog_version(spec: Path) -> str | None:
    """Return the version the first heading of a version in ``CHANGELOG.md`` gives."""
    try:
        lines = (spec / CHANGELOG).read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return None
    for line in lines:
        match = HEADING.match(line)
        if match is not None and match["version"] != UNRELEASED:
            return match["version"]
    return None


def main(argv: list[str]) -> int:
    """Check ``<spec-dir> <version>``."""
    if len(argv) != ARGS:
        print("usage: release.py <spec-dir> <version>", file=sys.stderr)
        return 2
    spec, version = Path(argv[0]), argv[1]
    count, problems = file_problems(spec)
    found = changelog_version(spec)
    if found is None:
        problems.append(f"{CHANGELOG} has no heading of a version, '## [X.Y.Z]'")
    elif found != version:
        problems.append(f"{CHANGELOG} gives the version {found}, not {version}")
    if problems:
        for problem in problems[:SHOWN]:
            print(f"  {problem}")
        if len(problems) > SHOWN:
            print(f"  ... and {len(problems) - SHOWN} more")
        print(
            f"release: FAIL ({len(problems)} problem(s);"
            f" {count} files listed in {SUMS})"
        )
        return 1
    print(
        f"release: OK ({count} files listed in {SUMS}, each present and unchanged,"
        f" no other file; {CHANGELOG} gives the version {version})"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
