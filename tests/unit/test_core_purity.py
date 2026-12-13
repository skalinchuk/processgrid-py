"""The core is pure: no module under ``processgrid/core/`` reaches outside the process.

The import contracts of ``scripts/verify.sh architecture`` cover imports; this test also covers
calls that read the clock or randomness through a name imported some other way. A call is matched
both by the name it is written with and by its full dotted name, with the aliases of the module's
imports (``import x as y``, ``from x import y as z``) resolved: ``DateTime.now()`` after
``from datetime import datetime as DateTime`` is ``datetime.datetime.now``.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

CORE = Path(__file__).resolve().parents[2] / "src" / "processgrid" / "core"

# Modules the core must not import, nor any of their submodules.
FORBIDDEN_MODULES = frozenset(
    {"asyncio", "socket", "subprocess", "threading", "time", "random", "os", "pathlib", "io"}
)
# Calls that read the clock or randomness, by the dotted name they are called through.
FORBIDDEN_CALLS = frozenset(
    {
        "datetime.now",
        "datetime.utcnow",
        "datetime.today",
        "datetime.datetime.now",
        "datetime.datetime.utcnow",
        "datetime.datetime.today",
        "date.today",
        "datetime.date.today",
        "time.time",
    }
)
# Calls into these modules, by any function, read randomness.
FORBIDDEN_CALL_PREFIXES = ("random.",)


def _dotted(node: ast.expr) -> str | None:
    """The dotted name of ``a.b.c``, or None for anything that is not a plain name chain."""
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(node.id)
    return ".".join(reversed(parts))


def _forbidden_module(name: str) -> bool:
    return name.split(".", 1)[0] in FORBIDDEN_MODULES


def _forbidden_call(name: str) -> bool:
    return name in FORBIDDEN_CALLS or name.startswith(FORBIDDEN_CALL_PREFIXES)


def aliases(tree: ast.AST) -> dict[str, str]:
    """The full dotted name of every name an import of ``tree`` binds to something else.

    ``import x.y as z`` binds ``z`` to ``x.y``; ``from x import y as z`` and ``from x import y``
    bind ``z`` and ``y`` to ``x.y``. ``import x.y`` binds ``x`` to itself and is left out, as are
    relative imports, which name modules of the package.
    """
    bound: dict[str, str] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.asname is not None:
                    bound[alias.asname] = alias.name
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module is not None:
            for alias in node.names:
                if alias.name != "*":
                    bound[alias.asname or alias.name] = f"{node.module}.{alias.name}"
    return bound


def resolve(name: str, bound: dict[str, str]) -> str:
    """``name`` with its first part replaced by the full dotted name an import binds it to."""
    head, dot, rest = name.partition(".")
    return f"{bound[head]}{dot}{rest}" if head in bound else name


def violations(source: str, filename: str = "<source>") -> list[str]:
    """Every impure import or call in ``source``, as ``file:line: what``."""
    tree = ast.parse(source, filename)
    bound = aliases(tree)
    found: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found += [
                f"{filename}:{node.lineno}: imports {alias.name}"
                for alias in node.names
                if _forbidden_module(alias.name)
            ]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0 and node.module is not None and _forbidden_module(node.module):
                found.append(f"{filename}:{node.lineno}: imports from {node.module}")
        elif isinstance(node, ast.Call):
            name = _dotted(node.func)
            if name is None:
                continue
            full = resolve(name, bound)
            if _forbidden_call(name) or _forbidden_call(full):
                shown = name if full == name else f"{name} ({full})"
                found.append(f"{filename}:{node.lineno}: calls {shown}")
    return found


def core_modules(root: Path) -> list[Path]:
    """Every Python module under ``root``; fails when the directory is absent or holds none."""
    if not root.is_dir():
        raise FileNotFoundError(f"no core package at {root}")
    modules = sorted(root.rglob("*.py"))
    if not modules:
        raise FileNotFoundError(f"no Python module under {root}")
    return modules


def test_the_core_is_pure() -> None:
    modules = core_modules(CORE)
    found = [v for m in modules for v in violations(m.read_text(encoding="utf-8"), str(m))]
    print(f"core purity: {len(modules)} modules checked, {len(found)} violation(s)")
    assert len(modules) >= 10
    assert found == []


@pytest.mark.parametrize(
    ("source", "what"),
    [
        ("import asyncio\n", "imports asyncio"),
        ("import os.path\n", "imports os.path"),
        ("from pathlib import Path\n", "imports from pathlib"),
        ("from concurrent import futures\nimport threading as t\n", "imports threading"),
        ("import random\n", "imports random"),
        ("from io import StringIO\n", "imports from io"),
        ("import socket\n", "imports socket"),
        ("import subprocess\n", "imports subprocess"),
        ("from time import monotonic\n", "imports from time"),
        ("import datetime\nx = datetime.datetime.now()\n", "calls datetime.datetime.now"),
        ("from datetime import datetime\nx = datetime.now()\n", "calls datetime.now"),
        ("from datetime import date\nx = date.today()\n", "calls date.today"),
        ("from datetime import datetime\nx = datetime.utcnow()\n", "calls datetime.utcnow"),
        ("def f(time): return time.time()\n", "calls time.time"),
        (
            "from datetime import datetime as DateTime\nx = DateTime.now()\n",
            "calls DateTime.now (datetime.datetime.now)",
        ),
        (
            "import datetime as dt\nx = dt.datetime.now()\n",
            "calls dt.datetime.now (datetime.datetime.now)",
        ),
        (
            "import datetime as dt\nx = dt.date.today()\n",
            "calls dt.date.today (datetime.date.today)",
        ),
        (
            "from datetime import date as Day\nx = Day.today()\n",
            "calls Day.today (datetime.date.today)",
        ),
        ("import time as t\nx = t.time()\n", "imports time"),
        ("import time as t\nx = t.time()\n", "calls t.time (time.time)"),
        ("from time import time as clock\nx = clock()\n", "calls clock (time.time)"),
        ("from random import random as r\nx = r()\n", "calls r (random.random)"),
        (
            "import random as chance\nx = chance.choice([1])\n",
            "calls chance.choice (random.choice)",
        ),
    ],
)
def test_each_kind_of_impurity_is_found(source: str, what: str) -> None:
    found = violations(source, "core/x.py")
    assert any(what in v for v in found), found


@pytest.mark.parametrize(
    "source",
    [
        "import datetime\nx = datetime.date(2026, 1, 1)\n",
        "from datetime import timedelta\n",
        "import hashlib\nimport re\n",
        "from processgrid.core import canonical\n",
        "from . import sibling\n",
        "timeline = 1\nx = timeline\n",
        "import osmosis\n",
        "x = now()\n",
        "from datetime import datetime as DateTime\nx = DateTime(2020, 1, 1)\n",
        "import datetime as dt\nx = dt.date.fromisoformat('2020-01-01')\n",
        "from datetime import date as Day\nx = Day.fromisoformat('2020-01-01')\n",
        "from datetime import timezone as tz\nx = tz.utc\n",
    ],
)
def test_pure_code_passes(source: str) -> None:
    assert violations(source) == []


def test_an_absent_core_fails(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError, match="no core package"):
        core_modules(tmp_path / "missing")


def test_an_empty_core_fails(tmp_path: Path) -> None:
    (tmp_path / "core").mkdir()
    with pytest.raises(FileNotFoundError, match="no Python module"):
        core_modules(tmp_path / "core")
