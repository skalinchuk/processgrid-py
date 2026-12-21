"""The code blocks of the documents: each is an example that runs, or one of the named commands."""

import os
import re
import subprocess
import sys
from pathlib import Path

from tests.unit.release import unpack

ROOT = Path(__file__).resolve().parents[2]
EXAMPLES = ROOT / "examples" / "quotes"


def blocks(document: str, language: str) -> list[str]:
    """Return the code blocks of ``language`` in ``document``."""
    text = (ROOT / document).read_text(encoding="utf-8")
    return re.findall(rf"^```{language}\n(.*?)^```$", text, flags=re.MULTILINE | re.DOTALL)


def test_the_example_of_getting_started_is_the_one_that_runs() -> None:
    """The tests of the engine run the two programs of ``examples/quotes``."""
    assert (EXAMPLES / "quote.py").read_text() in blocks("docs/getting-started.md", "python")
    yaml = blocks("docs/getting-started.md", "yaml")
    assert (EXAMPLES / "package" / "processes" / "quote.yaml").read_text() in yaml
    assert (EXAMPLES / "package" / "processgrid.yaml").read_text() in yaml


def test_the_commands_of_the_worked_example_run(tmp_path: Path) -> None:
    """``pg validate`` and ``pg run`` as the command line reference writes them, beside the worked
    packages."""
    (commands,) = [
        each for each in blocks("docs/cli.md", "sh") if "packages/sample-reception" in each
    ]
    unpack("examples/packages", tmp_path / "packages")
    (tmp_path / "tests").symlink_to(ROOT / "tests")
    path = f"{Path(sys.executable).parent}{os.pathsep}{os.environ['PATH']}"
    done = subprocess.run(  # noqa: S603 - the text of our own document
        ["/bin/sh", "-e", "-c", commands],
        cwd=tmp_path,
        env={**os.environ, "PATH": path},
        capture_output=True,
        text=True,
        check=False,
    )
    assert (done.returncode, done.stderr) == (0, "")
    first, second = done.stdout.splitlines()
    assert first == "documents 19, errors 0, warnings 0, infos 0"
    assert '"requestNumber": "LR-2026-00103"' in second


def test_the_architecture_names_what_exists() -> None:
    """Its tables of ports and of modules of the runtime are complete."""
    from processgrid import ports  # noqa: PLC0415 - read for its names alone

    text = (ROOT / "docs" / "architecture.md").read_text(encoding="utf-8")
    modules = {path.stem for path in (ROOT / "src/processgrid/runtime").glob("*.py")}
    runtime = text.partition("### The embedded runtime")[2].partition("### Authoring")[0]
    named = set(re.findall(r"`(\w+)`", "".join(re.findall(r"^\| (`.*?) \|", runtime, re.M))))
    assert named == modules - {"__init__", "instants", "jsondata", "expressions", "failures"}
    protocols = {
        name for name in ports.__all__ if getattr(getattr(ports, name), "_is_protocol", False)
    }
    table = text.partition("### Ports")[2].partition("### Adapters")[0]
    assert set(re.findall(r"^\| `(\w+)` \|", table, re.M)) == protocols
