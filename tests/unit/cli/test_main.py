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
from tests.unit.validator.manifests import environment, package, process, skill

from processgrid import _spec, checking
from processgrid.cli import main as command
from processgrid.cli.main import main
from processgrid.cli.report import dump_json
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
    run       run a process of a package inside the command
    version   show the versions of the engine and of the specification

options:
  -h, --help  show this help message and exit
""",
    (
        "run",
    ): """usage: pg run [-h] --input FILE [--responses FILE] [--answers FILE] [--environment NAME]
              PACKAGE PROCESS

Run a process of a package inside the command, with recorded responses in place of models and of
skills in other languages, and the answers of people from a file. The packages it depends on are
read from the directories of their names beside it.

positional arguments:
  PACKAGE             the directory of the package
  PROCESS             the name of the process, or name@version

options:
  -h, --help          show this help message and exit
  --input FILE        the input of the process, JSON or YAML
  --responses FILE    what models and skills of other runtimes answer
  --answers FILE      what people answer and approve
  --environment NAME  the environment of the package that the run has, when the package has
                      several
""",
    ("validate",): """usage: pg validate [-h] [--json] PATH [PATH ...]

Validate package directories and manifest files together, without running them. Name every package
of a dependency graph. The rules that depend on what the engine supports (runtimes, providers,
currencies) are not checked by this command.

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


def _manifest(path: Path, value: JsonValue) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(dump_json(value), encoding="utf-8")


def _codes(out: str) -> list[tuple[JsonValue, ...]]:
    return sorted((d["code"], d["source"]) for d in _diagnostics(out) if isinstance(d, dict))


def test_a_descriptor_linked_inside_the_package_is_read_and_reported(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "lab" / "conf" / "package.json", package())
    (tmp_path / "lab" / "processgrid.yaml").symlink_to("conf/package.json")
    _manifest(tmp_path / "lab" / "s.yaml", skill())
    code, out, err = _run(capsys, "validate", "--json", "lab")
    assert (code, err) == (1, "")
    assert _codes(out) == [("PGV072", "lab/processgrid.yaml")]


def test_a_descriptor_linked_outside_the_package_exits_with_two(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "real-descriptor.yaml", package())
    (tmp_path / "linked").mkdir()
    (tmp_path / "linked" / "processgrid.yaml").symlink_to("../real-descriptor.yaml")
    _manifest(tmp_path / "linked" / "s.yaml", skill())
    assert _run(capsys, "validate", "linked") == (
        2,
        "",
        "pg validate: the descriptor linked/processgrid.yaml is neither a regular file of the"
        " package nor a symbolic link to one inside it\n",
    )


