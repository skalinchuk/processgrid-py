"""Mutation gate: choose what to mutate, then score each shard of the core and apply the threshold.

The core is mutated in shards, one per sub-package of ``processgrid.core`` that holds code (a
function or a class), and one shard ``core`` for the modules directly in ``processgrid.core``.

Usage:

* ``mutation_gate.py shards`` prints the name of every shard, one per line;
* ``mutation_gate.py select [--all | --shard NAME ... | --changed BASE | --changed-or-all BASE]``
  prints the mutmut patterns of the mutants to run, one per line: every shard, the named shards,
  or the modules of the core that differ from the merge base of ``BASE`` and the working tree
  (committed, staged, unstaged or untracked). ``--changed`` fails when no module of the core
  differs; ``--changed-or-all``, the selection of the full verification, then selects every shard
  instead, so that a tree with no change to the core (the tip of the default branch, or a change
  to the documents alone) is still verified, and says so. It fails, naming the cause, on an
  unknown shard, on an argument it does not know, and when nothing is selected;
* ``mutation_gate.py gate MUTANTS RESULTS SCORE.json PATTERN...`` reads the lines of
  ``mutmut results --all true`` (``    <mutant>: <status>``), keeps the mutants that the patterns
  select, reconciles them with the inventory of the mutants generated for this run, and scores
  each shard on its own: the killed mutants over the mutants that were not skipped, in percent.
  It prints one verdict line per shard, with the number of ``# pragma: no mutate`` exclusions in
  the shard's selected modules, and writes every shard's counts to ``SCORE.json``.

The inventory is in ``MUTANTS``, the working directory of ``mutmut run``: for every module it
mutated, ``<path of the module>.meta`` names each mutant generated in it (``exit_code_by_key``).
Every selected module must have its inventory, and every mutant in it a result; a module with
none, or with mutants that have no result, fails the gate, naming the module and the count
missing, and so does a result for a mutant that was not generated. A module in which no mutant
was generated is reported as such, and recorded in ``SCORE.json`` under its shard.

A shard fails when its score is below ``mutation-min-score`` in ``[tool.quality-gates]`` of
``pyproject.toml``, when none of its mutants was tested, when any mutant timed out, is suspicious,
crashed the tests, is not covered by a test or was not checked, and when a ``# pragma: no mutate``
in its modules gives no reason (a comment after the pragma, or a comment on the line before it).
The gate fails when any shard fails, when the results hold no mutant the patterns select, when
a selected shard has no mutant in the results, and when the results and the inventory disagree.

An equivalent mutant (one no test can tell from the original) is not excused by lowering the
threshold: it is excluded at its line with ``# pragma: no mutate`` and a comment giving the reason.
"""

import ast
import fnmatch
import json
import re
import subprocess
import sys
import tomllib
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PACKAGE = "processgrid.core"
CORE = Path("src") / "processgrid" / "core"
ROOT_SHARD = "core"

# Outcomes that fail the check whatever the score.
FAILING = ("timeout", "no_tests", "suspicious", "segfault", "not_checked")
PRAGMA = "pragma: no mutate"
_RESULT = re.compile(r"^\s+(?P<name>\S+): (?P<status>.+?)\s*$")
_REASON_AFTER = re.compile(r"pragma: no mutate\s*\S")


class GateError(Exception):
    """The selection or the results cannot be used; the message says why."""


def _settings(root: Path) -> tuple[float, list[str]]:
    """Return the lowest allowed score and the modules never mutated, from ``pyproject.toml``."""
    with (root / "pyproject.toml").open("rb") as stream:
        tool = tomllib.load(stream)["tool"]
    minimum = float(tool["quality-gates"]["mutation-min-score"])
    skipped = [str(path) for path in tool.get("mutmut", {}).get("do_not_mutate", [])]
    return minimum, skipped


def minimum_score(root: Path = ROOT) -> float:
    """Return the lowest allowed score in percent."""
    return _settings(root)[0]


def excluded(root: Path = ROOT) -> frozenset[str]:
    """Return the modules that are never mutated: ``do_not_mutate`` in ``[tool.mutmut]``."""
    return frozenset(_settings(root)[1])


# --- shards and modules ----------------------------------------------------------------------


def _has_code(path: Path) -> bool:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    kinds = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    return any(isinstance(node, kinds) for node in ast.walk(tree))


