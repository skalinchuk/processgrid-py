"""The command line ``pg``: its commands, their output and their exit codes.

The worked packages of the specification come from the release archive that the environment
variable ``PROCESSGRID_SPEC_ARCHIVE`` names; the tests that need them fail without it. The invalid
packages are worlds of the static corpus (``tests/corpus/static/``), written to a directory.
"""

import os
import tarfile
from importlib import metadata
from pathlib import Path

import pytest
from tests.unit.cli.disk import entry, schema_errors, write

from processgrid import _spec
from processgrid.cli.main import main
from processgrid.core._json import JsonValue
from processgrid.core.documents import Parsed, read_json

ENVIRONMENT = "PROCESSGRID_SPEC_ARCHIVE"
PACKAGES = ("sample-reception", "lab-records")
"""The worked packages of the specification, in ``examples/packages/`` of its release."""

INVALID = (
    "static-pgv019-template-missing",
    "static-pgv020-template-not-utf8",
    "static-pgv038-port-above-maximum",
    "static-pgv050-package-not-a-dependency",
    "static-pgv066-listed-path-missing",
    "static-pgv068-no-version-satisfies",
    "static-pgv070-two-dependencies-export-scale",
    "static-pgv072-link-in-package",
    "static-pgv075-package-digest-wrong",
    "static-pgv107-line-not-json",
)
"""Worlds of the static corpus that are invalid packages: files, links, bytes, dependencies."""


def _run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str, str]:
    code = main(list(argv))
    captured = capsys.readouterr()
    return code, captured.out, captured.err


def _diagnostics(out: str) -> list[JsonValue]:
    """Return the diagnostics of ``--json`` output, each checked against the diagnostic schema."""
    assert schema_errors(out) == []
    reading = read_json(out.encode())
    assert isinstance(reading, Parsed)
    assert isinstance(reading.value, list)
    return reading.value


