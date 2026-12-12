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

``--update`` adds every newly passing case to the list and never removes one: it refuses, and
writes nothing, when a listed case no longer passes.
"""

import argparse
import sys
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from processgrid.core.documents import Parsed, read_json

OUTCOMES = ("pass", "fail", "skip", "error")
INDEPENDENT_LIST = Path("conformance") / "results" / "schema-level.json"
"""The release's result of its own checker on the suite: one entry for every case."""


class GateError(Exception):
    """An input of the gate cannot be read; the message says why."""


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
    lines = (line.strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("#")]


def judge(
    outcomes: dict[str, str], suite: list[str], passing: list[str], *, independent: list[str]
) -> Gate:
    """Return the problems of a result against the suite and the list of passing cases.

    ``independent`` is an independent list of the cases of the suite, which must name the same
    cases as ``suite``.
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
    counts = Counter(outcomes.values())
    summary = (
        f"{len(outcomes)} cases: "
        + ", ".join(f"{outcome} {counts[outcome]}" for outcome in OUTCOMES)
        + f"; listed {len(passing)}"
    )
    return Gate(problems, summary, passing)


def update(outcomes: dict[str, str], passing: list[str]) -> tuple[list[str], list[str]]:
    """Return the list with every newly passing case added, and the cases that were added.

    Raise GateError when a listed case no longer passes: a case is never removed from the list.
    """
    lost = [case for case in passing if outcomes.get(case) != "pass"]
    if lost:
        raise GateError(
            "refusing to update: listed cases no longer pass, and none is ever removed: "
            + ", ".join(lost)
        )
    added = sorted(
        case for case, outcome in outcomes.items() if outcome == "pass" and case not in passing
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
    arguments = parser.parse_args(argv)
    try:
        outcomes = read_result(arguments.result)
        suite = suite_ids(arguments.spec)
        independent = independent_ids(arguments.spec)
        passing = read_passing(arguments.passing)
        if arguments.update:
            passing, added = update(outcomes, passing)
            arguments.passing.write_text(HEADER + "".join(f"{c}\n" for c in passing), "utf-8")
            print(f"conformance-progress: {len(added)} newly passing case(s) added to the list")
    except GateError as error:
        print(f"conformance-progress: {error}")
        return 1
    gate = judge(outcomes, suite, passing, independent=independent)
    print(f"conformance-progress: {gate.summary}")
    for problem in gate.problems:
        print(f"  {problem}")
    return 1 if gate.problems else 0


if __name__ == "__main__":
    sys.exit(main())
