"""Read the reports of the security tools and decide the verdict of each control.

Called by ``security/check.sh``; not meant to be run on its own. Standard library
only, so it runs with any Python 3.11 or later, whatever the repository's language.

Every finding is printed with its finding id, the exact text to put in
``security/accepted-findings.txt`` if the finding is accepted. An acceptance that
has expired, or a line of that file that cannot be read, fails every control.
"""

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, cast

if TYPE_CHECKING:
    from collections.abc import Callable

CONTROLS = ("sast", "deps", "secrets", "sbom", "forbidden-terms")
HIGH_SEMGREP = {"ERROR", "HIGH", "CRITICAL"}
HIGH_CVSS = 7.0
DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class CheckError(Exception):
    """A problem that makes a control fail before it can judge any finding."""


@dataclass(frozen=True)
class Acceptance:
    """One line of the accepted-findings file."""

    line: int
    control: str
    finding: str
    expires: dt.date
    reason: str


def today() -> dt.date:
    """Return the date acceptances are judged on; ``SECURITY_TODAY`` overrides it."""
    override = os.environ.get("SECURITY_TODAY", "")
    return (
        dt.date.fromisoformat(override) if override else dt.datetime.now(dt.UTC).date()
    )


def read_acceptances(path: Path) -> list[Acceptance]:
    """Read and validate the whole accepted-findings file."""
    if not path.is_file():
        return []
    result: list[Acceptance] = []
    problems: list[str] = []
    now = today()
    for number, raw in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        text = raw.strip()
        if not text or text.startswith("#"):
            continue
        parts = text.split(None, 3)
        where = f"{path}:{number}"
        if len(parts) < 4:  # noqa: PLR2004 -- the four fields of a line
            problems.append(
                f"{where}: expected '<control> <finding-id> <expires> <reason>'"
            )
            continue
        control, finding, expires, reason = parts
        if control not in CONTROLS:
            problems.append(
                f"{where}: unknown control '{control}' (one of {', '.join(CONTROLS)})"
            )
            continue
        if not DATE.match(expires):
            problems.append(f"{where}: expiry '{expires}' is not a date YYYY-MM-DD")
            continue
        try:
            expiry = dt.date.fromisoformat(expires)
        except ValueError:
            problems.append(f"{where}: expiry '{expires}' is not a valid date")
            continue
        if expiry < now:
            problems.append(
                f"{where}: acceptance of {control} finding '{finding}'"
                f" expired on {expires}"
            )
            continue
        result.append(Acceptance(number, control, finding, expiry, reason))
    if problems:
        raise CheckError("\n".join(problems))
    return result


def accepted_ids(path: Path, control: str) -> set[str]:
    """Return the finding ids accepted for one control."""
    return {a.finding for a in read_acceptances(path) if a.control == control}


def load_json(path: Path) -> object:
    """Read a tool's JSON report."""
    try:
        data: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        message = f"cannot read the report {path}: {error}"
        raise CheckError(message) from error
    return data


def as_dict(value: object) -> dict[str, object]:
    """Return ``value`` if it is a JSON object, else an empty one."""
    if isinstance(value, dict):
        # cast: JSON objects hold only JSON values; keys and values are checked on use.
        data = cast("dict[object, object]", value)
        return {str(k): v for k, v in data.items()}
    return {}


def as_list(value: object) -> list[object]:
    """Return ``value`` if it is a JSON array, else an empty one."""
    if isinstance(value, list):
        # cast: a JSON array holds only JSON values, checked on use.
        return cast("list[object]", value)
    return []


def malformed(tool: str, what: str) -> CheckError:
    """Return the error for a report that is not in the tool's documented format."""
    return CheckError(
        f"the {tool} report is incomplete or not in the format of the pinned version:"
        f" {what}; no verdict without a complete report"
    )


def field(
    item: dict[str, object], key: str, kind: type, tool: str, where: str
) -> object:
    """Return ``item[key]``, which the report format requires to be of type ``kind``."""
    value = item.get(key)
    if not isinstance(value, kind) or isinstance(value, bool) is not (kind is bool):
        name = kind.__name__
        raise malformed(tool, f"{where} has no {name} '{key}'")
    return value


def json_object(value: object, tool: str, where: str) -> dict[str, object]:
    """Return ``value`` as a JSON object, which the report format requires."""
    if not isinstance(value, dict):
        raise malformed(tool, f"{where} is not an object")
    return as_dict(value)


def json_array(value: object, tool: str, where: str) -> list[object]:
    """Return ``value`` as a JSON array, which the report format requires."""
    if not isinstance(value, list):
        raise malformed(tool, f"{where} is not an array")
    return as_list(value)