def _mutated(root: Path) -> list[Path]:
    """Return every module of the core that mutmut mutates, relative to ``root``."""
    skipped = excluded(root)
    return sorted(
        path.relative_to(root)
        for path in (root / CORE).rglob("*.py")
        if path.relative_to(root).as_posix() not in skipped
    )


def shard_of(module: Path) -> str:
    """Return the shard of a module given by its path from the root of the repository."""
    parts = module.relative_to(CORE).parts
    return parts[0] if len(parts) > 1 else ROOT_SHARD


def shards(root: Path = ROOT) -> dict[str, list[Path]]:
    """Return the modules of each shard that holds code, by the name of the shard."""
    found: dict[str, list[Path]] = {}
    for module in _mutated(root):
        found.setdefault(shard_of(module), []).append(module)
    return {
        name: modules
        for name, modules in sorted(found.items())
        if any(_has_code(root / module) for module in modules)
    }


def dotted(module: Path) -> str:
    """Return the module name of a path from the root of the repository."""
    parts = module.relative_to(Path("src")).with_suffix("").parts
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def pattern_of(module: Path) -> str:
    """Return the mutmut pattern that selects the mutants of one module and of no other.

    A mutant is named by its module and its mangled function, which begins with ``x_`` for a
    function and ``xǁ`` for a method: ``processgrid.core.cel.checker.x_check__mutmut_1``.
    """
    return dotted(module) + ".x*"


def _git(root: Path, *arguments: str) -> list[str]:
    run = subprocess.run(["git", *arguments], cwd=root, capture_output=True, text=True, check=False)
    if run.returncode != 0:
        raise GateError(f"git {' '.join(arguments)} failed: {run.stderr.strip()}")
    return [line for line in run.stdout.splitlines() if line]


def changed_modules(base: str, root: Path = ROOT) -> list[Path]:
    """Return the mutated modules of the core that differ from the merge base of ``base``."""
    merge_base = _git(root, "merge-base", base, "HEAD")[0]
    names = set(_git(root, "diff", "--name-only", merge_base, "--", CORE.as_posix()))
    names |= set(_git(root, "ls-files", "--others", "--exclude-standard", CORE.as_posix()))
    mutated = set(_mutated(root))
    return sorted(Path(name) for name in names if Path(name) in mutated)


def select(arguments: list[str], root: Path = ROOT) -> tuple[list[str], str]:
    """Return the patterns that ``arguments`` select and a line that says what they are."""
    known = shards(root)
    if arguments == ["--all"]:
        modules = [module for name in known for module in known[name]]
        return [pattern_of(m) for m in modules], f"every shard: {', '.join(known)}"
    if len(arguments) == 2 and arguments[0] in ("--changed", "--changed-or-all"):
        changed = [
            m
            for m in changed_modules(arguments[1], root)
            if shard_of(m) in known and _has_code(root / m)
        ]
        if not changed and arguments[0] == "--changed-or-all":
            patterns, what = select(["--all"], root)
            return patterns, f"no mutated module of the core differs from {arguments[1]}: {what}"
        if not changed:
            raise GateError(
                f"no mutated module of the core differs from {arguments[1]}: nothing to mutate"
                " (name a shard with --shard, or mutate every shard with --all)"
            )
        listed = ", ".join(dotted(m) for m in changed)
        return [
            pattern_of(m) for m in changed
        ], f"the modules changed against {arguments[1]}: {listed}"
    names = arguments[1::2]
    if not names or arguments[0::2] != ["--shard"] * len(names):
        raise GateError(
            f"unknown arguments {' '.join(arguments) or '(none)'}:"
            " --all, --shard NAME ..., --changed BASE or --changed-or-all BASE"
        )
    unknown = [name for name in names if name not in known]
    if unknown:
        raise GateError(f"unknown shard {', '.join(unknown)} (the shards: {', '.join(known)})")
    modules = [module for name in dict.fromkeys(names) for module in known[name]]
    return [pattern_of(m) for m in modules], f"the shards {', '.join(dict.fromkeys(names))}"


# --- the gate --------------------------------------------------------------------------------


