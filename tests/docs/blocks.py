"""The fenced code blocks of the user documents, and how each is run.

A document is read from the top. Every fenced block whose language is ``python`` or a shell
(``sh``, ``bash``, ``shell``) is run, in a working directory of the document's own that starts
empty; the blocks of a document run in order, so a later block sees what an earlier one wrote.
HTML comments on the lines just before a block change what is done with it:

- ``<!-- test: file <path> -->`` writes the block to ``<path>`` in the working directory before
  the blocks after it run. A Python or shell block with it is run too, as that file.
- ``<!-- test: skip <reason> -->`` does not run the block; the reason is reported.
- ``<!-- test: exit <code> -->`` expects the block to exit with ``<code>``; by default ``0``.
- ``<!-- test: output -->`` marks a block as the standard output of the block just before it,
  which must be run and must write exactly that.

A block of another language without a comment (YAML, JSON, plain text) is shown, not run. A comment
of another form, or one before no block, is an error, so a mistyped one cannot hide a block.
"""

import os
import re
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

PYTHON = frozenset({"python"})
SHELL = frozenset({"sh", "bash", "shell"})
TIMEOUT = 300
"""Seconds a block may take."""

_FENCE = re.compile(r"^(?P<indent>[ ]*)(?P<fence>```+|~~~+)(?P<info>.*)$")
_MARKER = re.compile(r"^<!--\s*test:\s*(?P<what>\w+)\s*(?P<argument>.*?)\s*-->$")
_KINDS = frozenset({"file", "skip", "exit", "output"})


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
    skip: str | None = None
    exit: int = 0
    output: bool = False

    @property
    def runs(self) -> bool:
        """Whether the block is code that is run."""
        return self.language in PYTHON | SHELL and self.skip is None

    @property
    def where(self) -> str:
        """The place of the block, for a message."""
        return f"{self.document}:{self.line}"


@dataclass(slots=True)
class Tally:
    """What was done with the blocks of the documents."""

    run: list[Block] = field(default_factory=list[Block])
    skipped: list[Block] = field(default_factory=list[Block])
    written: list[Block] = field(default_factory=list[Block])
    compared: list[Block] = field(default_factory=list[Block])
    failures: list[str] = field(default_factory=list[str])

    def summary(self) -> str:
        """Say what was counted, one line for each skipped block."""
        python = sum(block.language in PYTHON for block in self.run)
        lines = [
            f"code blocks: {len(self.run)} run ({python} Python, {len(self.run) - python} shell), "
            f"{len(self.skipped)} skipped, {len(self.written)} written as files, "
            f"{len(self.compared)} outputs compared, {len(self.failures)} failed"
        ]
        lines += [f"  skipped {block.where}: {block.skip}" for block in self.skipped]
        return "\n".join(lines)


def _marker(line: str, document: str, number: int) -> tuple[str, str]:
    found = _MARKER.match(line.strip())
    if found is None or found["what"] not in _KINDS:
        raise DocumentError(f"{document}:{number}: a test marker that is not known: {line!r}")
    return found["what"], found["argument"]


def _block(document: str, line: int, language: str, text: str, marks: dict[str, str]) -> Block:
    if "skip" in marks and not marks["skip"]:
        raise DocumentError(f"{document}:{line}: a skipped block needs its reason")
    if "file" in marks and not marks["file"]:
        raise DocumentError(f"{document}:{line}: a file marker needs its path")
    code = marks.get("exit", "0")
    if not code.isdigit():
        raise DocumentError(f"{document}:{line}: the exit code {code!r} is not a number")
    return Block(
        document,
        line,
        language,
        text,
        file=marks.get("file"),
        skip=marks.get("skip"),
        exit=int(code),
        output="output" in marks,
    )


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


def _environment() -> dict[str, str]:
    """Return the environment of a block: that of the tests, with their interpreter first."""
    environment = dict(os.environ)
    scripts = str(Path(sys.executable).parent)
    environment["PATH"] = os.pathsep.join([scripts, environment.get("PATH", "")])
    environment.pop("PYTHONPATH", None)
    return environment


def _execute(block: Block, directory: Path, script: Path) -> subprocess.CompletedProcess[str]:
    if block.language in PYTHON:
        command = [sys.executable, str(script)]
    else:
        command = ["bash", "-eu", "-o", "pipefail", str(script)]
    return subprocess.run(  # noqa: S603 - the commands of the documents of this repository
        command,
        cwd=directory,
        env=_environment(),
        capture_output=True,
        text=True,
        timeout=TIMEOUT,
        check=False,
    )


def run_document(blocks: list[Block], directory: Path, tally: Tally) -> None:
    """Run the blocks of one document in ``directory``, counting them in ``tally``."""
    previous: subprocess.CompletedProcess[str] | None = None
    previous_block: Block | None = None
    for block in blocks:
        if block.output:
            tally.compared.append(block)
            if previous is None or previous_block is None:
                tally.failures.append(f"{block.where}: an output marker follows no block run")
            elif previous.stdout != block.text:
                tally.failures.append(
                    f"{block.where}: the output of {previous_block.where} differs from it:\n"
                    f"{previous.stdout}"
                )
            continue
        if block.file is not None:
            target = directory / block.file
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(block.text, encoding="utf-8")
            tally.written.append(block)
        if block.skip is not None:
            tally.skipped.append(block)
        if not block.runs:
            # An output marker after a block that was not run has no output to be compared with,
            # whatever ran before it.
            previous, previous_block = None, None
            continue
        script = (
            directory / block.file
            if block.file is not None
            else directory / f".block-{block.line}{'.py' if block.language in PYTHON else '.sh'}"
        )
        if block.file is None:
            script.write_text(block.text, encoding="utf-8")
        tally.run.append(block)
        try:
            completed = _execute(block, directory, script)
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
