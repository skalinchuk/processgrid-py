"""Public-API diff: fail on a breaking change unless the version allows one.

Usage: ``api_check.py [--against vX.Y.Z]``.

The current API (``src/``) is compared with the API of the releases before it. The latest release
is by default the highest ``v*`` tag reachable from ``HEAD`` that is not on ``HEAD`` itself: a tag
on the commit being checked names the candidate, never its baseline, so the check gives the same
verdict on a commit before and after it is tagged. ``--against`` names the latest release, as the
release workflow does (``release/check.sh api``); it must be a release tag on an ancestor of
``HEAD`` other than ``HEAD``. Without a release before, nothing is compared and the check passes;
the first release defines the API. That holds only when git lists the tags and none is a release
tag: a failure to read ``HEAD`` or to list the tags fails the check, with git's error.

A release tag is ``vX.Y.Z`` or a pre-release ``vX.Y.Z-alpha.N``, ``-beta.N`` or ``-rc.N`` (the
version ``X.Y.ZaN``, ``bN`` or ``rcN`` in ``pyproject.toml``); a pre-release sorts before its
release. The breaking changes since the latest release are reported. When it is a pre-release, which
promises no API, they do not fail the check; the rule is then enforced against the latest final
release in its history, if there is one, so that a pre-release cannot waive the API a final release
promised. A breaking change since a final release is allowed only when the version in
``pyproject.toml`` bumps the major part over the final release's, or, while that release is below
1.0.0, bumps the minor part (semantic versioning treats ``0.y`` minor releases as major ones).
"""

import argparse
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import griffe

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "processgrid"
TAG = re.compile(r"^v(\d+)\.(\d+)\.(\d+)(?:-(alpha|beta|rc)\.(0|[1-9]\d*))?$")
METADATA = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:(a|b|rc)(0|[1-9]\d*))?$")
FINAL = 3
"""The rank of a release; a pre-release ranks below it (``alpha`` 0, ``beta`` 1, ``rc`` 2)."""
RANKS = {"alpha": 0, "a": 0, "beta": 1, "b": 1, "rc": 2}
LETTERS = ("a", "b", "rc")

Version = tuple[int, int, int, int, int]
"""Major, minor, patch, the rank of the pre-release (``FINAL`` for a release) and its number."""


def to_version(match: re.Match[str]) -> Version:
    """Return the version of a matched tag or metadata version."""
    major, minor, patch, label, number = match.groups()
    if label is None:
        return int(major), int(minor), int(patch), FINAL, 0
    return int(major), int(minor), int(patch), RANKS[label], int(number)


def shown(version: Version) -> str:
    """Write the version as ``pyproject.toml`` does."""
    major, minor, patch, rank, number = version
    release = f"{major}.{minor}.{patch}"
    return release if rank == FINAL else f"{release}{LETTERS[rank]}{number}"


class ApiCheckError(Exception):
    """The check cannot run as asked."""


def git(root: Path, *args: str) -> str | None:
    """Run git in ``root`` and return its output, or None when it fails."""
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def git_or_fail(root: Path, what: str, *args: str) -> str:
    """Run git in ``root`` and return its output; fail naming ``what`` and git's error."""
    result = subprocess.run(["git", *args], cwd=root, capture_output=True, text=True, check=False)
    if result.returncode != 0:
        error = result.stderr.strip() or f"exit status {result.returncode}"
        raise ApiCheckError(f"cannot {what}: git {' '.join(args)} failed: {error}")
    return result.stdout.strip()


def tag_version(tag: str) -> Version | None:
    """Return the version a release tag names, or None when ``tag`` is not a release tag."""
    match = TAG.match(tag)
    return None if match is None else to_version(match)


def commit_of(root: Path, ref: str) -> str | None:
    """Return the commit ``ref`` points to, or None when there is no such commit."""
    return git(root, "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")


def previous_release(root: Path) -> tuple[str, Version] | None:
    """Return the highest release tag reachable from HEAD and not on HEAD, or None.

    None means that git listed the tags and none is a release; a failure to read ``HEAD`` or
    to list the tags fails the check instead of passing as a first release.
    """
    head = git_or_fail(root, "read HEAD", "rev-parse", "--verify", "HEAD^{commit}")
    listing = git_or_fail(root, "list the release tags", "tag", "--merged", "HEAD", "--list", "v*")
    releases: list[tuple[Version, str]] = []
    for tag in listing.splitlines():
        version = tag_version(tag)
        if version is None:
            continue
        commit = git_or_fail(
            root, f"read the tag {tag}", "rev-parse", "--verify", f"refs/tags/{tag}^{{commit}}"
        )
        if commit != head:
            releases.append((version, tag))
    if not releases:
        return None
    version, tag = max(releases)
    return tag, version