def verdict(
    control: str, found: list[tuple[str, str]], accepted: set[str], total: int
) -> int:
    """Print the findings that are neither low nor accepted and return the exit code."""
    open_findings = [(fid, text) for fid, text in found if fid not in accepted]
    waived = len(found) - len(open_findings)
    for fid, text in open_findings:
        print(f"  {text}\n    finding id: {fid}")
    summary = f"{total} reported, {len(found)} high, {waived} accepted"
    if open_findings:
        print(
            f"{control}: FAIL ({len(open_findings)} high finding(s) not accepted;"
            f" {summary})"
        )
        return 1
    print(f"{control}: OK ({summary})")
    return 0


def check_sast(report: Path, accepted: set[str]) -> int:
    """Judge a Semgrep report: severity ERROR, HIGH or CRITICAL is high."""
    data = json_object(load_json(report), "Semgrep", "the report")
    field(data, "version", str, "Semgrep", "the report")
    errors = json_array(data.get("errors"), "Semgrep", "'errors'")
    blocking = [
        e for e in errors if str(as_dict(e).get("level", "error")).lower() == "error"
    ]
    if blocking:
        for error in blocking:
            print(f"  scanner error: {as_dict(error).get('message', error)}")
        print(f"sast: FAIL ({len(blocking)} scanner error(s))")
        return 1
    results = json_array(data.get("results"), "Semgrep", "'results'")
    found: list[tuple[str, str]] = []
    for index, item in enumerate(results):
        where = f"result {index}"
        result = json_object(item, "Semgrep", where)
        rule = str(field(result, "check_id", str, "Semgrep", where))
        path = str(field(result, "path", str, "Semgrep", where))
        start = json_object(result.get("start"), "Semgrep", f"{where} 'start'")
        line = field(start, "line", int, "Semgrep", f"{where} 'start'")
        extra = json_object(result.get("extra"), "Semgrep", f"{where} 'extra'")
        severity = str(field(extra, "severity", str, "Semgrep", where)).upper()
        if severity not in HIGH_SEMGREP:
            continue
        found.append((f"{rule}:{path}", f"{path}:{line}: {rule} [{severity}]"))
    return verdict("sast", found, accepted, len(results))


def cvss_score(value: str) -> float | None:
    """Return the number of an OSV ``max_severity``, or ``None`` when there is none."""
    try:
        return float(value)
    except ValueError:
        return None


def check_deps(report: Path, accepted: set[str]) -> int:
    """Judge an OSV-Scanner report: CVSS 7.0 or more, or no score at all, is high."""
    tool = "OSV-Scanner"
    data = json_object(load_json(report), tool, "the report")
    found: list[tuple[str, str]] = []
    total = 0
    for s_index, source in enumerate(
        json_array(data.get("results"), tool, "'results'")
    ):
        where = f"result {s_index}"
        packages = json_object(source, tool, where).get("packages")
        for p_index, pkg_item in enumerate(json_array(packages, tool, where)):
            at = f"{where} package {p_index}"
            pkg = json_object(pkg_item, tool, at)
            info = json_object(pkg.get("package"), tool, f"{at} 'package'")
            name = (
                f"{field(info, 'name', str, tool, at)}"
                f" {field(info, 'version', str, tool, at)}"
                f" ({info.get('ecosystem', '?')})"
            )
            groups = json_array(pkg.get("groups"), tool, f"{at} 'groups'")
            vulnerabilities = as_list(pkg.get("vulnerabilities"))
            if vulnerabilities and not groups:
                raise malformed(tool, f"{at} lists vulnerabilities but no groups")
            for g_index, group_item in enumerate(groups):
                group = json_object(group_item, tool, f"{at} group {g_index}")
                total += 1
                ids = [str(i) for i in json_array(group.get("ids"), tool, f"{at} ids")]
                if not ids:
                    raise malformed(tool, f"{at} group {g_index} has no id")
                aliases = [str(i) for i in as_list(group.get("aliases"))]
                score = cvss_score(str(group.get("max_severity", "")))
                if score is not None and score < HIGH_CVSS:
                    continue
                every = ids + [a for a in aliases if a not in ids]
                primary = every[0]
                if accepted.intersection(every):
                    primary = next(i for i in every if i in accepted)
                shown = "unscored" if score is None else f"CVSS {score}"
                found.append((primary, f"{name}: {', '.join(every)} [{shown}]"))
    return verdict("deps", found, accepted, total)