@pytest.fixture(scope="module")
def examples(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Return the directory of the worked packages, unpacked from the release archive."""
    named = os.environ.get(ENVIRONMENT)
    if not named:
        pytest.fail(f"{ENVIRONMENT} names no specification archive; set it to the pinned release")
    top = f"processgrid-spec-{_spec.spec_version()}/examples/packages/"
    directory = tmp_path_factory.mktemp("packages")
    with tarfile.open(named, "r:gz") as archive:
        for member in archive.getmembers():
            if member.isfile() and member.name.startswith(top):
                extracted = archive.extractfile(member)
                assert extracted is not None
                target = directory / member.name[len(top) :]
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(extracted.read())
    assert sorted(path.name for path in directory.iterdir()) == sorted(PACKAGES)
    return directory


def test_the_worked_packages_are_valid_as_json(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, examples: Path
) -> None:
    monkeypatch.chdir(examples)
    assert _run(capsys, "validate", "--json", *PACKAGES) == (0, "[]\n", "")


def test_the_worked_packages_are_valid_for_a_reader(
    capsys: pytest.CaptureFixture[str], examples: Path
) -> None:
    code, out, err = _run(capsys, "validate", *(str(examples / name) for name in PACKAGES))
    assert (code, err) == (0, "")
    assert out == "documents 19, errors 0, warnings 0, infos 0\n"


def test_a_package_without_the_packages_it_depends_on_is_invalid(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, examples: Path
) -> None:
    monkeypatch.chdir(examples)
    code, out, err = _run(capsys, "validate", "--json", "sample-reception")
    assert (code, err) == (1, "")
    found = {(d["code"], d["source"]) for d in _diagnostics(out) if isinstance(d, dict)}
    assert ("PGV068", "sample-reception/processgrid.yaml") in found


@pytest.mark.parametrize("identifier", INVALID)
def test_an_invalid_package_gives_the_expected_diagnostics(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    identifier: str,
) -> None:
    case = entry(identifier)
    given, expect = case["given"], case["expect"]
    assert isinstance(given, dict)
    assert isinstance(expect, dict)
    monkeypatch.chdir(tmp_path)
    paths = write(given, tmp_path)
    code, out, err = _run(capsys, "validate", "--json", *paths)
    assert (code, err) == (1, "")
    expected = expect["diagnostics"]
    assert isinstance(expected, list)

    def where(found: list[JsonValue]) -> list[tuple[JsonValue, ...]]:
        return sorted(
            tuple(d.get(key) for key in ("code", "source", "pointer", "severity"))
            for d in found
            if isinstance(d, dict)
        )

    assert where(_diagnostics(out)) == where(expected)


def test_an_invalid_package_is_told_line_by_line(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    given = entry("static-pgv072-link-in-package")["given"]
    assert isinstance(given, dict)
    monkeypatch.chdir(tmp_path)
    code, out, err = _run(capsys, "validate", *write(given, tmp_path))
    assert (code, err) == (1, "")
    lines = out.splitlines()
    assert len(lines) == 2
    assert lines[0].startswith("processgrid.yaml#: PGV072 error: ")
    assert lines[1] == "documents 1, errors 1, warnings 0, infos 0"


def test_warnings_alone_exit_with_zero(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    case = entry("static-pgv089-unused-variable")
    given = case["given"]
    assert isinstance(given, dict)
    monkeypatch.chdir(tmp_path)
    code, out, err = _run(capsys, "validate", "--json", *write(given, tmp_path))
    found = _diagnostics(out)
    assert (code, err) == (0, "")
    assert [(d["code"], d["severity"]) for d in found if isinstance(d, dict)] == [
        ("PGV089", "warning")
    ]


def test_a_missing_path_exits_with_two_and_says_why(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    missing = tmp_path / "missing"
    assert _run(capsys, "validate", "--json", str(missing)) == (
        2,
        "",
        f"pg validate: {missing} does not exist\n",
    )


def test_an_unreadable_directory_exits_with_two(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    (tmp_path / "processgrid.yaml").write_bytes(b"kind: Package\n")
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        code, out, err = _run(capsys, "validate", str(tmp_path))
    finally:
        locked.chmod(0o700)
    assert (code, out) == (2, "")
    assert err == f"pg validate: cannot read the directory {locked}: Permission denied\n"


@pytest.mark.parametrize(
    "argv",
    [[], ["validate"], ["validate", "--json"], ["validate", "--yaml", "x"], ["check", "x"]],
)
def test_a_usage_error_exits_with_two(capsys: pytest.CaptureFixture[str], argv: list[str]) -> None:
    with pytest.raises(SystemExit) as stopped:
        main(argv)
    assert stopped.value.code == 2
    assert capsys.readouterr().err.startswith("usage: pg ")


def test_the_version_names_the_engine_and_the_pinned_specification(
    capsys: pytest.CaptureFixture[str],
) -> None:
    digest = _spec.manifest()["archiveSha256"]
    assert isinstance(digest, str)
    assert len(digest) == 64
    assert _run(capsys, "version") == (
        0,
        f"processgrid {metadata.version('processgrid')}\n"
        f"specification {_spec.spec_version()}\n"
        f"specification archive sha256 {digest}\n",
        "",
    )


def test_the_arguments_of_the_process_are_read_by_default(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("sys.argv", ["pg", "version"])
    assert main() == 0
    assert capsys.readouterr().out.startswith("processgrid ")


HELP: dict[tuple[str, ...], str] = {
    (): """usage: pg [-h] COMMAND ...

The command line of the ProcessGrid engine.

positional arguments:
  COMMAND
    validate  validate package directories and manifest files together
    version   show the versions of the engine and of the specification

options:
  -h, --help  show this help message and exit
""",
    ("validate",): """usage: pg validate [-h] [--json] PATH [PATH ...]

Validate package directories and manifest files together, without running them. Name every package
of a dependency graph.

positional arguments:
  PATH        a package directory or a manifest file

options:
  -h, --help  show this help message and exit
  --json      write the diagnostics as a JSON array
""",
    ("version",): """usage: pg version [-h]

Show the versions of the engine and of the specification it implements.

options:
  -h, --help  show this help message and exit
""",
}
"""What ``--help`` tells a reader about ``pg`` and each command, on a terminal 100 columns wide."""


@pytest.mark.parametrize("command", list(HELP))
def test_the_help_describes_each_command_and_argument(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, command: tuple[str, ...]
) -> None:
    monkeypatch.setenv("COLUMNS", "100")
    with pytest.raises(SystemExit) as stopped:
        main([*command, "--help"])
    assert stopped.value.code == 0
    assert capsys.readouterr().out == HELP[command]
