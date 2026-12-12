"""The progress gate of conformance: the cases that passed once keep passing.

Usage::

    conformance_progress.py RESULT_FILE SPEC_DIR PASSING_FILE [--update]

``RESULT_FILE`` is what ``conformance_runner.py`` wrote for the specification unpacked in
``SPEC_DIR``; ``PASSING_FILE`` (``conformance/passing.txt``) lists the ids of the cases that pass,
one per line, sorted; a line beginning with ``#`` is a comment. The gate fails when the list is
empty, when a listed case does not pass, when any entry has the outcome ``error``, when a case of
the suite has no entry in the result (or more than one), and when the result has an entry for
anything else. The suite is cross-checked against an independent list of every case, the entries
of the release's ``conformance/results/schema-level.json``: the gate fails when the two differ, so
that a case that is missing from ``cases/`` is noticed. It prints the counts of the result and of
the list.

The list only grows. Every id that ``PASSING_FILE`` lists in any commit of the history of ``HEAD``
must still be listed, unless the file of removals (``--removals``, by default
``passing-removed.txt`` beside the list) names it with a reason: one removal per line, the id, a
space and the reason; a line beginning with ``#`` is a comment. The gate fails when the list is not
in a git repository, when the clone is shallow (its history cannot show what was listed before),
when a removal gives no reason, names a case twice, names a case that was never listed or names a
case that is still listed.

``--update`` adds every newly passing case to the list, except a case named in the file of
removals, and never removes one. It checks the result, both inventories of the suite and the list
it proposes first: it refuses, and leaves the list byte for byte as it was, when any input cannot
be read or the proposed list would not pass the gate; otherwise it replaces the list atomically.
"""

import argparse
import os
import subprocess
import sys
import tempfile
from collections import Counter
from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from processgrid.core.documents import Parsed, read_json

OUTCOMES = ("pass", "fail", "skip", "error")
INDEPENDENT_LIST = Path("conformance") / "results" / "schema-level.json"
"""The release's result of its own checker on the suite: one entry for every case."""
REMOVALS = "passing-removed.txt"
"""The file of removals from the list, by default beside the list."""


class GateError(Exception):
    """An input of the gate cannot be read; the message says why."""


@dataclass(frozen=True)
class Accepted:
    """The cases listed as passing before, and the reason of each one removed since."""

    listed: Collection[str] = ()
    removed: Mapping[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True)
class Gate:
    """What the gate found: the problems (none when it passes) and the counts it printed."""

    problems: list[str]
    summary: str
    passing: list[str]


def read_result(path: Path) -> dict[str, str]:
    """Return the outcome of every entry of the result, by case id; repeated ids are kept apart."""
    try:
        reading = read_json(path.read_bytes(), source=path.name)
    except OSError as error:
        raise GateError(f"cannot read the result {path}: {error}") from error
    if not isinstance(reading, Parsed):
        raise GateError(f"the result {path} is not JSON: {reading.diagnostics[0].message}")
    data = reading.value
    cases = data.get("cases") if isinstance(data, dict) else None
    if not isinstance(cases, list):
        raise GateError(f"the result {path} has no list of cases")
    outcomes: dict[str, str] = {}
    for index, entry in enumerate(cases):
        case_id = entry.get("id") if isinstance(entry, dict) else None
        if not isinstance(entry, dict) or not isinstance(case_id, str):
            raise GateError(f"entry {index} of the result has no id")
        key = case_id if case_id not in outcomes else f"{case_id}#{index}"
        outcomes[key] = str(entry.get("outcome"))
    return outcomes


def suite_ids(spec: Path) -> list[str]:
    """Return the id of every case of the suite: ``conformance/cases/<type>/<id>.<ext>``."""
    cases = spec / "conformance" / "cases"
    if not cases.is_dir():
        raise GateError(f"there is no directory {cases}")
    return sorted(path.stem for path in cases.glob("*/*") if path.is_file())


def independent_ids(spec: Path) -> list[str]:
    """Return the id of every entry of the release's ``conformance/results/schema-level.json``."""
    path = spec / INDEPENDENT_LIST
    try:
        outcomes = read_result(path)
    except GateError as error:
        raise GateError(f"cannot cross-check the suite: {error}") from error
    if not outcomes:
        raise GateError(f"cannot cross-check the suite: {path} lists no case")
    return sorted(outcomes)


