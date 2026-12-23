"""`scripts/verify.sh build` builds and probes the wheel on a runner whose uv cache is empty.

The first tag of the project is released from a copy of this repository's working tree, with no
version tag before it, and a uv cache that starts empty: the release's API check has no earlier
release to compare with, and the build check must install the run-time dependencies of the wheel
from the lock before it imports the wheel. Both reach the package index, so the test is marked
``network`` and runs only with ``pytest -m network``.
"""

import os
import shutil
import subprocess
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _tag() -> str:
    """Return the release tag of the version in ``pyproject.toml`` (``0.1.0a1`` is ``-alpha.1``)."""
    with (ROOT / "pyproject.toml").open("rb") as stream:
        version = str(tomllib.load(stream)["project"]["version"])
    for letter, label in (("rc", "rc"), ("a", "alpha"), ("b", "beta")):
        release, found, number = version.partition(letter)
        if found:
            return f"v{release}-{label}.{number}"
    return f"v{version}"


def _git(root: Path, *args: str) -> None:
    subprocess.run(
        ["git", "-c", "user.name=T", "-c", "user.email=t@example.invalid", *args],
        cwd=root,
        check=True,
        capture_output=True,
    )


@pytest.fixture
def first_release(tmp_path: Path) -> Path:
    """A repository of one commit, the working tree of this one, tagged as its first release."""
    listing = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    root = tmp_path / "repository"
    for name in filter(None, listing.split("\0")):
        source = ROOT / name
        if source.is_file():
            target = root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
    _git(root, "init", "-q", "-b", "main")
    _git(root, "add", "-A")
    _git(root, "commit", "-q", "--no-verify", "-m", "feat: the first release")
    _git(root, "tag", _tag())
    return root


def _run(root: Path, cache: Path, *command: str) -> subprocess.CompletedProcess[str]:
    environment = {key: value for key, value in os.environ.items() if not key.startswith("UV_")}
    environment.pop("VIRTUAL_ENV", None)
    environment["UV_CACHE_DIR"] = str(cache)
    return subprocess.run(
        command, cwd=root, env=environment, capture_output=True, text=True, check=False
    )


@pytest.mark.network
def test_the_first_tag_builds_and_probes_the_wheel_with_an_empty_cache(
    first_release: Path, tmp_path: Path
) -> None:
    cache = tmp_path / "uv-cache"
    cache.mkdir()
    tag = _tag()
    api = _run(first_release, cache, "release/check.sh", "api", tag)
    assert api.returncode == 0, api.stdout + api.stderr
    assert f"{tag} is the first release" in api.stdout
    build = _run(first_release, cache, "scripts/verify.sh", "build")
    assert build.returncode == 0, build.stdout + build.stderr
    assert "wheel imports processgrid with" in build.stdout
    assert build.stdout.splitlines()[-1] == "build: PASS"
