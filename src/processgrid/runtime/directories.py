"""Reading the directory of a package from the disk."""

import os
import stat
from pathlib import Path

from processgrid.core.validator import Link
from processgrid.core.validator.world import File


class PathError(Exception):
    """A path cannot be read as what it is named for; the message says why, for a person."""


def read_directory(directory: Path) -> tuple[dict[str, File], frozenset[str]]:
    """Return every file under ``directory`` by its path from it, and the paths of its directories.

    A path has ``/`` between its segments. A directory is returned whether or not it holds a file.
    A hidden entry, whose name begins with ``.``, is left out with everything under it.
    """
    files: dict[str, File] = {}
    directories: set[str] = set()
    pending = [(directory, "")]
    while pending:
        folder, prefix = pending.pop()
        try:
            entries = list(folder.iterdir())
        except OSError as error:
            raise PathError(f"cannot read the directory {folder}: {error.strerror}") from error
        for path in entries:
            if path.name.startswith("."):
                continue
            relative = prefix + path.name
            mode = path.lstat().st_mode
            if stat.S_ISLNK(mode):
                # Path.readlink would drop a leading ./ of the target, which is kept as written.
                files[relative] = Link(os.readlink(path))  # noqa: PTH115
            elif stat.S_ISDIR(mode):
                directories.add(relative)
                pending.append((path, relative + "/"))
            elif stat.S_ISREG(mode):
                files[relative] = read_file(path)
    return files, frozenset(directories)


def read_file(path: Path) -> bytes:
    """Return the bytes of the file at ``path``."""
    try:
        return path.read_bytes()
    except OSError as error:
        raise PathError(f"cannot read the file {path}: {error.strerror}") from error
