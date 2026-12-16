"""Reading the paths named on the command line into the world of static validation.

A path is a package directory or a manifest file:

- A **package directory** holds the descriptor ``processgrid.yaml`` at its root. Every entry under
  it, at any depth, is a file of the package: a regular file by its bytes and a symbolic link by
  its target, never followed. An entry that is neither (a named pipe, a socket, a device) is not a
  file of the package and is left out. An entry whose name begins with ``.`` is not read, nor
  anything under it: a file with a segment of its path that begins with ``.``, such as
  ``.git/config``, is neither covered by the digest of the package nor one of its manifests, so
  it is not a file of the package. Which files are manifests is decided by the descriptor, as
  ``World.from_packages`` does; a descriptor that is a symbolic link is read from the regular
  file it leads to inside the package, and one that leads elsewhere cannot be read.
- A **manifest file** is read as one document of manifests, outside every package given, whatever
  its name: it belongs to no package even when its path lies inside a package directory.

Each document and file is named by the path it was reached by, written with ``/`` and without
``.`` or ``..`` segments that can be removed: the root of the package named ``.`` is the empty name,
so its files are named by their paths from it. These names are the sources of the diagnostics.

The packages of a dependency graph are named together: a package depends on another by its name
and a range, and where a package is found is not the specification's to say, so nothing is looked
for beyond the paths named. The files of the packages are the whole of **P** when a package is
named; with manifest files alone, **P** is not given.

A path that does not exist, a directory whose descriptor cannot be read or is a manifest of another
kind, an entry that cannot be read and a file named twice are failures of the command, not
diagnostics of a manifest: ``PathError``. Files are told apart by their real absolute paths, so a
file is named twice by a relative and an absolute path, or by a symbolic link and its target.
"""

import os
import stat
from collections.abc import Iterable, Mapping
from pathlib import Path

from processgrid.core.validator import Document, Link, World
from processgrid.core.validator.world import DESCRIPTOR, File


class PathError(Exception):
    """The paths cannot be validated; the message says why, for the person who named them."""


def name_of(path: str) -> str:
    """Return the name of the document or root reached by ``path``: ``/`` between segments."""
    name = Path(os.path.normpath(path)).as_posix()
    return "" if name == "." else name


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


class _Once:
    """The files read so far, each by its real absolute path, to refuse one named twice."""

    def __init__(self) -> None:
        self._seen: dict[str, str] = {}

    def add(self, name: str, *identities: str) -> None:
        """Hold the file shown as ``name`` by its ``identities``; refuse it when one is known."""
        for identity in identities:
            first = self._seen.get(identity)
            if first is not None:
                also = "" if first == name else f", also as {first}"
                raise PathError(
                    f"the file {name} is named twice{also}; name each package and file once"
                )
        self._seen.update(dict.fromkeys(identities, name))


def read_world(paths: Iterable[str]) -> World:
    """Return the world of the package directories and manifest files at ``paths``."""
    packages: dict[str, Mapping[str, File]] = {}
    documents: list[Document] = []
    directories: dict[str, frozenset[str]] = {}
    once = _Once()
    for text in paths:
        path = Path(text)
        name = name_of(text)
        if path.is_dir():
            contents, below = read_directory(path)
            if DESCRIPTOR not in contents:
                raise PathError(f"the directory {text} is not a package: it has no {DESCRIPTOR}")
            real = os.path.realpath(path)
            # A package named twice names its files twice. A link of it is a file of its own.
            for relative in contents:
                shown = f"{name}/{relative}" if name else relative
                once.add(shown, f"{real}/{relative}")
            packages[name] = contents
            directories[name] = below
        elif path.is_file():
            documents.append(Document(name, read_file(path)))
            # A link is both the entry named, which a package may hold, and the file it leads to.
            entry = f"{os.path.realpath(path.parent)}/{path.name}"
            once.add(name, entry, os.path.realpath(path))
        elif path.exists():
            raise PathError(f"{text} is neither a directory nor a regular file")
        else:
            raise PathError(f"{text} does not exist")
    if not packages:
        return World(tuple(documents), outside=frozenset(document.name for document in documents))
    try:
        return World.from_packages(packages, outside=documents, directories=directories)
    except ValueError as error:
        raise PathError(str(error)) from error