@dataclass(frozen=True)
class ShardScore:
    """The counts of one shard and its verdict."""

    name: str
    counts: dict[str, int]
    pragmas: int
    unexplained: list[str]
    without_mutants: list[str] = field(default_factory=list[str])

    @property
    def tested(self) -> int:
        """Return the mutants that were not skipped."""
        return sum(self.counts.values()) - self.counts.get("skipped", 0)

    @property
    def score(self) -> float:
        """Return the killed mutants over the tested ones, in percent; 0 when none was tested."""
        return 100.0 * self.counts.get("killed", 0) / self.tested if self.tested > 0 else 0.0

    def verdict(self, minimum: float) -> tuple[bool, str]:
        """Return whether the shard passes and its verdict line."""
        prefix = f"mutation: {self.name}:"
        pragmas = f"{self.pragmas} pragma{'' if self.pragmas == 1 else 's'}"
        if self.tested <= 0:
            return False, f"{prefix} FAIL: no mutant was tested; {pragmas}"
        killed = self.counts.get("killed", 0)
        summary = (
            f"score {self.score:.1f} % ({killed}/{self.tested} mutants killed),"
            f" minimum {minimum:g} %; {pragmas}"
        )
        problems = [
            f"{self.counts[kind]} {kind.replace('_', ' ')}"
            for kind in ("survived", *FAILING)
            if self.counts.get(kind, 0)
        ]
        problems += [f"a pragma without a reason at {where}" for where in self.unexplained]
        failed = self.score < minimum or any(self.counts.get(k, 0) for k in FAILING)
        if failed or self.unexplained:
            return False, f"{prefix} FAIL: {summary}; {', '.join(problems)}"
        return True, f"{prefix} PASS: {summary}"


def read_results(text: str) -> dict[str, str]:
    """Return the status of every mutant in the output of ``mutmut results --all true``.

    A mutant listed twice is refused, whatever its statuses: a later line would hide an earlier one.
    """
    found: dict[str, str] = {}
    for line in text.splitlines():
        match = _RESULT.match(line)
        if match:
            if match["name"] in found:
                raise GateError(f"the results list the mutant {match['name']} more than once")
            found[match["name"]] = match["status"].replace(" ", "_")
    return found


def shard_of_mutant(name: str, root: Path = ROOT) -> str:
    """Return the shard of a mutant by its name, ``processgrid.core.<module path>.<function>``."""
    first = name.removeprefix(PACKAGE + ".").split(".", 1)[0]
    return first if (root / CORE / first).is_dir() else ROOT_SHARD


def pragmas(modules: list[Path], root: Path = ROOT) -> tuple[int, list[str]]:
    """Return the number of pragmas in ``modules`` and where one gives no reason."""
    count = 0
    unexplained: list[str] = []
    for module in modules:
        lines = (root / module).read_text(encoding="utf-8").splitlines()
        for index, line in enumerate(lines):
            if PRAGMA not in line:
                continue
            count += 1
            before = lines[index - 1].strip() if index > 0 else ""
            if not _REASON_AFTER.search(line) and not before.startswith("#"):
                unexplained.append(f"{module.as_posix()}:{index + 1}")
    return count, unexplained


def selected_modules(patterns: list[str], root: Path = ROOT) -> list[Path]:
    """Return the mutated modules whose mutants the patterns select."""
    return [m for m in _mutated(root) if pattern_of(m) in patterns]


def inventory(mutants: Path, modules: list[Path]) -> dict[Path, list[str]]:
    """Return the names of the mutants generated in each module, from mutmut's working directory.

    mutmut writes ``<module>.meta`` under ``mutants`` for every module it mutates, its mutants
    the keys of ``exit_code_by_key``, before it runs one; a missing or malformed file is refused.
    """
    found: dict[Path, list[str]] = {}
    for module in modules:
        meta = mutants / (module.as_posix() + ".meta")
        if not meta.is_file():
            raise GateError(f"no inventory of the mutants of {dotted(module)}: no {meta}")
        try:
            generated = json.loads(meta.read_text(encoding="utf-8"))["exit_code_by_key"]
            # items(), not iteration, so that a list in place of the object is refused.
            found[module] = sorted(str(name) for name, _ in generated.items())
        except (json.JSONDecodeError, KeyError, TypeError, AttributeError) as error:
            raise GateError(
                f"the inventory {meta} is malformed (an object of exit_code_by_key"
                f" expected): {error!r}"
            ) from error
    return found


