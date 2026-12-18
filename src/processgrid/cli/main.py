"""The entry point of ``pg``: the parser of the command line and its commands.

- ``pg validate [--json] PATH...`` validates package directories and manifest files together
  (``processgrid.cli.reading``) and writes their diagnostics to standard output. It exits with
  ``0`` when no diagnostic is an error, ``1`` when one is, and ``2`` when the paths cannot be read,
  with the reason on standard error. A manifest file named by itself has no files of a package, so
  what its types and prompts keep in files is not checked: each such manifest is named on standard
  error, with the files. The rules that depend on what the engine supports (the
  runtimes of code, the providers of models, the currencies of cost) are not checked by the
  command, until it can say what the engine supports.
- ``pg run PACKAGE PROCESS --input FILE`` runs a process of the package in the directory
  ``PACKAGE`` inside the command, and writes its output to standard output as JSON, or
  ``{"error": ...}`` with its typed failure. No model is called and nobody is asked:
  ``--responses FILE`` holds what models answered and what skills of other runtimes returned, and
  ``--answers FILE`` what people decide (``processgrid.cli.recordings``). It exits with ``0`` when
  the process completed; with ``1`` when the run failed or was cancelled, or when the package or
  the process is not valid, with the diagnostics on standard error; and with ``2`` when nothing was
  run for another reason: a file that cannot be read, a process that does not exist, an input that
  is not of its type.
- ``pg version`` writes the version of the engine, the version of the specification it implements
  and the SHA-256 of that specification's release archive, as the data the package ships records.

A usage error (an unknown command or option, no path) exits with ``2`` as ``argparse`` does, and
so does an unexpected failure inside the command, with its reason on standard error: ``1`` always
means an error in the manifests or a failure of the process.
"""

import argparse
import sys
from collections.abc import Sequence
from importlib import metadata

from processgrid import _spec
from processgrid.cli.reading import PathError, read_world
from processgrid.cli.recordings import read_recordings, read_value
from processgrid.cli.report import as_json, dump_json, line, printable, summary
from processgrid.cli.running import run_process
from processgrid.core.validator import accept, validate
from processgrid.core.validator.bundling import files_not_given
from processgrid.engine import InvalidInputError
from processgrid.runtime.deployment import InvalidPackageError
from processgrid.runtime.executor import EngineError

DISTRIBUTION = "processgrid"
"""The name of the distribution whose version ``pg version`` writes."""

VALID = 0
INVALID = 1
FAILED = 2
"""The exit codes: no error, an error found or a process that failed, nothing carried out."""


def parser() -> argparse.ArgumentParser:
    """Return the parser of the command line."""
    top = argparse.ArgumentParser(
        prog="pg", description="The command line of the ProcessGrid engine."
    )
    commands = top.add_subparsers(dest="command", required=True, metavar="COMMAND")
    checking = commands.add_parser(
        "validate",
        help="validate package directories and manifest files together",
        description="Validate package directories and manifest files together, without "
        "running them. Name every package of a dependency graph. The rules that depend on what "
        "the engine supports (runtimes, providers, currencies) are not checked by this command.",
    )
    checking.add_argument(
        "--json", action="store_true", help="write the diagnostics as a JSON array"
    )
    checking.add_argument(
        "paths", nargs="+", metavar="PATH", help="a package directory or a manifest file"
    )
    running = commands.add_parser(
        "run",
        help="run a process of a package inside the command",
        description="Run a process of a package inside the command, with recorded responses in "
        "place of models and of skills in other languages, and the answers of people from a file. "
        "The packages it depends on are read from the directories of their names beside it.",
    )
    running.add_argument("package", metavar="PACKAGE", help="the directory of the package")
    running.add_argument(
        "process", metavar="PROCESS", help="the name of the process, or name@version"
    )
    running.add_argument(
        "--input", required=True, metavar="FILE", help="the input of the process, JSON or YAML"
    )
    running.add_argument(
        "--responses", metavar="FILE", help="what models and skills of other runtimes answer"
    )
    running.add_argument("--answers", metavar="FILE", help="what people answer and approve")
    running.add_argument(
        "--environment",
        metavar="NAME",
        help="the environment of the package that the run has, when the package has several",
    )
    commands.add_parser(
        "version",
        help="show the versions of the engine and of the specification",
        description="Show the versions of the engine and of the specification it implements.",
    )
    return top


def run_validate(paths: Sequence[str], *, as_array: bool) -> int:
    """Validate ``paths`` together, write the diagnostics and return the exit code."""
    try:
        world = read_world(paths)
    except PathError as error:
        print(printable(f"pg validate: {error}"), file=sys.stderr)
        return FAILED
    schemas = _spec.schema_set()
    diagnostics = validate(world, schemas)
    for source, files in files_not_given(accept(world, schemas)[0]):
        # Nothing is wrong as far as it is checked, so a reader must be told how far that is.
        note = f"pg validate: {source} refers to files that are not read, since it is named"
        note += f" outside a package; what depends on them is not checked: {', '.join(files)}"
        print(printable(note), file=sys.stderr)
    if as_array:
        print(as_json(diagnostics))
    else:
        for diagnostic in diagnostics:
            print(line(diagnostic))
        print(summary(diagnostics, len(world.documents)))
    if any(diagnostic.severity == "error" for diagnostic in diagnostics):
        return INVALID
    return VALID


def run_run(arguments: argparse.Namespace) -> int:
    """Run a process, write its output or its failure as JSON, and return the exit code."""
    try:
        given = read_value(arguments.input)
        recordings = read_recordings(arguments.responses, arguments.answers)
        completed, result = run_process(
            arguments.package, arguments.process, given, arguments.environment, recordings
        )
    except InvalidPackageError as refused:
        for diagnostic in refused.diagnostics:
            print(line(diagnostic), file=sys.stderr)
        return INVALID
    except (PathError, LookupError, InvalidInputError, EngineError) as error:
        print(printable(f"pg run: {error}"), file=sys.stderr)
        return FAILED
    print(dump_json(result))
    return VALID if completed else INVALID


def run_version() -> int:
    """Write the versions of the engine and the specification; return ``0``."""
    print(f"processgrid {metadata.version(DISTRIBUTION)}")
    print(f"specification {_spec.spec_version()}")
    print(f"specification archive sha256 {_spec.manifest()['archiveSha256']}")
    return VALID


def main(argv: Sequence[str] | None = None) -> int:
    """Run ``pg`` with the arguments ``argv`` (by default those of the process); return its code."""
    arguments = parser().parse_args(argv)
    try:
        if arguments.command == "version":
            return run_version()
        if arguments.command == "run":
            return run_run(arguments)
        return run_validate(arguments.paths, as_array=arguments.json)
    except Exception as error:
        # Any failure of the command itself exits with 2: 1 means an error in the manifests or a
        # failure of the process.
        reason = f"pg {arguments.command}: unexpected failure: {type(error).__name__}: {error}"
        print(printable(reason), file=sys.stderr)
        return FAILED
