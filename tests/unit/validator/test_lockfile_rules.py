"""The rules of the lockfile: PGV073 to PGV075."""

import json
from collections.abc import Mapping

import pytest
from tests.unit.validator.manifests import package, process, skill
from tests.unit.validator.worlds import check, told, where

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.digests import manifest_digest, package_digest
from processgrid.core.validator import Link

LOCKFILE = ["PGV073", "PGV074", "PGV075"]

SCALE = skill("scale")
SCALE_TEXT = json.dumps(SCALE).encode()
UNITS = package("units", exports={"skills": ["scale"]})
UNITS_DIGEST = str(package_digest(UNITS, {"skills/scale.yaml": SCALE_TEXT}))
SCALE_DIGEST = str(manifest_digest(SCALE))
REFERENCE: JsonObject = {
    "from": "lab",
    "kind": "Skill",
    "reference": "scale@^1.0",
    "package": "units",
    "version": "1.0.0",
    "digest": SCALE_DIGEST,
}


def lockfile(
    *,
    name: str = "lab",
    packages: JsonValue = None,
    references: JsonValue = None,
) -> bytes:
    data: JsonObject = {
        "lockfileVersion": 1,
        "package": name,
        "packages": {"units": {"version": "1.0.0", "digest": UNITS_DIGEST}}
        if packages is None
        else packages,
        "references": [REFERENCE] if references is None else references,
    }
    return json.dumps(data).encode()


def lab(
    lock: bytes | Link | None = None, extra: Mapping[str, JsonValue] | None = None
) -> tuple[dict[str, JsonValue], dict[str, bytes | Link]]:
    """Return the package lab that depends on units and calls its skill scale, and the files."""
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"units": "^1"}),
        "lab/processes/intake.yaml": process("scale@^1.0"),
        "lab/processes/inner.yaml": process("weigh@^1", name="inner"),
        "lab/skills/weigh.yaml": skill("weigh"),
        "units/processgrid.yaml": UNITS,
    }
    manifests.update(extra or {})
    files: dict[str, bytes | Link] = {
        "units/skills/scale.yaml": SCALE_TEXT,
        "lab/processgrid.lock": lockfile() if lock is None else lock,
    }
    return manifests, files


def run(
    lock: bytes | Link | None = None, extra: Mapping[str, JsonValue] | None = None
) -> list[tuple[str, str, str]]:
    manifests, files = lab(lock, extra)
    found = check(LOCKFILE, manifests, files=files)
    return [(d.code, d.pointer, d.message) for d in found]


def test_a_lockfile_that_records_the_graph_matches() -> None:
    assert run() == []
    bench: JsonObject = {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Environment",
        "metadata": {"name": "bench"},
        "spec": {"channels": {"processes": {"intake": {"stable": "1.0.0"}}}},
    }
    unresolved = process("gone@^1", name="broken")
    extra: dict[str, JsonValue] = {"lab/env.yaml": bench, "lab/processes/broken.yaml": unresolved}
    assert run(extra=extra) == []
    manifests, _ = lab()
    assert check(LOCKFILE, manifests) == []


MISMATCH = "The lockfile does not match the package: "


def test_a_lockfile_that_names_another_package_is_reported() -> None:
    manifests, files = lab(lockfile(name="other"))
    found = check(LOCKFILE, manifests, files=files)
    assert where(found) == [("PGV073", "lab/processgrid.lock", "/package")]
    assert told(found) == [
        (MISMATCH + "it names another package than 'lab'.", "Write the lockfile again.")
    ]


def test_a_lockfile_at_the_top_of_a_world() -> None:
    manifests: dict[str, JsonValue] = {"processgrid.yaml": package()}
    files: dict[str, bytes | Link] = {
        "processgrid.lock": lockfile(name="x", packages={}, references=[])
    }
    found = check(LOCKFILE, manifests, files=files)
    assert where(found) == [("PGV073", "processgrid.lock", "/package")]