def check_secrets(report: Path, accepted: set[str]) -> int:
    """Judge a Gitleaks JSON report (an array of findings): every secret is high."""
    tool = "Gitleaks"
    data = json_array(load_json(report), tool, "the report")
    found: list[tuple[str, str]] = []
    for index, item in enumerate(data):
        where = f"finding {index}"
        leak = json_object(item, tool, where)
        fingerprint = str(field(leak, "Fingerprint", str, tool, where))
        rule = str(field(leak, "RuleID", str, tool, where))
        file = str(field(leak, "File", str, tool, where))
        line = field(leak, "StartLine", int, tool, where)
        commit = str(field(leak, "Commit", str, tool, where))[:12] or "working tree"
        if not fingerprint:
            raise malformed(tool, f"{where} has an empty 'Fingerprint'")
        found.append((fingerprint, f"{file}:{line}: {rule} in {commit}"))
    return verdict("secrets", found, accepted, len(data))


def check_sbom(report: Path) -> int:
    """Check that a CycloneDX SBOM was written and lists at least one component."""
    data = as_dict(load_json(report))
    if data.get("bomFormat") != "CycloneDX":
        print(f"sbom: FAIL ({report} is not a CycloneDX document)")
        return 1
    components = as_list(data.get("components"))
    if not components:
        print(f"sbom: FAIL ({report} lists no component; is the lockfile committed?)")
        return 1
    print(f"sbom: OK ({len(components)} components in {report})")
    return 0


def git(*args: str, data: bytes | None = None) -> bytes:
    """Run git in the current directory and return its output.

    In CI git's own error output is withheld: it can name a ref or a path, which may
    be what a term matches.
    """
    done = subprocess.run(["git", *args], input=data, capture_output=True, check=False)  # noqa: S603, S607 -- git from PATH, fixed arguments
    if done.returncode != 0:
        if in_ci():
            detail = "its output is withheld in CI, since it may name a ref or path"
        else:
            detail = done.stderr.decode(errors="replace").strip()
        message = f"git {args[0]} failed with status {done.returncode}: {detail}"
        raise CheckError(message)
    return done.stdout


def read_terms() -> list[tuple[str, re.Pattern[bytes]]]:
    """Compile ``FORBIDDEN_TERMS``: one Python regular expression per line."""
    terms: list[tuple[str, re.Pattern[bytes]]] = []
    for number, raw in enumerate(
        os.environ.get("FORBIDDEN_TERMS", "").splitlines(), start=1
    ):
        text = raw.strip()
        if not text or text.startswith("#"):
            continue
        try:
            pattern = re.compile(text.encode())
        except re.error as error:
            # The error's own text can quote part of the pattern: only its position.
            where = "" if error.pos is None else f" (at character {error.pos + 1})"
            message = (
                f"line {number} of FORBIDDEN_TERMS is not a valid regular"
                f" expression{where}; the line is not shown"
            )
            raise CheckError(message) from None
        digest = hashlib.sha256(text.encode()).hexdigest()[:12]
        terms.append((digest, pattern))
    return terms


def iter_objects() -> list[tuple[str, str, str]]:
    """List every object reachable from any ref as (id, type, path or empty)."""
    listing = (
        git("rev-list", "--all", "--objects").decode(errors="replace").splitlines()
    )
    names: dict[str, str] = {}
    for line in listing:
        oid, _, path = line.partition(" ")
        names.setdefault(oid, path)
    if not names:
        return []
    query = "".join(f"{oid}\n" for oid in names).encode()
    checked = git("cat-file", "--batch-check=%(objectname) %(objecttype)", data=query)
    result: list[tuple[str, str, str]] = []
    for line in checked.decode().splitlines():
        oid, kind = line.split(" ", 1)
        result.append((oid, kind, names[oid]))
    return result


def history_paths(objects: list[tuple[str, str, str]]) -> set[str]:
    """Return every path name in any reachable commit, each once.

    ``git rev-list --objects`` names an object only once, by the first path it meets,
    so a file whose contents also exist under another name would hide that name. Every
    path of every commit was added by some commit, compared with each of its parents
    (or, for a root commit, with nothing), so the names of all those changes are all
    the path names there are. The names ``rev-list`` gives (a tree or blob a tag points
    to) are added.
    """
    listing = git(
        "log",
        "--all",
        "--format=",
        "--name-only",
        "--no-renames",
        "--diff-merges=separate",
        "--root",
        "-z",
    )
    names = {
        name.strip("\n")
        for name in listing.decode(errors="replace").split("\0")
        if name.strip("\n")
    }
    names.update(path for _oid, _kind, path in objects if path)
    return names


def read_contents(oids: list[str]) -> dict[str, bytes]:
    """Read the contents of objects in one ``git cat-file --batch`` call."""
    if not oids:
        return {}
    raw = git("cat-file", "--batch", data="".join(f"{oid}\n" for oid in oids).encode())
    contents: dict[str, bytes] = {}
    offset = 0
    for oid in oids:
        header_end = raw.index(b"\n", offset)
        size = int(raw[offset:header_end].split(b" ")[2])
        start = header_end + 1
        contents[oid] = raw[start : start + size]
        offset = start + size + 1
    return contents