def reconcile(chosen: Mapping[str, str], generated: Mapping[Path, Sequence[str]]) -> list[str]:
    """Return every disagreement of the selected results with the inventory; none if they agree."""
    problems: list[str] = []
    for module, names in generated.items():
        missing = [name for name in names if name not in chosen]
        if missing:
            problems.append(
                f"{dotted(module)}: {len(missing)} of {len(names)} mutants have no result"
            )
    known = {name for names in generated.values() for name in names}
    unknown = sorted(name for name in chosen if name not in known)
    if unknown:
        problems.append(
            f"{len(unknown)} result(s) for mutants not generated in this run, such as {unknown[0]}"
        )
    return problems


def score(
    results: dict[str, str],
    patterns: list[str],
    generated: Mapping[Path, Sequence[str]],
    root: Path = ROOT,
) -> list[ShardScore]:
    """Return the score of every shard that the patterns select, in the order of the shards.

    ``generated`` is the inventory of the selected modules (``inventory``); the results must hold
    a result for each of its mutants, and for no other selected mutant.
    """
    if not patterns:
        raise GateError("no pattern selects a mutant")
    chosen = {
        name: status
        for name, status in results.items()
        if any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)
    }
    modules = selected_modules(patterns, root)
    absent = [dotted(m) for m in modules if m not in generated]
    if absent:
        raise GateError(f"no inventory of the mutants of {', '.join(absent)}")
    problems = reconcile(chosen, {m: generated[m] for m in modules})
    if problems:
        raise GateError("the results do not match the mutants generated: " + "; ".join(problems))
    if not chosen:
        raise GateError(f"the results hold no mutant that {', '.join(patterns)} select")
    by_shard: dict[str, Counter[str]] = {}
    for module in modules:
        by_shard.setdefault(shard_of(module), Counter())
    for name, status in chosen.items():
        by_shard.setdefault(shard_of_mutant(name, root), Counter())[status] += 1
    scores: list[ShardScore] = []
    for shard, counts in sorted(by_shard.items()):
        mine = [m for m in modules if shard_of(m) == shard]
        count, unexplained = pragmas(mine, root)
        empty = [dotted(m) for m in mine if not generated[m]]
        scores.append(ShardScore(shard, dict(counts), count, unexplained, empty))
    return scores


def gate(
    mutants: Path, results_file: Path, score_file: Path, patterns: list[str], root: Path = ROOT
) -> int:
    """Score the shards, write the scores, print a verdict per shard; return the exit code."""
    minimum = minimum_score(root)
    generated = inventory(mutants, selected_modules(patterns, root))
    results = read_results(results_file.read_text(encoding="utf-8"))
    scores = score(results, patterns, generated, root)
    verdicts = [shard.verdict(minimum) for shard in scores]
    record = {
        "minimum": minimum,
        "shards": {
            shard.name: {
                "score": round(shard.score, 2),
                "pragmas": shard.pragmas,
                "tested": shard.tested,
                **shard.counts,
                "modules-without-mutants": shard.without_mutants,
            }
            for shard in scores
        },
    }
    score_file.write_text(json.dumps(record, indent=2) + "\n", encoding="utf-8")
    for shard in scores:
        for module in shard.without_mutants:
            print(f"mutation: {shard.name}: no mutant was generated in {module}")
    for _, line in verdicts:
        print(line)
    failed = [shard.name for shard, (passed, _) in zip(scores, verdicts, strict=True) if not passed]
    if failed:
        print(f"mutation: FAIL: {len(failed)} of {len(scores)} shard(s): {', '.join(failed)}")
        return 1
    print(f"mutation: PASS: {len(scores)} shard(s), every mutant that was not skipped killed")
    return 0


def main(argv: list[str], root: Path = ROOT) -> int:
    """Run the command line; return the exit code."""
    try:
        match argv:
            case ["shards"]:
                print("\n".join(shards(root)))
                return 0
            case ["select", *arguments]:
                patterns, what = select(arguments, root)
                print(f"mutation: mutating {what}", file=sys.stderr)
                print("\n".join(patterns))
                return 0
            case ["gate", mutants, results, score_file, *patterns]:
                return gate(Path(mutants), Path(results), Path(score_file), patterns, root)
            case _:
                print(__doc__)
                return 2
    except (GateError, OSError) as error:
        print(f"mutation: FAIL: {error}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