def test_the_packages_a_lockfile_lists_are_those_of_the_graph() -> None:
    assert run(lockfile(packages={})) == [
        ("PGV073", "/packages", MISMATCH + "it does not list the package 'units'.")
    ]
    extra: JsonValue = {
        "units": {"version": "1.0.0", "digest": UNITS_DIGEST},
        "tools": {"version": "1.0.0", "digest": UNITS_DIGEST},
    }
    assert run(lockfile(packages=extra)) == [
        ("PGV073", "/packages/tools", MISMATCH + "'tools' is not in the dependency graph.")
    ]
    other: JsonValue = {"units": {"version": "2.0.0", "digest": UNITS_DIGEST}}
    assert run(lockfile(packages=other)) == [
        (
            "PGV073",
            "/packages/units/version",
            MISMATCH + "the version of 'units' does not satisfy every range on it.",
        )
    ]


def test_a_locked_version_satisfies_every_range_of_the_graph() -> None:
    base = package("base", "1.2.0")
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"units": "^1", "base": "^1.1"}),
        "units/processgrid.yaml": package("units", dependencies={"base": "^1.2"}),
        "base/processgrid.yaml": base,
    }
    units_digest = str(package_digest(manifests["units/processgrid.yaml"], {}))
    base_digest = str(package_digest(base, {}))
    locked: dict[str, JsonValue] = {
        "units": {
            "version": "1.0.0",
            "digest": units_digest,
            "dependencies": {"base": "1.2.0"},
        },
        "base": {"version": "1.2.0", "digest": base_digest},
    }
    files: dict[str, bytes | Link] = {
        "lab/processgrid.lock": lockfile(packages=locked, references=[])
    }
    assert check(LOCKFILE, manifests, files=files) == []
    locked["base"] = {"version": "1.1.0", "digest": base_digest}
    files["lab/processgrid.lock"] = lockfile(packages=locked, references=[])
    assert where(check(LOCKFILE, manifests, files=files)) == [
        ("PGV073", "lab/processgrid.lock", "/packages/base/version")
    ]


def test_the_references_a_lockfile_records_are_those_into_other_packages() -> None:
    assert run(lockfile(references=[])) == [
        (
            "PGV073",
            "/references",
            MISMATCH + "it does not record the reference 'scale@^1.0' of 'lab'.",
        )
    ]
    made_by_none: JsonValue = {**REFERENCE, "reference": "scale@^1"}
    assert run(lockfile(references=[REFERENCE, made_by_none])) == [
        ("PGV073", "/references/1", MISMATCH + "no manifest of the graph makes this reference.")
    ]
    as_agent: JsonValue = {**REFERENCE, "kind": "Agent"}
    assert run(lockfile(references=[REFERENCE, as_agent]))[0][1] == "/references/1"
    elsewhere: JsonValue = {**REFERENCE, "package": "lab"}
    assert run(lockfile(references=[elsewhere])) == [
        ("PGV073", "/references/0/package", MISMATCH + "the reference resolves into 'units'.")
    ]
    later: JsonValue = {**REFERENCE, "version": "1.1.0"}
    assert run(lockfile(references=[later])) == [
        (
            "PGV073",
            "/references/0/version",
            MISMATCH + "the reference resolves to the version 1.0.0.",
        )
    ]
    assert run(lockfile(references=[{**REFERENCE, "version": "1.0.0+b"}])) == []


def test_without_a_graph_only_the_name_is_compared() -> None:
    manifests, files = lab(lockfile(name="other", packages={}, references=[]))
    manifests["lab/processgrid.yaml"] = package(dependencies={"units": "^2"})
    assert where(check(LOCKFILE, manifests, files=files)) == [
        ("PGV073", "lab/processgrid.lock", "/package")
    ]


READING = ["PGV001", "PGV002", "PGV003"]


