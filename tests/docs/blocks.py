"""The fenced code blocks of the user documents, and how each is run.

A document is read from the top. Every fenced block whose language is ``python`` or a shell
(``sh``, ``bash``, ``shell``) is code, and every block of code is run, in a working directory of
the document's own that starts empty; the blocks of a document run in order, so a later block sees
what an earlier one wrote. A block of ``yaml``, ``json`` or ``text`` is shown, not run; a block of
another language, or of none, is an error, so that code cannot hide under a language that is not
run. A ``text`` block that holds a command of this project (``pg``, ``pip``, ``uv``, ``python``,
``git`` or a script of the repository) must write it as syntax, with a placeholder (``<check>``,
``[--json]``, ``PATH``): a command without one can be run, and belongs in a block of code.

HTML comments on the lines just before a block change what is done with it:

- ``<!-- test: file <path> -->`` writes the block to ``<path>`` in the working directory before
  the blocks after it run. A Python or shell block with it is run too, as that file.
- ``<!-- test: setup <name> -->`` prepares what the block needs before it runs, and the blocks
  after it in the document run in what it prepared; ``tests/docs/fixtures.py`` names each setup.
- ``<!-- test: job <workflow> <job> -->`` does not run the block here: the job ``<job>`` of
  ``.github/workflows/<workflow>`` runs it, its commands as ``run`` steps, one after the other, and
  the test fails unless it does. It is for a block that runs every check, which a test must not.
- ``<!-- test: exit <code> -->`` expects the block to exit with ``<code>``; by default ``0``.
- ``<!-- test: output -->`` marks a block as the standard output of the block just before it,
  which must be run and must write exactly that.

There is no marker that leaves a block of code untested. A comment of another form, or one before no
block, is an error, so a mistyped one cannot hide a block.
"""

import os
import re
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

import yaml

PYTHON = frozenset({"python"})
SHELL = frozenset({"sh", "bash", "shell"})
SHOWN = frozenset({"yaml", "json", "text"})
"""The languages of the blocks that are shown and not run."""
WORKFLOWS = Path(__file__).resolve().parents[2] / ".github" / "workflows"
TIMEOUT = 300
"""Seconds a block may take."""

_FENCE = re.compile(r"^(?P<indent>[ ]*)(?P<fence>```+|~~~+)(?P<info>.*)$")
_MARKER = re.compile(r"^<!--\s*test:\s*(?P<what>\w+)\s*(?P<argument>.*?)\s*-->$")
_KINDS = frozenset({"file", "setup", "job", "exit", "output"})
_COMMAND = re.compile(
    r"^(?:pg|pip|uv|python3?|git|(?:scripts|release|security|conformance)/\S+)(?:\s|$)"
)
_PLACEHOLDER = re.compile(r"<[^>]+>|\[[^\]]+\]|\b[A-Z][A-Z_]{2,}\b")


class DocumentError(Exception):
    """A document whose markers cannot be read."""


@dataclass(frozen=True, slots=True)
class Block:
    """One fenced block of a document, with what its markers say."""

    document: str
    line: int
    """The line of the opening fence, from 1."""
    language: str
    text: str
    file: str | None = None
    setup: str | None = None
    job: tuple[str, str] | None = None
    exit: int = 0
    output: bool = False

    @property
    def code(self) -> bool:
        """Whether the block is code."""
        return self.language in PYTHON | SHELL

    @property
    def runs(self) -> bool:
        """Whether the block is code that is run here, not by a job of CI."""
        return self.code and self.job is None

    @property
    def commands(self) -> list[str]:
        """The command lines of a shell block: without blank lines, comments and indentation."""
        lines = (line.split(" #", 1)[0].strip() for line in self.text.splitlines())
        return [line for line in lines if line and not line.startswith("#")]

    @property
    def where(self) -> str:
        """The place of the block, for a message."""
        return f"{self.document}:{self.line}"


@dataclass(slots=True)
class Tally:
    """What was done with the blocks of the documents."""

    run: list[Block] = field(default_factory=list[Block])
    linked: list[Block] = field(default_factory=list[Block])
    written: list[Block] = field(default_factory=list[Block])
    compared: list[Block] = field(default_factory=list[Block])
    failures: list[str] = field(default_factory=list[str])

    def summary(self) -> str:
        """Say what was counted, one line for each block that a job of CI runs."""
        python = sum(block.language in PYTHON for block in self.run)
        lines = [
            f"code blocks: {len(self.run)} run ({python} Python, {len(self.run) - python} shell), "
            f"{len(self.linked)} run by a job of CI, {len(self.written)} written as files, "
            f"{len(self.compared)} outputs compared, {len(self.failures)} failed"
        ]
        lines += [
            f"  {block.where}: run by the job {block.job[1]} of {block.job[0]}"
            for block in self.linked
            if block.job is not None
        ]
        return "\n".join(lines)