def in_ci() -> bool:
    """Tell whether the script runs in CI, where logs may be public."""
    return os.environ.get("CI", "").lower() == "true"


def name_id(text: str) -> str:
    """Return a digest that names a ref, path or file without repeating it."""
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def shown(text: str) -> str:
    """Return a name for a log: itself locally, only its digest in CI.

    A name can be what a term matched, and terms must not reach a public log.
    """
    return f"#{name_id(text)}" if in_ci() else text


def places_to_search() -> list[tuple[str, str, bytes]]:
    """Return (place id, label, content) for every place the terms are searched in.

    Place ids never contain a name, so an acceptance line cannot itself hold a term.
    """
    refs = git("for-each-ref", "--format=%(refname)").decode(errors="replace")
    places = [
        (f"ref:{name_id(ref)}", f"ref name {shown(ref)}", ref.encode())
        for ref in refs.splitlines()
    ]
    objects = iter_objects()
    for path in sorted(history_paths(objects)):
        label = f"path name {shown(path)} in history"
        places.append((f"name:{name_id(path)}", label, path.encode()))
    wanted = [oid for oid, kind, _ in objects if kind in {"blob", "commit", "tag"}]
    kinds = {oid: (kind, path) for oid, kind, path in objects}
    for oid, content in read_contents(wanted).items():
        kind, path = kinds[oid]
        label = f"{kind} {oid[:12]}" + (f" ({shown(path)})" if path else "")
        places.append((f"object:{oid}", label, content))
    tracked = git("ls-files", "-z", "-co", "--exclude-standard").split(b"\0")
    for name in (n.decode(errors="replace") for n in tracked if n):
        label = f"working tree path name {shown(name)}"
        places.append((f"name:{name_id(name)}", label, name.encode()))
        file = Path(name)
        if file.is_file() and not file.is_symlink():
            label = f"working tree file {shown(name)}"
            places.append((f"file:{name_id(name)}", label, file.read_bytes()))
    return places


def check_forbidden_terms(accepted: set[str]) -> int:
    """Search the tree, every reachable object, path and ref name for the terms."""
    terms = read_terms()
    if not terms:
        if in_ci():
            print(
                "forbidden-terms: FAIL (FORBIDDEN_TERMS is empty or unset in CI:"
                " is the repository secret missing?)"
            )
            return 1
        print(
            "forbidden-terms: SKIPPED (FORBIDDEN_TERMS is empty or unset;"
            " set it to run the check locally)"
        )
        return 0
    places = places_to_search()
    found: list[tuple[str, str]] = []
    for number, (digest, pattern) in enumerate(terms, start=1):
        found.extend(
            (f"{digest}@{place_id}", f"term {number} ({digest}) in {label}")
            for place_id, label, content in places
            if pattern.search(content)
        )
    print(f"forbidden-terms: searched {len(places)} places for {len(terms)} terms")
    return verdict("forbidden-terms", found, accepted, len(found))


def run_accepted(accepted_file: Path, _report: Path) -> int:
    """Validate the accepted-findings file on its own."""
    count = len(read_acceptances(accepted_file))
    print(f"accepted findings: OK ({count} active acceptance(s) in {accepted_file})")
    return 0


def run_sbom(accepted_file: Path, report: Path) -> int:
    """Validate the accepted-findings file, then the SBOM."""
    read_acceptances(accepted_file)
    return check_sbom(report)


COMMANDS: dict[str, Callable[[Path, Path], int]] = {
    "accepted": run_accepted,
    "sast": lambda f, r: check_sast(r, accepted_ids(f, "sast")),
    "deps": lambda f, r: check_deps(r, accepted_ids(f, "deps")),
    "secrets": lambda f, r: check_secrets(r, accepted_ids(f, "secrets")),
    "sbom": run_sbom,
    "forbidden-terms": lambda f, _r: check_forbidden_terms(
        accepted_ids(f, "forbidden-terms")
    ),
}


def main(argv: list[str]) -> int:
    """Dispatch to one control; see ``security/check.sh`` for the arguments."""
    usage = f"usage: findings.py {'|'.join(COMMANDS)} <accepted-file> [report]"
    command = argv[0] if argv else ""
    if len(argv) < 2 or command not in COMMANDS:  # noqa: PLR2004 -- command and file
        print(usage, file=sys.stderr)
        return 2
    accepted_file = Path(argv[1])
    report = Path(argv[2]) if len(argv) > 2 else Path()  # noqa: PLR2004 -- report
    try:
        return COMMANDS[command](accepted_file, report)
    except CheckError as error:
        print(f"{command}: FAIL\n{error}")
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