@pytest.mark.parametrize(
    ("lock", "found"),
    [
        (b"lockfileVersion: [", ("PGV001", "")),
        (b"package: lab\npackage: lab\n", ("PGV002", "")),
        (b"lockfileVersion: .nan\n", ("PGV003", "/lockfileVersion")),
    ],
)
def test_a_lockfile_that_cannot_be_read_is_reported_and_not_checked(
    lock: bytes, found: tuple[str, str]
) -> None:
    manifests, files = lab(lock)
    reported = check([*READING, *LOCKFILE], manifests, files=files)
    assert [(d.code, d.source, d.pointer, d.severity) for d in reported] == [
        (found[0], "lab/processgrid.lock", found[1], "error")
    ]
    assert reported[0].message.startswith(("The file is not one YAML", "The key", "The value"))


def test_the_reading_of_a_lockfile_is_reported_by_its_code_alone() -> None:
    manifests, files = lab(b"lockfileVersion: [")
    assert check(["PGV002", "PGV003", *LOCKFILE], manifests, files=files) == []
    manifests, files = lab(b"lockfileVersion: .nan\n")
    assert check(["PGV001", "PGV002", *LOCKFILE], manifests, files=files) == []
    manifests, files = lab(b"a: 1\na: 2\n")
    assert check(["PGV001", "PGV003", *LOCKFILE], manifests, files=files) == []


@pytest.mark.parametrize(
    ("lock", "found"),
    [
        (b"- 1\n", [("PGS002", "")]),
        (
            b"lockfileVersion: 2\n",
            [("PGS001", ""), ("PGS004", "/lockfileVersion")],
        ),
        (lockfile(references="scale@^1.0"), [("PGS002", "/references")]),
        (
            lockfile(references=[{k: v for k, v in REFERENCE.items() if k != "digest"}]),
            [("PGS001", "/references/0")],
        ),
    ],
)
def test_a_lockfile_its_schema_rejects_is_reported_and_not_checked(
    lock: bytes, found: list[tuple[str, str]]
) -> None:
    manifests, files = lab(lock)
    reported = check([*READING, *LOCKFILE], manifests, files=files)
    assert [(d.code, d.pointer) for d in reported] == found
    assert {(d.source, d.severity) for d in reported} == {("lab/processgrid.lock", "error")}


def test_the_schema_of_a_lockfile_reports_what_it_finds_as_for_a_manifest() -> None:
    renamed = {**{k: v for k, v in REFERENCE.items() if k != "digest"}, "xdigest": SCALE_DIGEST}
    manifests, files = lab(lockfile(references=[renamed]))
    found = check(LOCKFILE, manifests, files=files)
    assert where(found) == [
        ("PGS001", "lab/processgrid.lock", "/references/0"),
        ("PGS005", "lab/processgrid.lock", "/references/0/xdigest"),
    ]
    assert [d.message for d in found] == [
        'Required property is missing: the required members ["digest"] are missing',
        'Object has a property that is not allowed: "xdigest"',
    ]


def test_a_lockfile_that_is_a_link_is_not_read() -> None:
    manifests, files = lab(Link("elsewhere"))
    assert check([*READING, *LOCKFILE], manifests, files=files) == []


def test_a_package_without_a_lockfile_or_a_descriptor_is_not_checked() -> None:
    manifests, files = lab()
    del files["lab/processgrid.lock"]
    assert check(LOCKFILE, manifests, files=files) == []
    manifests, files = lab()
    manifests["lab/processgrid.yaml"] = {"kind": "Package", "metadata": {"name": "lab"}}
    found = check(LOCKFILE, manifests, files=files)
    assert [d.code for d in found if d.code.startswith("PGV")] == []


def test_a_reference_recorded_twice_is_reported_at_the_second() -> None:
    entries: JsonValue = [REFERENCE, {**REFERENCE, "digest": UNITS_DIGEST}, REFERENCE]
    found = run(lockfile(references=entries))
    assert [f for f in found if f[0] == "PGV074"] == [
        ("PGV074", "/references/1", "The reference 'scale@^1.0' of 'lab' is recorded twice."),
        ("PGV074", "/references/2", "The reference 'scale@^1.0' of 'lab' is recorded twice."),
    ]
    manifests, files = lab(lockfile(references=[REFERENCE, REFERENCE]))
    # The schema's uniqueItems would reject the repeat too: it is checked without it, so that the
    # one diagnostic of the mistake is PGV074's.
    twice = check([*READING, *LOCKFILE], manifests, files=files)
    assert where(twice) == [("PGV074", "lab/processgrid.lock", "/references/1")]
    assert told(twice)[0][1] == "Remove one of the entries."


