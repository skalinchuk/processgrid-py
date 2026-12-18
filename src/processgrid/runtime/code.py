"""Finding the Python function of a ``code`` skill in the files that its digest covers.

The entry module and the modules it includes are run from the bytes that were verified, never from
the disk. They may import each other, by relative imports or by the names they have below the
directory that holds their packages, and any module that is installed. A file of the package that
the skill does not list is not found.

The modules of two skills may have the same names. So each skill has its modules to itself, under
a name that no other has, and ``__import__`` of those modules looks among them first.
"""

import builtins
import sys
import threading
from collections.abc import Mapping
from types import ModuleType
from typing import cast

from processgrid.runtime.functions import SkillCode

_PREFIX = "_processgrid_code_"

_LOCKS: dict[str, threading.RLock] = {}
"""The lock of the modules of each skill, by the identity of the skill.

Calls of a skill run in threads of their own, and each may import a module for the first time. One
lock for all modules of a skill, which a thread may take again while it holds it: no thread finds a
module that another has not run to its end, and two that import each other cannot wait for each
other in two threads.
"""


class CodeError(Exception):
    """The function of a skill cannot be found in its code."""


def _module_names(files: Mapping[str, bytes], entry: str) -> dict[str, str]:
    """Return the path of each Python module of ``files`` by its dotted name.

    Names are from the directory that holds the outermost package around the entry module: a
    directory is a package when its ``__init__.py`` is among the files.
    """
    root = entry.rpartition("/")[0]
    while f"{root}/__init__.py" in files:
        root = root.rpartition("/")[0]
    below = f"{root}/" if root else ""
    found: dict[str, str] = {}
    for path in files:
        if path.startswith(below) and path.endswith(".py"):
            name = path.removeprefix(below).removesuffix(".py").replace("/", ".")
            found[name.removesuffix(".__init__")] = path
    return found


class _Modules:
    """The modules of one skill, each run when it is first imported."""

    def __init__(self, files: Mapping[str, bytes], entry: str, identity: str) -> None:
        self._files = files
        self._paths = _module_names(files, entry)
        self._prefix = f"{_PREFIX}{identity}"
        self._lock = _LOCKS.setdefault(identity, threading.RLock())
        holder = ModuleType(self._prefix)
        holder.__path__ = []
        sys.modules.setdefault(self._prefix, holder)
        found = [name for name, path in self._paths.items() if path == entry]
        if not found:
            raise CodeError(f"the entry module {entry} is not a Python source file")
        self.entry = found[0]

    def load(self, name: str) -> ModuleType:
        """Return the module ``name``, run to its end unless this thread is running it."""
        with self._lock:
            return self._loaded(name)

    def _loaded(self, name: str) -> ModuleType:
        """Return the module ``name``, after the packages around it."""
        full = f"{self._prefix}.{name}"
        known = sys.modules.get(full)
        if known is not None:
            return known
        parent = name.rpartition(".")[0]
        if parent and self._has(parent):
            self.load(parent)
        module = ModuleType(full)
        path = self._paths.get(name)
        is_package = path is None or path.endswith("/__init__.py")
        module.__package__ = full if is_package else full.rpartition(".")[0]
        if is_package:
            module.__path__ = []
        module.__dict__["__builtins__"] = {**vars(builtins), "__import__": self._import}
        sys.modules[full] = module
        if path is not None:
            module.__file__ = path
            try:
                exec(compile(self._files[path], path, "exec"), module.__dict__)  # noqa: S102 - the verified code of the skill
            except BaseException:
                del sys.modules[full]
                raise
        if parent and self._has(parent):
            setattr(self.load(parent), name.rpartition(".")[2], module)
        return module

    def _has(self, name: str) -> bool:
        """Whether ``name`` is a module, or a directory that holds one."""
        return name in self._paths or any(other.startswith(f"{name}.") for other in self._paths)

    def _import(
        self,
        name: str,
        globals: Mapping[str, object] | None = None,  # noqa: A002 - as __import__ names it
        locals: Mapping[str, object] | None = None,  # noqa: A002 - as __import__ names it
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> ModuleType:
        wanted = name
        if level:
            package = str((globals or {}).get("__package__"))
            around = package.split(".")[1 : len(package.split(".")) - level + 1]
            wanted = ".".join([*around, *([name] if name else [])])
        if not (self._has(wanted) if wanted else level):
            if level:
                raise ImportError(f"the skill includes no module '{wanted}'")
            return __import__(name, globals, locals, fromlist, level)
        if not fromlist:
            # "import a.b" binds a, which has b as an attribute once b was imported.
            self.load(wanted)
            return self.load(wanted.partition(".")[0])
        for member in fromlist:
            inner = f"{wanted}.{member}" if wanted else member
            if self._has(inner):
                self.load(inner)
        return self.load(wanted) if wanted else sys.modules[self._prefix]


def load_function(
    files: Mapping[str, bytes], entry: str, function: str, identity: str
) -> SkillCode:
    """Return the function ``function`` of the module at the path ``entry`` of ``files``.

    ``identity`` tells the skill from every other: its digest. The code of one identity is run
    once. ``CodeError`` when the function is not a function of the module, or a static method of a
    class of it.
    """
    modules = _Modules(files, entry, identity)
    module = modules.load(modules.entry)
    holder: object = module
    *classes, name = function.split(".")
    for each in classes:
        holder = vars(holder).get(each) if hasattr(holder, "__dict__") else None
        if not isinstance(holder, type):
            raise CodeError(f"the code has no class '{each}'")
    found = vars(holder).get(name)
    if classes:
        found = found.__func__ if isinstance(found, staticmethod) else None
    if not callable(found) or getattr(found, "__module__", None) != module.__name__:
        raise CodeError(f"the code has no function '{function}'")
    return cast("SkillCode", found)
