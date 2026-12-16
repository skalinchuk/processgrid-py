"""The sessions that test mutants keep their temporary files apart from every other session's."""

import os
import shutil
import subprocess
import sys
from pathlib import Path

CONFTEST = Path(__file__).resolve().parents[1] / "conftest.py"

SESSIONS = """
import pytest

for _ in range(2):
    assert pytest.main(["-q", "-p", "no:cacheprovider", "test_it.py"]) == 0
"""


def run_sessions(directory: Path, mutant: str) -> list[Path]:
    """Run two sessions in one process and return what is left in their temporary root."""
    directory.mkdir()
    shared = directory / "shared"
    shared.mkdir()
    shutil.copy(CONFTEST, directory)
    (directory / "test_it.py").write_text("def test_it(tmp_path):\n    assert tmp_path.is_dir()\n")
    environment = {
        **os.environ,
        "PYTEST_DEBUG_TEMPROOT": str(shared),
        "MUTANT_UNDER_TEST": mutant,
    }
    done = subprocess.run(
        [sys.executable, "-c", SESSIONS],
        cwd=directory,
        env=environment,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stdout + done.stderr
    return list(shared.iterdir())


def test_a_session_that_tests_a_mutant_leaves_the_shared_directory_alone(tmp_path: Path) -> None:
    assert run_sessions(tmp_path / "mutant", "processgrid.core.x_f__mutmut_1") == []
    assert len(run_sessions(tmp_path / "plain", "")) == 1