WRONG = "sha256:" + "0" * 64


def test_a_digest_that_is_not_that_of_its_content_is_reported() -> None:
    locked: JsonValue = {"units": {"version": "1.0.0", "digest": WRONG}}
    manifests, files = lab(lockfile(packages=locked, references=[{**REFERENCE, "digest": WRONG}]))
    found = check(LOCKFILE, manifests, files=files)
    assert where(found) == [
        ("PGV075", "lab/processgrid.lock", "/packages/units/digest"),
        ("PGV075", "lab/processgrid.lock", "/references/0/digest"),
    ]
    assert told(found) == [
        (
            f"The content of 'units' has the digest {UNITS_DIGEST}, not {WRONG}.",
            "Restore the content, or write the lockfile again.",
        ),
        (
            f"The content of 'scale' has the digest {SCALE_DIGEST}, not {WRONG}.",
            "Restore the content, or write the lockfile again.",
        ),
    ]


def test_a_digest_of_content_that_is_not_known_is_not_compared() -> None:
    locked: JsonValue = {"units": {"version": "1.0.0", "digest": WRONG}}
    entries: JsonValue = [
        {**REFERENCE, "digest": WRONG, "version": "2.0.0"},
        {**REFERENCE, "digest": WRONG, "reference": "other@^1"},
        {**REFERENCE, "digest": WRONG, "package": "tools"},
        {**REFERENCE, "digest": WRONG, "kind": "Agent"},
    ]
    manifests, files = lab(
        lockfile(packages=locked, references=entries),
        {"units/skills/extra.yaml": skill("extra")},
    )
    found = check(LOCKFILE, manifests, files=files)
    assert [d.code for d in found if d.code == "PGV075"] == []
    other: JsonValue = {"units": {"version": "1.0.1", "digest": WRONG}}
    manifests, files = lab(lockfile(packages=other))
    found = check(LOCKFILE, manifests, files=files)
    assert [d.code for d in found if d.code == "PGV075"] == []


def test_a_lockfile_with_an_entry_its_schema_rejects_is_not_checked() -> None:
    found = run(lockfile(references=[REFERENCE, {"from": "lab"}]))
    assert found
    assert {code for code, _, _ in found} == {"PGS001"}


def test_each_lockfile_is_checked_after_one_that_is_not() -> None:
    manifests, files = lab(b"lockfileVersion: [")
    files["units/processgrid.lock"] = lockfile(name="other", packages={}, references=[])
    found = check(LOCKFILE, manifests, files=files)
    assert where(found) == [("PGV073", "units/processgrid.lock", "/package")]


def test_the_references_of_a_package_are_found_among_those_of_others() -> None:
    manifests, files = lab()
    files["zoo/processgrid.lock"] = lockfile(name="zoo", references=[{**REFERENCE, "from": "zoo"}])
    manifests["zoo/processgrid.yaml"] = package("zoo", dependencies={"units": "^1"})
    manifests["zoo/processes/intake.yaml"] = process("scale@^1.0")
    assert check(LOCKFILE, manifests, files=files) == []


def test_every_reference_of_a_manifest_is_looked_at() -> None:
    steps: JsonObject = {
        "a": {"kind": "skill", "uses": "gone@^1", "with": {}, "next": "b"},
        "b": {"kind": "skill", "uses": "weigh@^1", "with": {}, "next": "c"},
        "c": {"kind": "skill", "uses": "scale@^1.0", "with": {}, "next": "done"},
        "done": {"kind": "end", "output": {}},
    }
    three = process()
    spec = three["spec"]
    assert isinstance(spec, dict)
    spec.update({"start": "a", "steps": steps})
    manifests, files = lab()
    manifests["lab/processes/intake.yaml"] = three
    assert check(LOCKFILE, manifests, files=files) == []