def test_a_manifest_file_beside_a_package_sees_the_same_from_any_directory(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _manifest(tmp_path / "lab" / "processgrid.yaml", package())
    _manifest(tmp_path / "lab" / "s.yaml", skill())
    _manifest(tmp_path / "out" / "p.yaml", process())
    monkeypatch.chdir(tmp_path)
    code, out, _ = _run(capsys, "validate", "--json", "lab", "out/p.yaml")
    assert (code, _codes(out)) == (1, [("PGV015", "out/p.yaml")])
    monkeypatch.chdir(tmp_path / "lab")
    code, out, _ = _run(capsys, "validate", "--json", ".", "../out/p.yaml")
    assert (code, _codes(out)) == (1, [("PGV015", "../out/p.yaml")])
    code, out, _ = _run(capsys, "validate", "--json", ".", str(tmp_path / "out" / "p.yaml"))
    assert (code, _codes(out)) == (1, [("PGV015", f"{tmp_path.as_posix()}/out/p.yaml")])


def test_a_manifest_file_alone_says_what_it_does_not_check(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Its types in files are not read, which standard error says: no diagnostic is a pass."""
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "s.yaml", skill(input_type={"$ref": "types/vial.schema.json"}))
    (tmp_path / "types").mkdir()
    (tmp_path / "types" / "vial.schema.json").write_text('{"type": "integer"}')
    _manifest(tmp_path / "p.yaml", process())
    note = (
        "pg validate: s.yaml refers to files that are not read, since it is named outside a"
        " package; what depends on them is not checked: types/vial.schema.json\n"
    )
    assert _run(capsys, "validate", "--json", "s.yaml", "p.yaml") == (0, "[]\n", note)
    assert _run(capsys, "validate", "p.yaml")[2] == ""
    _manifest(tmp_path / "processgrid.yaml", package())
    code, out, err = _run(capsys, "validate", "--json", ".")
    assert (code, _codes(out), err) == (1, [("PGV021", "p.yaml")], "")


def test_a_descriptor_named_as_a_manifest_file_makes_no_package(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "out" / "processgrid.yaml", package("out", dependencies={"x": "^1"}))
    _manifest(tmp_path / "out" / "s.yaml", skill())
    _manifest(tmp_path / "out" / "p.yaml", process())
    _manifest(tmp_path / "lab" / "processgrid.yaml", package())
    # Outside every package, the process sees the skill beside it, as any loose manifest does; the
    # descriptor describes no package, so its dependency is not resolved (no PGV068), and with the
    # files of a package given it is a Package manifest that is no descriptor (PGV065).
    code, out, _ = _run(
        capsys, "validate", "--json", "lab", "out/processgrid.yaml", "out/s.yaml", "out/p.yaml"
    )
    assert (code, _codes(out)) == (
        1,
        [("PGV021", "out/p.yaml"), ("PGV065", "out/processgrid.yaml")],
    )


def test_a_file_name_that_is_not_utf8_is_written_escaped(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    _manifest(tmp_path / "processgrid.yaml", package())
    (tmp_path / os.fsdecode(b"\xff.yaml")).write_bytes(b"kind: Skill\n")
    code, out, err = _run(capsys, "validate", str(tmp_path))
    assert (code, err) == (1, "")
    source = f"{tmp_path.as_posix()}/\\xff.yaml"
    lines = out.splitlines()
    assert lines[0].startswith(f"{source}#: PGS")
    code, out, err = _run(capsys, "validate", "--json", str(tmp_path))
    assert (code, err) == (1, "")
    assert {str(d["source"]) for d in _diagnostics(out) if isinstance(d, dict)} == {source}


def test_a_path_that_is_not_utf8_is_refused_escaped(
    capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    missing = os.fsdecode(bytes(tmp_path) + b"/\xfe")
    assert _run(capsys, "validate", missing) == (
        2,
        "",
        f"pg validate: {tmp_path}/\\xfe does not exist\n",
    )


def test_an_unexpected_failure_exits_with_two_and_says_why(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    def broken(*_: object) -> list[object]:
        raise RuntimeError("broken \udcff")

    monkeypatch.setattr(command, "validate", broken)
    (tmp_path / "a.yaml").write_bytes(b"a: 1\n")
    assert _run(capsys, "validate", str(tmp_path / "a.yaml")) == (
        2,
        "",
        "pg validate: unexpected failure: RuntimeError: broken \\xff\n",
    )


def test_hidden_files_of_a_package_are_not_validated(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "lab" / "processgrid.yaml", package())
    _manifest(tmp_path / "lab" / "s.yaml", skill())
    (tmp_path / "lab" / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / "lab" / ".github" / "workflows" / "ci.yaml").write_bytes(b"on: push\njobs: {}\n")
    (tmp_path / "lab" / ".venv").mkdir()
    (tmp_path / "lab" / ".venv" / "python").symlink_to("/usr/bin/python3")
    assert _run(capsys, "validate", "lab") == (
        0,
        "documents 2, errors 0, warnings 0, infos 0\n",
        "",
    )


def test_a_package_inside_another_is_a_misplaced_descriptor(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "lab" / "processgrid.yaml", package())
    _manifest(tmp_path / "lab" / "s.yaml", skill())
    _manifest(tmp_path / "lab" / "sub" / "processgrid.yaml", package("sub"))
    # The process beside the nested descriptor belongs to lab, so it sees the skill of lab: its
    # call resolves, and only its input, which it does not give, is wrong (PGV021, not PGV015).
    _manifest(tmp_path / "lab" / "sub" / "p.yaml", process())
    code, out, _ = _run(capsys, "validate", "--json", "lab")
    assert (code, _codes(out)) == (
        1,
        [("PGV021", "lab/sub/p.yaml"), ("PGV065", "lab/sub/processgrid.yaml")],
    )


def test_an_environment_in_place_of_the_descriptor_exits_with_two(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "lab" / "processgrid.yaml", environment())
    assert _run(capsys, "validate", "lab") == (
        2,
        "",
        "pg validate: the descriptor lab/processgrid.yaml is a manifest of the kind Environment,"
        " not a Package\n",
    )
    # The same manifest given as a file is an environment like any other.
    assert _run(capsys, "validate", "--json", "lab/processgrid.yaml") == (0, "[]\n", "")


def test_a_descriptor_without_a_known_kind_is_reported_with_its_package(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "lab" / "processgrid.yaml", {**package(), "kind": "Pakcage"})
    _manifest(tmp_path / "lab" / "s.yaml", skill())
    _manifest(tmp_path / "p.yaml", process())
    code, out, _ = _run(capsys, "validate", "--json", "lab", "p.yaml")
    found = _codes(out)
    assert code == 1
    assert {str(c)[:3] for c, source in found if source == "lab/processgrid.yaml"} == {"PGS"}
    # The skill stays in the package, so the process outside it does not see the skill.
    assert [f for f in found if f[1] != "lab/processgrid.yaml"] == [("PGV015", "p.yaml")]


@pytest.mark.parametrize(
    ("files", "codes"),
    [
        ((), []),
        (("schemas/.keep",), []),
        (("schemas/a.json",), []),
        (None, [("PGV066", "lab/processgrid.yaml")]),
    ],
)
def test_a_listed_directory_exists_whatever_it_holds(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    files: tuple[str, ...] | None,
    codes: list[tuple[str, str]],
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "lab" / "processgrid.yaml", package(manifests=["schemas"]))
    if files is not None:
        (tmp_path / "lab" / "schemas").mkdir()
        for name in files:
            (tmp_path / "lab" / name).write_bytes(b"{}")
    code, out, _ = _run(capsys, "validate", "--json", "lab")
    assert (code, _codes(out)) == (int(bool(codes)), codes)


def test_a_loose_package_manifest_is_reported_alone_and_beside_a_package(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.chdir(tmp_path)
    _manifest(tmp_path / "loose.yaml", package("loose"))
    _manifest(tmp_path / "lab" / "processgrid.yaml", package())
    for paths in (["loose.yaml"], ["loose.yaml", "lab"]):
        code, out, _ = _run(capsys, "validate", "--json", *paths)
        assert (code, _codes(out)) == (1, [("PGV065", "loose.yaml")])


LABEL_DESK = Path(__file__).resolve().parents[3] / "docs" / "authoring" / "label-desk"


@pytest.mark.parametrize(
    ("export", "expected"),
    [
        ("print-label", (0, list[tuple[JsonValue, ...]]())),
        (
            "no-such-process",
            (1, [("PGV069", "desk/processgrid.yaml", "/spec/exports/processes/0")]),
        ),
    ],
)
def test_a_package_directory_is_validated_as_its_files_are(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    export: str,
    expected: tuple[int, list[tuple[JsonValue, ...]]],
) -> None:
    """The command reads the descriptor from the directory; given as a file, it is read alike."""
    files: dict[str, JsonValue] = {}
    for path in sorted(LABEL_DESK.rglob("*")):
        if path.is_file():
            text = path.read_text(encoding="utf-8")
            if path.name == "processgrid.yaml":
                text = text.replace("      - print-label", f"      - {export}")
            files[f"desk/{path.relative_to(LABEL_DESK).as_posix()}"] = text
            target = tmp_path / "desk" / path.relative_to(LABEL_DESK)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
    monkeypatch.chdir(tmp_path)
    code, out, err = _run(capsys, "validate", "--json", "desk")
    found = [
        (d["code"], d["source"], d["pointer"]) for d in _diagnostics(out) if isinstance(d, dict)
    ]
    assert (code, found, err) == (*expected, "")
    checked = checking.validate({"manifests": {}, "files": files})
    listed = checked["diagnostics"]
    assert isinstance(listed, list)
    assert [(d["code"], d["source"], d["pointer"]) for d in listed if isinstance(d, dict)] == found