def named_release(root: Path, tag: str) -> tuple[str, Version]:
    """Return ``tag`` and its version after checking that it can be the previous release."""
    version = tag_version(tag)
    if version is None:
        raise ApiCheckError(
            f"--against {tag!r}: a release tag "
            "v<major>.<minor>.<patch>[-alpha.N|-beta.N|-rc.N] expected"
        )
    commit = commit_of(root, f"refs/tags/{tag}")
    if commit is None:
        raise ApiCheckError(f"--against {tag}: no such tag")
    if commit == commit_of(root, "HEAD"):
        raise ApiCheckError(f"--against {tag}: the tag is on HEAD, the commit being checked")
    if git(root, "merge-base", "--is-ancestor", commit, "HEAD") is None:
        raise ApiCheckError(f"--against {tag}: the tag is not on an ancestor of HEAD")
    return tag, version


def current_version(root: Path) -> Version:
    """Return the version of the project in ``pyproject.toml``."""
    with (root / "pyproject.toml").open("rb") as stream:
        version = str(tomllib.load(stream)["project"]["version"])
    match = METADATA.match(version)
    if match is None:
        raise ApiCheckError(f"cannot read the version {version!r} in pyproject.toml")
    return to_version(match)


def latest_final(root: Path, tag: str, version: Version) -> tuple[str, Version] | None:
    """Return the highest final release in the history of ``tag``, ``tag`` itself included."""
    if version[3] == FINAL:
        return tag, version
    listing = git_or_fail(root, "list the release tags", "tag", "--merged", tag, "--list", "v*")
    finals = [
        (found, name)
        for name in listing.splitlines()
        if (found := tag_version(name)) is not None and found[3] == FINAL
    ]
    if not finals:
        return None
    found, name = max(finals)
    return name, found


def allows_breaking(final: Version, new: Version) -> bool:
    """Tell whether going from the final release ``final`` to ``new`` may break the API."""
    if new[0] != final[0]:
        return new[0] > final[0]
    return final[0] == 0 and new[1] > final[1]


def breaking_since(root: Path, tag: str, current: griffe.Object | griffe.Alias, kind: str) -> int:
    """Print the breaking changes of ``current`` since ``tag`` and return their count."""
    previous = griffe.load_git(PACKAGE, ref=tag, repo=root, search_paths=["src"])
    breakages = list(griffe.find_breaking_changes(previous, current))
    print(f"api: {len(breakages)} breaking change(s) since {tag}, {kind}")
    for breakage in breakages:
        print(breakage.explain())
    return len(breakages)


def check(root: Path, against: str | None) -> int:
    """Compare the API in ``root`` with the releases before it and print the verdict."""
    release = named_release(root, against) if against is not None else previous_release(root)
    if release is None:
        print(
            "api: PASS: no previous release (no release tag "
            "v<major>.<minor>.<patch>[-alpha.N|-beta.N|-rc.N] before HEAD)"
        )
        return 0
    tag, version = release
    final = latest_final(root, tag, version)
    new_version = current_version(root)
    written = shown(new_version)
    current = griffe.load(PACKAGE, search_paths=[root / "src"])
    if final is None or final[0] != tag:
        count = breaking_since(root, tag, current, "the latest release, a pre-release")
        if final is None:
            if count == 0:
                print(f"api: PASS: no breaking change since {tag}")
            else:
                print(
                    f"api: PASS: {count} breaking change(s) since {tag}, allowed: "
                    "no final release before it promises an API"
                )
            return 0
    final_tag, final_version = final
    count = breaking_since(root, final_tag, current, "the latest final release")
    if count == 0:
        print(f"api: PASS: no breaking change since {final_tag}")
        return 0
    if allows_breaking(final_version, new_version):
        print(f"api: PASS: {count} breaking change(s) since {final_tag}, allowed by {written}")
        return 0
    print(
        f"api: FAIL: {count} breaking change(s) since {final_tag}; "
        f"version {written} is not a major bump"
    )
    return 1


def main(argv: list[str], root: Path = ROOT) -> int:
    """Parse the arguments, run the check and return its exit code."""
    parser = argparse.ArgumentParser(
        prog="api_check.py", description="Fail on a breaking change of the public API."
    )
    parser.add_argument(
        "--against", metavar="TAG", help="the latest release before HEAD, such as v1.2.0"
    )
    arguments = parser.parse_args(argv)
    against: str | None = arguments.against
    try:
        return check(root, against)
    except ApiCheckError as error:
        print(f"api: FAIL: {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