def test_every_package_listed_is_looked_at() -> None:
    listed: JsonValue = {
        "tools": {"version": "1.0.0", "digest": UNITS_DIGEST},
        "units": {"version": "2.0.0", "digest": UNITS_DIGEST},
    }
    assert [pointer for _, pointer, _ in run(lockfile(packages=listed))] == [
        "/packages/tools",
        "/packages/units/version",
    ]


def test_the_schema_diagnostics_of_a_lockfile_point_into_it_as_written() -> None:
    malformed: JsonObject = {**REFERENCE, "reference": "weigh@^1.0", "digest": "x"}
    # The repetition before it does not move the entry, and is not lost.
    manifests, files = lab(lockfile(references=[REFERENCE, REFERENCE, malformed]))
    found = check([*READING, *LOCKFILE], manifests, files=files)
    assert [(d.code, d.pointer) for d in found] == [
        ("PGV074", "/references/1"),
        ("PGS014", "/references/2/digest"),
    ]
    # Two equal entries that are malformed are each reported, and the repetition once.
    manifests, files = lab(lockfile(references=[malformed, REFERENCE, malformed]))
    found = check([*READING, *LOCKFILE], manifests, files=files)
    assert [(d.code, d.pointer) for d in found] == [
        ("PGS014", "/references/0/digest"),
        ("PGV074", "/references/2"),
        ("PGS014", "/references/2/digest"),
    ]


def test_an_entry_without_an_identity_repeats_none() -> None:
    nameless: JsonObject = {k: v for k, v in REFERENCE.items() if k != "from"}
    for entry in (nameless, "scale@^1.0", {**REFERENCE, "kind": 1}, {**REFERENCE, "reference": 1}):
        manifests, files = lab(lockfile(references=[entry, entry]))
        found = check([*READING, *LOCKFILE], manifests, files=files)
        assert {d.pointer.split("/")[2] for d in found} == {"0", "1"}
        assert {d.code for d in found} & {"PGV074", "PGS011"} == set()


def versions(recorded: str, *supplied: str) -> tuple[dict[str, JsonValue], dict[str, bytes | Link]]:
    """Return lab, whose lockfile records a version of units, and the versions supplied."""
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"units": "^1"}),
        "lab/processes/intake.yaml": process("scale@^1.0"),
    }
    digests: dict[str, str] = {}
    files: dict[str, bytes | Link] = {}
    for version in supplied:
        units = package("units", version, exports={"skills": ["scale"]})
        scale = skill("scale", version)
        content = json.dumps(scale).encode()
        manifests[f"units-{version}/processgrid.yaml"] = units
        files[f"units-{version}/skills/scale.yaml"] = content
        digests[f"units {version}"] = str(package_digest(units, {"skills/scale.yaml": content}))
        digests[f"scale {version}"] = str(manifest_digest(scale))
    entry: JsonObject = {"version": recorded, "digest": digests.get(f"units {recorded}", WRONG)}
    reference: JsonObject = {
        **REFERENCE,
        "version": recorded,
        "digest": digests.get(f"scale {recorded}", WRONG),
    }
    files["lab/processgrid.lock"] = lockfile(packages={"units": entry}, references=[reference])
    return manifests, files


def test_a_lockfile_that_records_an_older_version_in_the_range_matches() -> None:
    for recorded in ("1.0.0", "1.2.0"):
        manifests, files = versions(recorded, "1.0.0", "1.2.0")
        assert check([*LOCKFILE, "PGV015"], manifests, files=files) == []


