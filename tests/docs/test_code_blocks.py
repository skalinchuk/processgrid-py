"""Every Python and shell block of the user documents runs, and does what the document says.

The markers that a document may put before a block are described in ``tests/docs/blocks.py``.
The test prints how many blocks it ran, wrote and compared, and every block it skipped with the
reason; it fails on a document that is missing or has no block, and when fewer than
``MINIMUM`` blocks run.
"""

from pathlib import Path

import pytest
from tests.docs.blocks import Block, DocumentError, Tally, parse, run_document

ROOT = Path(__file__).resolve().parents[2]
DOCUMENTS = (
    "README.md",
    "llms.txt",
    "docs/getting-started.md",
    "docs/embedded.md",
    "docs/skills.md",
    "docs/cli.md",
    "docs/conformance.md",
    "docs/authoring/README.md",
)
"""The documents whose blocks are run: what a user of the engine reads."""
MINIMUM = 15
QUICKSTART_LINES = 20


def _documents() -> list[str]:
    """Return the documents, those of ``docs/authoring/`` included, each once."""
    authoring = sorted(
        str(path.relative_to(ROOT)) for path in (ROOT / "docs" / "authoring").glob("*.md")
    )
    return list(dict.fromkeys([*DOCUMENTS, *authoring]))


def _blocks(document: str) -> list[Block]:
    path = ROOT / document
    assert path.is_file(), f"{document} is missing"
    return parse(path.read_text(encoding="utf-8"), document)


