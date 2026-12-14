"""The entry point of ``pg``: the parser of the command line and its two commands.

- ``pg validate [--json] PATH...`` validates package directories and manifest files together
  (``processgrid.cli.reading``) and writes their diagnostics to standard output. It exits with
  ``0`` when no diagnostic is an error, ``1`` when one is, and ``2`` when the paths cannot be read,
  with the reason on standard error.
- ``pg version`` writes the version of the engine, the version of the specification it implements
  and the SHA-256 of that specification's release archive, as the data the package ships records.

A usage error (an unknown command or option, no path) exits with ``2`` as ``argparse`` does.
"""

import argparse
import sys
from collections.abc import Sequence
from importlib import metadata

from processgrid import _spec
from processgrid.cli.reading import PathError, read_world
from processgrid.cli.report import as_json, line, summary
from processgrid.core.validator import validate

DISTRIBUTION = "processgrid"
"""The name of the distribution whose version ``pg version`` writes."""

VALID = 0
INVALID = 1
FAILED = 2
"""The exit codes: no error found, an error found, the command could not be carried out."""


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
        "running them. Name every package of a dependency graph.",
    )
    checking.add_argument(
        "--json", action="store_true", help="write the diagnostics as a JSON array"
    )
    checking.add_argument(
        "paths", nargs="+", metavar="PATH", help="a package directory or a manifest file"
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
        print(f"pg validate: {error}", file=sys.stderr)
        return FAILED
    diagnostics = validate(world, _spec.schema_set())
    if as_array:
        print(as_json(diagnostics))
    else:
        for diagnostic in diagnostics:
            print(line(diagnostic))
        print(summary(diagnostics, len(world.documents)))
    if any(diagnostic.severity == "error" for diagnostic in diagnostics):
        return INVALID
    return VALID


def run_version() -> int:
    """Write the versions of the engine and the specification; return ``0``."""
    print(f"processgrid {metadata.version(DISTRIBUTION)}")
    print(f"specification {_spec.spec_version()}")
    print(f"specification archive sha256 {_spec.manifest()['archiveSha256']}")
    return VALID


def main(argv: Sequence[str] | None = None) -> int:
    """Run ``pg`` with the arguments ``argv`` (by default those of the process); return its code."""
    arguments = parser().parse_args(argv)
    if arguments.command == "version":
        return run_version()
    return run_validate(arguments.paths, as_array=arguments.json)