def test_only_a_valid_lockfile_decides_what_is_selected() -> None:
    manifests, files = versions("1.0.0", "1.0.0", "1.2.0")
    # scale 1.2.0 is the only one that satisfies this reference: the older version hides it.
    manifests["lab/processes/intake.yaml"] = process("scale@^1.2")
    missing = [("PGV015", "lab/processes/intake.yaml", "/spec/steps/measure/uses")]
    assert where(check(["PGV015"], manifests, files=files)) == missing
    lock = files["lab/processgrid.lock"]
    assert isinstance(lock, bytes)
    for other in (lock.replace(b'"lockfileVersion": 1', b'"lockfileVersion": 2'), b"a: ["):
        files["lab/processgrid.lock"] = other
        assert check(["PGV015"], manifests, files=files) == []
    del files["lab/processgrid.lock"]
    assert check(["PGV015"], manifests, files=files) == []


def test_a_recorded_version_that_is_not_supplied_is_reported() -> None:
    manifests, files = versions("1.1.0", "1.0.0", "1.2.0")
    found = check(LOCKFILE, manifests, files=files)
    assert [(d.pointer, d.message) for d in found] == [
        ("/packages/units/version", MISMATCH + "no version 1.1.0 of 'units' is available."),
        ("/references/0/version", MISMATCH + "the reference resolves to the version 1.2.0."),
    ]


def chain(
    units: JsonValue = None, version: str = "1.0.0"
) -> tuple[dict[str, JsonValue], dict[str, bytes | Link]]:
    """Return lab, which depends on units, which depends on base, with a lockfile of lab.

    ``units`` are the ``dependencies`` its lockfile records for units at ``version``.
    """
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"units": "^1"}),
        "units/processgrid.yaml": package("units", dependencies={"base": "^1.1"}),
        "base/processgrid.yaml": package("base", "1.2.0"),
        "base-old/processgrid.yaml": package("base", "1.0.0"),
    }
    digest = {
        name: str(package_digest(manifests[f"{name}/processgrid.yaml"], {}))
        for name in ("units", "base")
    }
    locked: JsonObject = {"version": version, "digest": digest["units"]}
    if units is not None:
        locked["dependencies"] = units
    packages: JsonObject = {"units": locked, "base": {"version": "1.2.0", "digest": digest["base"]}}
    return manifests, {"lab/processgrid.lock": lockfile(packages=packages, references=[])}


def chained(units: JsonValue = None, version: str = "1.0.0") -> list[tuple[str, str]]:
    manifests, files = chain(units, version)
    found = check(LOCKFILE, manifests, files=files)
    assert {d.code for d in found} <= {"PGV073"}
    return [(d.pointer, d.message.removeprefix(MISMATCH)) for d in found]


def test_the_dependencies_a_lockfile_records_are_the_direct_ones() -> None:
    at = "/packages/units/dependencies"
    assert chained({"base": "1.2.0"}) == []
    assert chained({"base": "1.2.0+b"}) == []
    assert chained({"base": "1.2.0", "tools": "1.0.0"}) == [
        (at + "/tools", "'units' does not depend on 'tools' directly.")
    ]
    assert chained({"tools": "1.0.0"}) == [
        (at, "it does not record the dependency of 'units' on 'base'."),
        (at + "/tools", "'units' does not depend on 'tools' directly."),
    ]
    assert chained({"base": "1.0.0"}) == [
        (at + "/base", "the version of 'base' selected is 1.2.0.")
    ]


def test_dependencies_that_are_left_out_are_reported_at_the_entry_they_belong_to() -> None:
    missing = "it does not record the dependency of 'units' on 'base'."
    assert chained() == [("/packages/units", missing)]
    assert chained({}) == [("/packages/units/dependencies", missing)]


def test_the_dependencies_of_a_version_that_is_not_selected_are_not_compared() -> None:
    # What another version of units depends on is not known.
    assert [pointer for pointer, _ in chained({"tools": "1.0.0"}, "1.5.0")] == [
        "/packages/units/version"
    ]
    assert [pointer for pointer, _ in chained({"tools": "1.0.0"}, "2.0.0")] == [
        "/packages/units/version"
    ]
