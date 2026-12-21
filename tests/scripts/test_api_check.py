"""The API check picks the previous release, never the candidate, as its baseline."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

from api_check import PACKAGE, main

COMPATIBLE = "def area(width: int, height: int = 1) -> int:\n    return width * height\n"
BREAKING = "def area(width: int, height: int) -> int:\n    return width * height\n"


def git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


def commit(root: Path, version: str, source: str, message: str) -> None:
    (root / "pyproject.toml").write_text(
        f'[project]\nname = "probe"\nversion = "{version}"\n', encoding="utf-8"
    )
    (root / "src" / PACKAGE / "__init__.py").write_text(source, encoding="utf-8")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A project released as v0.1.0, then changed incompatibly as 0.1.1 (not a major bump)."""
    (tmp_path / "src" / PACKAGE).mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "0.1.0", COMPATIBLE, "feat: area")
    git(tmp_path, "tag", "v0.1.0")
    commit(tmp_path, "0.1.1", BREAKING, "fix: require the height")
    return tmp_path


def verdict(capsys: pytest.CaptureFixture[str]) -> str:
    return capsys.readouterr().out.strip().splitlines()[-1]


def test_a_breaking_change_fails_before_the_candidate_is_tagged(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([], repo) == 1
    assert verdict(capsys).startswith("api: FAIL: 1 breaking change(s) since v0.1.0")


def test_a_tag_on_the_candidate_does_not_become_its_baseline(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "tag", "v0.1.1")
    assert main([], repo) == 1
    assert verdict(capsys).startswith("api: FAIL: 1 breaking change(s) since v0.1.0")


def test_the_named_previous_release_is_the_baseline(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "tag", "v0.1.1")
    assert main(["--against", "v0.1.0"], repo) == 1
    assert verdict(capsys).startswith("api: FAIL: 1 breaking change(s) since v0.1.0")


def test_a_major_bump_allows_the_breaking_change(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "0.2.0", BREAKING, "chore: release 0.2.0")
    git(repo, "tag", "v0.2.0")
    assert main(["--against", "v0.1.0"], repo) == 0
    assert verdict(capsys) == "api: PASS: 1 breaking change(s) since v0.1.0, allowed by 0.2.0"


def test_a_pre_release_is_the_baseline_and_promises_no_api(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "src" / PACKAGE).mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "0.1.0a1", COMPATIBLE, "feat: area")
    git(tmp_path, "tag", "v0.1.0-alpha.1")
    commit(tmp_path, "0.1.0a2", BREAKING, "fix: require the height")
    assert main([], tmp_path) == 0
    assert (
        verdict(capsys)
        == "api: PASS: 1 breaking change(s) since v0.1.0-alpha.1, allowed by 0.1.0a2"
    )
    git(tmp_path, "tag", "v0.1.0-rc.1")
    commit(tmp_path, "0.1.0", BREAKING, "chore: release 0.1.0")
    assert main([], tmp_path) == 0
    assert verdict(capsys) == "api: PASS: no breaking change since v0.1.0-rc.1"


def test_a_release_sorts_after_its_pre_releases(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(repo, "tag", "v0.1.0-rc.2", "HEAD~1")
    git(repo, "tag", "v0.1.0-beta.10", "HEAD~1")
    assert main([], repo) == 1
    assert verdict(capsys).startswith("api: FAIL: 1 breaking change(s) since v0.1.0;")


@pytest.mark.parametrize("tag", ["v0.1.0-dev.1", "v0.1.0-alpha.01", "v0.1.0-alpha", "v0.1.0a1"])
def test_a_tag_with_another_label_is_no_release(
    repo: Path, capsys: pytest.CaptureFixture[str], tag: str
) -> None:
    git(repo, "tag", tag, "HEAD~1")
    assert main(["--against", tag], repo) == 1
    assert verdict(capsys) == (
        f"api: FAIL: --against {tag!r}: a release tag "
        "v<major>.<minor>.<patch>[-alpha.N|-beta.N|-rc.N] expected"
    )


def test_a_version_that_is_not_pep_440_normal_fails(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    commit(repo, "0.1.1-alpha.1", BREAKING, "chore: a version in another form")
    assert main([], repo) == 1
    assert verdict(capsys) == "api: FAIL: cannot read the version '0.1.1-alpha.1' in pyproject.toml"


def test_a_compatible_change_passes(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    commit(repo, "0.1.2", COMPATIBLE, "fix: default the height again")
    git(repo, "tag", "v0.1.2")
    assert main(["--against", "v0.1.0"], repo) == 0
    assert verdict(capsys) == "api: PASS: no breaking change since v0.1.0"


@pytest.mark.parametrize(
    ("against", "reason"),
    [
        ("v0.1.1", "the tag is on HEAD, the commit being checked"),
        ("v9.9.9", "no such tag"),
        ("release-1", "a release tag v<major>.<minor>.<patch>[-alpha.N|-beta.N|-rc.N] expected"),
        ("v0.0.9", "the tag is not on an ancestor of HEAD"),
    ],
)
def test_a_baseline_that_is_not_a_previous_release_is_rejected(
    repo: Path, capsys: pytest.CaptureFixture[str], against: str, reason: str
) -> None:
    git(repo, "tag", "v0.1.1")
    git(repo, "checkout", "-q", "--orphan", "other")
    commit(repo, "0.0.9", COMPATIBLE, "feat: unrelated history")
    git(repo, "tag", "v0.0.9")
    git(repo, "checkout", "-q", "main")
    assert main(["--against", against], repo) == 1
    assert reason in verdict(capsys)


def test_the_first_release_has_nothing_to_compare(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "src" / PACKAGE).mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "0.1.0", COMPATIBLE, "feat: area")
    git(tmp_path, "tag", "v0.1.0")
    assert main([], tmp_path) == 0
    assert verdict(capsys).startswith("api: PASS: no previous release")


def test_a_history_without_head_fails_naming_the_git_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    git(tmp_path, "init", "-q", "-b", "main")
    assert main([], tmp_path) == 1
    shown = verdict(capsys)
    assert shown.startswith("api: FAIL: cannot read HEAD: git rev-parse")
    assert "Needed a single revision" in shown


def test_a_failure_to_list_the_tags_fails_naming_the_git_error(
    repo: Path,
    tmp_path_factory: pytest.TempPathFactory,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A git that reads HEAD but cannot list the tags, as with a damaged or unreadable ref store.
    real = shutil.which("git")
    assert real is not None
    shim = tmp_path_factory.mktemp("bin") / "git"
    shim.write_text(
        "#!/bin/sh\n"
        'if [ "$1" = tag ]; then echo "fatal: cannot list the tags" >&2; exit 128; fi\n'
        f'exec "{real}" "$@"\n',
        encoding="utf-8",
    )
    shim.chmod(0o755)
    monkeypatch.setenv("PATH", f"{shim.parent}{os.pathsep}{os.environ['PATH']}")
    assert main([], repo) == 1
    assert verdict(capsys) == (
        "api: FAIL: cannot list the release tags: git tag --merged HEAD --list v* failed: "
        "fatal: cannot list the tags"
    )


def test_no_release_tag_is_the_first_release(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "src" / PACKAGE).mkdir(parents=True)
    git(tmp_path, "init", "-q", "-b", "main")
    commit(tmp_path, "0.1.0", COMPATIBLE, "feat: area")
    git(tmp_path, "tag", "release-candidate")
    assert main([], tmp_path) == 0
    assert verdict(capsys).startswith("api: PASS: no previous release")