def test_every_block_runs(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    tally = Tally()
    for number, document in enumerate(_documents()):
        directory = tmp_path / str(number)
        directory.mkdir()
        run_document(_blocks(document), directory, tally)
    with capsys.disabled():
        print(f"\n{tally.summary()}")
    assert not tally.failures, "\n\n".join(tally.failures)
    assert len(tally.run) >= MINIMUM, f"only {len(tally.run)} blocks run, {MINIMUM} expected"


def test_every_document_has_blocks() -> None:
    empty = [document for document in DOCUMENTS[2:] if not _blocks(document)]
    assert not empty, f"documents without a code block: {empty}"


def test_the_quickstart_is_short() -> None:
    text = (ROOT / "README.md").read_text(encoding="utf-8")
    section = text.split("## Quickstart\n", 1)[1].split("\n## ", 1)[0]
    blocks = parse(section, "README.md")
    lines = sum(len(block.text.splitlines()) for block in blocks if not block.output)
    assert blocks, "the quickstart has no code"
    assert lines <= QUICKSTART_LINES, f"the quickstart has {lines} lines of code"


def test_the_authoring_example_is_the_guide(capsys: pytest.CaptureFixture[str]) -> None:
    """Each file that the guide shows is the file of the example, byte for byte."""
    shown = [
        (block, block.file)
        for block in _blocks("docs/authoring/README.md")
        if block.file is not None
    ]
    for block, file in shown:
        on_disk = ROOT / "docs" / "authoring" / file
        assert on_disk.is_file(), f"{block.where}: {file} is not in docs/authoring/"
        assert on_disk.read_text(encoding="utf-8") == block.text, f"{block.where} differs"
    with capsys.disabled():
        print(f"\nauthoring guide: {len(shown)} files shown, each equal to its file")
    assert len(shown) >= 9


# The runner fails on what it should: each seeded fault on its own.

BROKEN_PYTHON = """
```python
raise SystemExit("seeded")
```
"""


def _run(text: str, directory: Path) -> Tally:
    tally = Tally()
    run_document(parse(text, "seeded.md"), directory, tally)
    return tally


def test_a_broken_python_block_fails(tmp_path: Path) -> None:
    tally = _run(BROKEN_PYTHON, tmp_path)
    assert len(tally.run) == 1
    assert len(tally.failures) == 1
    assert "seeded.md:2: exited with 1, not 0" in tally.failures[0]
    assert "seeded" in tally.failures[0]


def test_a_broken_shell_block_fails(tmp_path: Path) -> None:
    tally = _run("```sh\ntrue\nfalse\ntrue\n```\n", tmp_path)
    assert len(tally.failures) == 1
    assert "seeded.md:1: exited with 1, not 0" in tally.failures[0]


def test_an_unexpected_exit_code_fails(tmp_path: Path) -> None:
    tally = _run("<!-- test: exit 1 -->\n```sh\ntrue\n```\n", tmp_path)
    assert "exited with 0, not 1" in tally.failures[0]


def test_an_expected_exit_code_passes(tmp_path: Path) -> None:
    tally = _run("<!-- test: exit 3 -->\n```sh\nexit 3\n```\n", tmp_path)
    assert not tally.failures
    assert len(tally.run) == 1


def test_a_wrong_output_fails(tmp_path: Path) -> None:
    text = "```python\nprint('yes')\n```\n<!-- test: output -->\n```text\nno\n```\n"
    tally = _run(text, tmp_path)
    assert len(tally.compared) == 1
    assert "seeded.md:5: the output of seeded.md:1 differs" in tally.failures[0]


def test_a_right_output_passes(tmp_path: Path) -> None:
    text = "```python\nprint('yes')\n```\n<!-- test: output -->\n```text\nyes\n```\n"
    assert not _run(text, tmp_path).failures


def test_an_output_after_no_run_fails(tmp_path: Path) -> None:
    tally = _run("<!-- test: output -->\n```text\nyes\n```\n", tmp_path)
    assert "follows no block run" in tally.failures[0]


@pytest.mark.parametrize(
    "between",
    [
        "<!-- test: skip it needs the network -->\n```sh\necho yes\n```\n",
        "```yaml\nyes\n```\n",
        "<!-- test: file a.yaml -->\n```yaml\nyes\n```\n",
    ],
)
def test_an_output_after_a_block_not_run_is_not_compared_with_an_earlier_one(
    tmp_path: Path, between: str
) -> None:
    # The output matches the block run before the one that was not run: it is still refused.
    text = "```sh\necho yes\n```\n" + between + "<!-- test: output -->\n```text\nyes\n```\n"
    tally = _run(text, tmp_path)
    assert len(tally.compared) == 1
    assert len(tally.failures) == 1
    assert "an output marker follows no block run" in tally.failures[0]


def test_a_skipped_block_is_not_run_and_is_reported(tmp_path: Path) -> None:
    tally = _run("<!-- test: skip it needs the network -->\n```sh\nfalse\n```\n", tmp_path)
    assert not tally.failures
    assert not tally.run
    assert "skipped seeded.md:2: it needs the network" in tally.summary()


def test_a_file_is_written_before_the_next_block(tmp_path: Path) -> None:
    text = "<!-- test: file a/b.yaml -->\n```yaml\nx: 1\n```\n```sh\ngrep -q 'x: 1' a/b.yaml\n```\n"
    tally = _run(text, tmp_path)
    assert not tally.failures
    assert len(tally.written) == 1
    assert len(tally.run) == 1


def test_a_block_of_another_language_is_not_run(tmp_path: Path) -> None:
    tally = _run("```yaml\nfalse\n```\n```text\nfalse\n```\n", tmp_path)
    assert not tally.run
    assert not tally.failures


@pytest.mark.parametrize(
    ("text", "message"),
    [
        ("<!-- test: skipp x -->\n```sh\ntrue\n```\n", "a test marker that is not known"),
        ("<!-- test: skip -->\n```sh\ntrue\n```\n", "needs its reason"),
        ("<!-- test: file -->\n```sh\ntrue\n```\n", "needs its path"),
        ("<!-- test: exit one -->\n```sh\ntrue\n```\n", "is not a number"),
        ("<!-- test: skip x -->\nprose\n```sh\ntrue\n```\n", "stands before no block"),
        ("text\n<!-- test: skip x -->\n", "stands before no block"),
        ("```sh\ntrue\n", "is not closed"),
    ],
)
def test_a_marker_that_cannot_be_read_fails(text: str, message: str) -> None:
    with pytest.raises(DocumentError, match=message):
        parse(text, "seeded.md")