def read_passing(path: Path) -> list[str]:
    """Return the ids the list names; a missing file is an empty list."""
    if not path.is_file():
        return []
    return listed(path.read_text(encoding="utf-8"))


def _git(directory: Path, *arguments: str) -> subprocess.CompletedProcess[bytes]:
    """Run git in ``directory``; raise GateError when git cannot be run at all."""
    try:
        return subprocess.run(
            ["git", "-C", str(directory), *arguments], capture_output=True, check=False
        )
    except OSError as error:
        raise GateError(f"cannot run git: {error}") from error


def accepted_ids(passing: Path) -> list[str]:
    """Return every id that the list names in any commit of the history of ``HEAD``.

    Raise GateError when the list is not in a git repository or the clone is shallow, so that the
    history cannot show what was listed before.
    """
    directory = passing.resolve().parent
    top = _git(directory, "rev-parse", "--show-toplevel")
    if top.returncode != 0:
        raise GateError(
            f"{passing} is not in a git repository, so what was listed before cannot be read"
        )
    shallow = _git(directory, "rev-parse", "--is-shallow-repository")
    if shallow.stdout.strip() != b"false":
        raise GateError(
            "the clone is shallow, so what was listed before cannot be read: fetch the whole"
            " history (git fetch --unshallow; in CI, check out with fetch-depth 0)"
        )
    if _git(directory, "rev-parse", "--verify", "--quiet", "HEAD").returncode != 0:
        return []  # no commit yet: nothing was listed before
    root = Path(top.stdout.decode().strip()).resolve()
    relative = passing.resolve().relative_to(root).as_posix()
    log = _git(root, "log", "--full-history", "--format=%H", "HEAD", "--", relative)
    if log.returncode != 0:
        raise GateError(f"cannot read the history of {relative}: {log.stderr.decode().strip()}")
    ids: set[str] = set()
    for commit in log.stdout.decode().split():
        shown = _git(root, "show", f"{commit}:{relative}")
        if shown.returncode == 0:  # otherwise the commit removed the file
            ids.update(listed(shown.stdout.decode()))
    return sorted(ids)