def _marker(line: str, document: str, number: int) -> tuple[str, str]:
    found = _MARKER.match(line.strip())
    if found is not None and found["what"] == "skip":
        raise DocumentError(
            f"{document}:{number}: no block is skipped: run it, have a job of CI run it, "
            "or write a command with placeholders in a text block"
        )
    if found is None or found["what"] not in _KINDS:
        raise DocumentError(f"{document}:{number}: a test marker that is not known: {line!r}")
    return found["what"], found["argument"]


def _block(document: str, line: int, language: str, text: str, marks: dict[str, str]) -> Block:
    where = f"{document}:{line}"
    if language not in PYTHON | SHELL | SHOWN:
        raise DocumentError(
            f"{where}: a block of the language {language or '(none)'!r}; a block is code "
            f"({', '.join(sorted(PYTHON | SHELL))}) and is run, or is shown "
            f"({', '.join(sorted(SHOWN))})"
        )
    for kind in ("file", "setup"):
        if kind in marks and not marks[kind]:
            raise DocumentError(f"{where}: a {kind} marker needs its {_ARGUMENTS[kind]}")
    job = marks.get("job")
    named = tuple(job.split()) if job is not None else None
    if named is not None and len(named) != 2:  # a workflow and a job
        raise DocumentError(f"{where}: a job marker needs its workflow and its job")
    if (job is not None or "setup" in marks) and language not in PYTHON | SHELL:
        raise DocumentError(
            f"{where}: a setup or job marker stands before a block that is not code"
        )
    if job is not None and language not in SHELL:
        raise DocumentError(f"{where}: a job of CI runs shell commands, not {language}")
    if job is not None and "setup" in marks:
        raise DocumentError(f"{where}: a block run by a job of CI needs no setup here")
    if language == "text" and "output" not in marks:
        for each in text.splitlines():
            command = each.strip()
            if _COMMAND.match(command) and not _PLACEHOLDER.search(command):
                raise DocumentError(
                    f"{where}: the text block holds the command {command!r}, which can run: "
                    "put it in a block of code, or write its syntax with a placeholder"
                )
    code = marks.get("exit", "0")
    if not code.isdigit():
        raise DocumentError(f"{where}: the exit code {code!r} is not a number")
    return Block(
        document,
        line,
        language,
        text,
        file=marks.get("file"),
        setup=marks.get("setup"),
        job=(named[0], named[1]) if named is not None else None,
        exit=int(code),
        output="output" in marks,
    )


_ARGUMENTS = {"file": "path", "setup": "name"}


def parse(text: str, document: str) -> list[Block]:
    """Return the fenced blocks of ``text`` with their markers."""
    blocks: list[Block] = []
    marks: dict[str, str] = {}
    marked_at = 0
    lines = text.splitlines()
    index = 0
    while index < len(lines):
        line = lines[index]
        number = index + 1
        opening = _FENCE.match(line)
        if line.lstrip().startswith("<!--") and "test:" in line:
            what, argument = _marker(line, document, number)
            marks[what] = argument
            marked_at = marked_at or number
        elif opening is not None:
            fence = opening["fence"]
            language = opening["info"].strip().split(" ")[0].lower()
            end = index + 1
            indent = len(opening["indent"])
            while end < len(lines) and not lines[end].strip().startswith(fence):
                end += 1
            if end == len(lines):
                raise DocumentError(f"{document}:{number}: a fenced block is not closed")
            body = "".join(each[indent:] + "\n" for each in lines[index + 1 : end])
            blocks.append(_block(document, number, language, body, marks))
            marks, marked_at = {}, 0
            index = end
        elif line.strip() and marks:
            raise DocumentError(f"{document}:{marked_at}: a test marker stands before no block")
        index += 1
    if marks:
        raise DocumentError(f"{document}:{marked_at}: a test marker stands before no block")
    return blocks


@dataclass(frozen=True, slots=True)
class Place:
    """Where the blocks of a document run: the directory, the environment and the Python."""

    directory: Path
    environment: dict[str, str]
    python: str

    @classmethod
    def start(cls, directory: Path) -> "Place":
        """Return the place of the first block: that of the tests, with their interpreter first.

        uv never reaches the network from a block: the tests run offline.
        """
        environment = dict(os.environ)
        scripts = str(Path(sys.executable).parent)
        environment["PATH"] = os.pathsep.join([scripts, environment.get("PATH", "")])
        environment.pop("PYTHONPATH", None)
        environment["UV_OFFLINE"] = "1"
        return cls(directory, environment, sys.executable)


Setup = Callable[[Place], Place]
"""Prepare what a block needs, and return the place where it and the blocks after it run."""


def _execute(block: Block, place: Place, script: Path) -> subprocess.CompletedProcess[str]:
    if block.language in PYTHON:
        command = [place.python, str(script)]
    else:
        command = ["bash", "-eu", "-o", "pipefail", str(script)]
    return subprocess.run(  # noqa: S603 - the commands of the documents of this repository
        command,
        cwd=place.directory,
        env=place.environment,
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )


