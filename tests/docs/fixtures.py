"""The setups that a block of a document may name: ``<!-- test: setup <name> -->``.

Each prepares what a block needs and returns the place where it, and the blocks after it in the
document, run. None reaches the network: what they install comes from this working tree and from
uv's cache.

- ``install``: a new virtual environment, first on ``PATH`` and without the environment of the
  tests, in which ``pip`` installs only from the wheel and source distribution built from this
  working tree (``PIP_NO_INDEX``, ``PIP_FIND_LINKS``). The run-time dependencies of ``uv.lock`` are
  installed in it first by ``uv sync``, at their locked versions and hashes, so that ``pip`` has
  the package alone to install; the later blocks of the document run with that environment's
  Python.
- ``clone``: a copy of the working tree of this repository (the files git tracks, and the new
  ones it does not ignore), in which the later blocks run, as in a clone.
- ``worked-example``: the packages of the worked example of the pinned specification release in
  ``packages/``, from the archive that ``PROCESSGRID_SPEC_ARCHIVE`` names, and the recordings of
  this repository in ``tests/``.
"""

import os
import shutil
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

from tests.docs.blocks import Place, Setup
from tests.unit.release import unpack

ROOT = Path(__file__).resolve().parents[2]


def _run(command: list[str], cwd: Path, extra: dict[str, str] | None = None) -> None:
    environment = {**os.environ, "UV_OFFLINE": "1", **(extra or {})}
    done = subprocess.run(  # noqa: S603 - the tools of this repository
        command, cwd=cwd, env=environment, capture_output=True, text=True, check=False
    )
    assert done.returncode == 0, f"{' '.join(command)}: {done.stdout}{done.stderr}"


class Setups:
    """The setups, with a directory for what they share: the built distribution."""

    def __init__(self, scratch: Path) -> None:
        """Keep what the setups make below ``scratch``."""
        self.scratch = scratch
        self._distribution: Path | None = None
        self._environments = 0

    def named(self) -> dict[str, Setup]:
        """Return the setups by their names."""
        return {
            "install": self.install,
            "clone": self.clone,
            "worked-example": self.worked_example,
        }

    def distribution(self) -> Path:
        """Build the wheel and the source distribution of this working tree once."""
        if self._distribution is None:
            out = self.scratch / "dist"
            _run(["uv", "build", "--quiet", "--out-dir", str(out)], ROOT)
            wheels, sources = list(out.glob("*.whl")), list(out.glob("*.tar.gz"))
            assert (len(wheels), len(sources)) == (1, 1), f"built {sorted(out.iterdir())}"
            self._distribution = out
        return self._distribution

    def install(self, place: Place) -> Place:
        """Make a new virtual environment whose pip installs from the built distribution."""
        distribution = self.distribution()
        self._environments += 1
        venv = self.scratch / f"environment-{self._environments}"
        _run([sys.executable, "-m", "venv", str(venv)], self.scratch)
        # uv sync installs the locked versions from uv.lock, checking their hashes, with what
        # syncing the tests' own environment left in uv's cache. An offline "uv pip install" of
        # an exported requirements file would also need the registry's index in that cache,
        # which a fresh cache, as in CI, does not have.
        _run(
            [
                "uv", "sync", "--locked", "--quiet", "--no-dev", "--no-install-project",
                "--python", str(venv / "bin" / "python"),
            ],
            ROOT,
            {"UV_PROJECT_ENVIRONMENT": str(venv)},
        )  # fmt: skip
        environment = dict(place.environment)
        tests = str(Path(sys.executable).parent)
        rest = [part for part in os.environ.get("PATH", "").split(os.pathsep) if part != tests]
        environment["PATH"] = os.pathsep.join([str(venv / "bin"), *rest])
        environment["VIRTUAL_ENV"] = str(venv)
        environment["PIP_NO_INDEX"] = "1"
        environment["PIP_FIND_LINKS"] = str(distribution)
        environment["PIP_DISABLE_PIP_VERSION_CHECK"] = "1"
        return replace(place, environment=environment, python=str(venv / "bin" / "python"))

    def clone(self, place: Place) -> Place:
        """Copy the working tree of this repository, and run the later blocks in the copy."""
        listing = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],  # noqa: S607
            cwd=ROOT,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
        copy = place.directory / "clone"
        for name in filter(None, listing.split("\0")):
            source = ROOT / name
            if source.is_file():
                target = copy / name
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source, target)
        assert (copy / "pyproject.toml").is_file(), "the copy has no pyproject.toml"
        environment = dict(place.environment)
        environment.pop("VIRTUAL_ENV", None)
        environment.pop("UV_PROJECT_ENVIRONMENT", None)
        return replace(place, directory=copy, environment=environment)

    def worked_example(self, place: Place) -> Place:
        """Put the worked packages and this repository's recordings beside the blocks."""
        unpack("examples/packages", place.directory / "packages")
        (place.directory / "tests").symlink_to(ROOT / "tests")
        return place