def listed(text: str) -> list[str]:
    """Return the ids that the text of a list names."""
    lines = (line.strip() for line in text.splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def read_removals(path: Path) -> tuple[dict[str, str], list[str]]:
    """Return the reason of every removal by id, and the problems of the file of removals.

    A missing file names no removal.
    """
    if not path.is_file():
        return {}, []
    removals: dict[str, str] = {}
    problems: list[str] = []
    for line in listed(path.read_text(encoding="utf-8")):
        case, _, reason = line.partition(" ")
        if case in removals:
            problems.append(f"the removal of case {case} is given more than once in {path.name}")
        elif not reason.strip():
            problems.append(f"the removal of case {case} in {path.name} gives no reason")
        else:
            removals[case] = reason.strip()
    return removals, problems


def judge(
    outcomes: dict[str, str],
    suite: list[str],
    passing: list[str],
    *,
    independent: list[str],
    accepted: Accepted,
) -> Gate:
    """Return the problems of a result against the suite and the list of passing cases.

    ``independent`` is an independent list of the cases of the suite, which must name the same
    cases as ``suite``. Each case of ``accepted.listed`` must still be listed unless
    ``accepted.removed`` gives the reason it is not.
    """
    problems: list[str] = []
    if not suite:
        problems.append("the suite has no case")
    if not passing:
        problems.append("the list of passing cases is empty")
    repeated = sorted({key.split("#", 1)[0] for key in outcomes if "#" in key})
    problems += [f"case {case} has more than one entry in the result" for case in repeated]
    problems += [
        f"case {case} of the suite has no entry in the result"
        for case in suite
        if case not in outcomes
    ]
    problems += [
        f"the result has an entry for {case}, which is not a case of the suite"
        for case in sorted(outcomes)
        if "#" not in case and case not in suite
    ]
    problems += [
        f"case {case} of the suite is not in {INDEPENDENT_LIST.as_posix()}"
        for case in suite
        if case not in independent
    ]
    problems += [
        f"case {case} of {INDEPENDENT_LIST.as_posix()} is not in the suite"
        for case in independent
        if case not in suite
    ]
    problems += [
        f"case {case} has the outcome error"
        for case, outcome in outcomes.items()
        if outcome == "error"
    ]
    problems += [
        f"case {case} is listed as passing and is {outcomes.get(case, 'missing from the result')}"
        for case in passing
        if outcomes.get(case) != "pass"
    ]
    duplicates = sorted(case for case, n in Counter(passing).items() if n > 1)
    problems += [f"case {case} is listed more than once" for case in duplicates]
    problems += [
        f"case {case} was listed as passing before and is no longer listed; a case leaves the"
        f" list only with a reason in {REMOVALS}"
        for case in sorted(accepted.listed)
        if case not in passing and case not in accepted.removed
    ]
    problems += [
        f"case {case} is removed in {REMOVALS} and was never listed as passing"
        for case in sorted(accepted.removed)
        if case not in accepted.listed
    ]
    problems += [
        f"case {case} is listed as passing and removed in {REMOVALS}"
        for case in sorted(accepted.removed)
        if case in passing
    ]
    counts = Counter(outcomes.values())
    summary = (
        f"{len(outcomes)} cases: "
        + ", ".join(f"{outcome} {counts[outcome]}" for outcome in OUTCOMES)
        + f"; listed {len(passing)}"
    )
    return Gate(problems, summary, passing)


def update(
    outcomes: dict[str, str], passing: list[str], removed: Collection[str] = ()
) -> tuple[list[str], list[str]]:
    """Return the list with every newly passing case added, and the cases that were added.

    A case in ``removed`` is not added again: it returns only when its removal is withdrawn.
    Raise GateError when a listed case no longer passes: a case is never removed from the list.
    """
    lost = [case for case in passing if outcomes.get(case) != "pass"]
    if lost:
        raise GateError(
            "refusing to update: listed cases no longer pass, and none is ever removed: "
            + ", ".join(lost)
        )
    added = sorted(
        case
        for case, outcome in outcomes.items()
        if outcome == "pass" and case not in passing and case not in removed
    )
    return sorted({*passing, *added}), added


HEADER = (
    "# The conformance cases that pass, one id per line, sorted. scripts/verify.sh\n"
    "# conformance-progress fails when one of them does not pass; `--update` adds the cases that\n"
    "# newly pass and never removes one.\n"
)


def main(argv: list[str] | None = None) -> int:
    """Run the command line; return the exit code."""
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    parser.add_argument("result", type=Path, help="the result file of the runner")
    parser.add_argument("spec", type=Path, help="the unpacked specification release")
    parser.add_argument("passing", type=Path, help="the list of passing cases")
    parser.add_argument("--update", action="store_true", help="add the newly passing cases")
    parser.add_argument(
        "--removals", type=Path, help=f"the file of removals (default: {REMOVALS} beside the list)"
    )
    arguments = parser.parse_args(argv)
    removals_file: Path = arguments.removals or arguments.passing.with_name(REMOVALS)
    added: list[str] = []
    try:
        outcomes = read_result(arguments.result)
        suite = suite_ids(arguments.spec)
        independent = independent_ids(arguments.spec)
        passing = read_passing(arguments.passing)
        accepted = accepted_ids(arguments.passing)
        removed, removal_problems = read_removals(removals_file)
        if arguments.update:
            passing, added = update(outcomes, passing, removed)
    except GateError as error:
        print(f"conformance-progress: {error}")
        return 1
    # With --update, the list judged is the list proposed: it is written only when it passes.
    gate = judge(
        outcomes, suite, passing, independent=independent, accepted=Accepted(accepted, removed)
    )
    problems = removal_problems + gate.problems
    if arguments.update and problems:
        print("conformance-progress: refusing to update: the list would not pass; it is unchanged")
    elif arguments.update:
        try:
            write_atomically(arguments.passing, HEADER + "".join(f"{c}\n" for c in passing))
        except OSError as error:
            print(f"conformance-progress: cannot write {arguments.passing}: {error}")
            return 1
        print(f"conformance-progress: {len(added)} newly passing case(s) added to the list")
    print(f"conformance-progress: {gate.summary}; listed before {len(accepted)}")
    for problem in problems:
        print(f"  {problem}")
    return 1 if problems else 0


def write_atomically(path: Path, text: str) -> None:
    """Replace ``path`` with ``text`` whole: written beside it, then renamed over it."""
    descriptor, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(text)
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


if __name__ == "__main__":
    sys.exit(main())