def _mapping(value: object) -> dict[str, object]:
    """Return a YAML mapping with its keys as text, or an empty one for any other value."""
    if not isinstance(value, dict):
        return {}
    # cast: a YAML mapping holds YAML values, each checked where it is used.
    return {str(key): item for key, item in cast("dict[object, object]", value).items()}


def job_problem(block: Block, workflows: Path = WORKFLOWS) -> str | None:
    """Say why the job that a block names does not run its commands, or return ``None``.

    The job must have ``run`` steps whose command lines, one after the other, are the block's, and
    none of those steps may be allowed to fail.
    """
    assert block.job is not None
    workflow, name = block.job
    path = workflows / workflow
    if not path.is_file():
        return f"{block.where}: the workflow {workflow} does not exist"
    loaded: object = yaml.safe_load(path.read_text(encoding="utf-8"))
    job = _mapping(_mapping(loaded).get("jobs")).get(name)
    steps = _mapping(job).get("steps")
    if not isinstance(steps, list):
        return f"{block.where}: the workflow {workflow} has no job {name} with steps"
    lines: list[tuple[str, bool]] = []
    # cast: a YAML sequence holds YAML values, each checked below.
    for step in map(_mapping, cast("list[object]", steps)):
        script = step.get("run")
        if isinstance(script, str):
            tolerant = bool(step.get("continue-on-error")) or "if" in step
            run = Block(block.document, block.line, "sh", script)
            lines += [(command, tolerant) for command in run.commands]
    wanted = block.commands
    for start in range(len(lines) - len(wanted) + 1):
        window = lines[start : start + len(wanted)]
        if [command for command, _ in window] == wanted:
            if any(tolerant for _, tolerant in window):
                return f"{block.where}: the job {name} of {workflow} may skip or ignore a command"
            return None
    return (
        f"{block.where}: the job {name} of {workflow} does not run the commands of the block, "
        f"one after the other: {wanted}"
    )


def _prepare(
    block: Block, name: str, place: Place, setups: dict[str, Setup], tally: Tally
) -> Place | None:
    """Run the setup ``name`` of ``block``; count its failure and return ``None`` if it fails."""
    setup = setups.get(name)
    if setup is None:
        tally.failures.append(f"{block.where}: no setup is named {name!r}")
        return None
    try:
        return setup(place)
    except (OSError, subprocess.SubprocessError, AssertionError) as error:
        tally.failures.append(f"{block.where}: the setup {name} failed: {error}")
        return None


def _compare(
    block: Block,
    previous: subprocess.CompletedProcess[str] | None,
    previous_block: Block | None,
    tally: Tally,
) -> None:
    """Compare an output block with what the block run just before it wrote."""
    tally.compared.append(block)
    if previous is None or previous_block is None:
        tally.failures.append(f"{block.where}: an output marker follows no block run")
    elif previous.stdout != block.text:
        tally.failures.append(
            f"{block.where}: the output of {previous_block.where} differs from it:\n"
            f"{previous.stdout}"
        )


def run_document(
    blocks: list[Block],
    directory: Path,
    tally: Tally,
    setups: dict[str, Setup] | None = None,
) -> None:
    """Run the blocks of one document in ``directory``, counting them in ``tally``."""
    place = Place.start(directory)
    previous: subprocess.CompletedProcess[str] | None = None
    previous_block: Block | None = None
    for block in blocks:
        if block.output:
            _compare(block, previous, previous_block, tally)
            continue
        if block.setup is not None:
            prepared = _prepare(block, block.setup, place, setups or {}, tally)
            if prepared is None:
                previous, previous_block = None, None
                continue
            place = prepared
        if block.file is not None:
            target = place.directory / block.file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(block.text, encoding="utf-8")
            tally.written.append(block)
        if block.job is not None:
            tally.linked.append(block)
            problem = job_problem(block)
            if problem is not None:
                tally.failures.append(problem)
        if not block.runs:
            # An output marker after a block that was not run has no output to be compared with,
            # whatever ran before it.
            previous, previous_block = None, None
            continue
        script = (
            place.directory / block.file
            if block.file is not None
            else place.directory
            / f".block-{block.line}{'.py' if block.language in PYTHON else '.sh'}"
        )
        if block.file is None:
            script.write_text(block.text, encoding="utf-8")
        tally.run.append(block)
        try:
            completed = _execute(block, place, script)
        except subprocess.TimeoutExpired:
            tally.failures.append(f"{block.where}: did not end within {TIMEOUT} seconds")
            previous, previous_block = None, None
            continue
        if completed.returncode != block.exit:
            tally.failures.append(
                f"{block.where}: exited with {completed.returncode}, not {block.exit}\n"
                f"--- stdout\n{completed.stdout}--- stderr\n{completed.stderr}"
            )
        previous, previous_block = completed, block
