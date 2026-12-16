"""A package that several packages share is checked in the dependency graph of each of them."""

import json
from collections.abc import Mapping

import pytest
from tests.unit.validator.manifests import package, process, skill
from tests.unit.validator.worlds import SCHEMAS, check, context_of, where, world

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.digests import manifest_digest, package_digest
from processgrid.core.validator import Link, validate

EMPTY: JsonObject = {"type": "object", "additionalProperties": False}
USES = "/spec/steps/measure/uses"
DIRECTORIES = [("one", "two"), ("two", "one"), ("zoo", "ant"), ("ant", "zoo")]


def shared(first: str = "one", second: str = "two") -> dict[str, JsonValue]:
    """Return two packages that share worker 1.0.0 and pin different versions of lib.

    The one in the directory ``first`` pins lib 1.0.0, which exports the skill mix that worker
    calls, and the one in ``second`` pins lib 1.1.0, which does not.
    """
    return {
        f"{first}/processgrid.yaml": package(
            "bench", dependencies={"worker": "^1", "lib": "1.0.0"}
        ),
        f"{second}/processgrid.yaml": package(
            "hall", dependencies={"worker": "^1", "lib": "1.1.0"}
        ),
        "worker/processgrid.yaml": package("worker", dependencies={"lib": "^1"}),
        "worker/work.yaml": process("mix@^1", name="work"),
        "lib-old/processgrid.yaml": package("lib", "1.0.0", exports={"skills": ["mix"]}),
        "lib-old/mix.yaml": skill("mix", input_type=EMPTY),
        "lib-new/processgrid.yaml": package("lib", "1.1.0", exports={"skills": ["stir"]}),
        "lib-new/stir.yaml": skill("stir"),
    }


@pytest.mark.parametrize(("first", "second"), DIRECTORIES)
def test_a_shared_package_is_checked_in_every_graph_that_selects_it(
    first: str, second: str
) -> None:
    manifests = shared(first, second)
    found = validate(world(manifests, files={}), SCHEMAS)
    assert where(found) == [("PGV015", "worker/work.yaml", USES)]
    # With lib 1.0.0 in both graphs, the target is there for both.
    manifests[f"{second}/processgrid.yaml"] = package(
        "hall", dependencies={"worker": "^1", "lib": "1.0.0"}
    )
    assert validate(world(manifests, files={}), SCHEMAS) == []


@pytest.mark.parametrize(("first", "second"), DIRECTORIES)
def test_what_follows_from_a_target_is_of_the_graph_it_is_resolved_in(
    first: str, second: str
) -> None:
    manifests = shared(first, second)
    manifests["lib-new/processgrid.yaml"] = package("lib", "1.1.0", exports={"skills": ["mix"]})
    # mix 1.1.0 needs an input that worker does not give, and mix 1.0.0 does not.
    manifests["lib-new/stir.yaml"] = skill("mix", "1.1.0")
    found = validate(world(manifests, files={}), SCHEMAS)
    assert where(found) == [("PGV021", "worker/work.yaml", "/spec/steps/measure/with")]


def test_what_two_graphs_find_alike_is_reported_once() -> None:
    manifests = shared()
    manifests["worker/long.yaml"] = process("a" * 64 + "@^1", name="long")
    manifests["loose.yaml"] = process("gone@^1")
    found = check(["PGV013", "PGV015"], manifests)
    at = [(d.code, d.source) for d in found]
    assert at.count(("PGV013", "worker/long.yaml")) == 1
    assert at.count(("PGV015", "loose.yaml")) == 1


@pytest.mark.parametrize(("first", "second"), DIRECTORIES)
def test_what_two_graphs_correct_differently_is_in_one_order(first: str, second: str) -> None:
    manifests = shared(first, second)
    manifests["worker/work.yaml"] = process("gone@^1", name="work")
    found = check(["PGV015"], manifests)
    assert [d.fix.description if d.fix else "" for d in found] == [
        "Refer to an available Skill, Agent or Process: mix, work.",
        "Refer to an available Skill, Agent or Process: stir, work.",
    ]


@pytest.mark.parametrize("unused", ["a-vendor", "z-vendor"])
def test_a_version_that_is_not_selected_decides_nothing_for_what_it_depends_on(unused: str) -> None:
    manifests = shared()
    del manifests["two/processgrid.yaml"]
    manifests["one/processgrid.yaml"] = package(
        "bench", dependencies={"worker": "^1", "lib": "1.0.0", "vendor": "^2"}
    )
    manifests["vendor/processgrid.yaml"] = package("vendor", "2.0.0")
    # Alone, vendor 1.0.0 would see worker with lib 1.1.0, but no package selects vendor 1.0.0.
    manifests[f"{unused}/processgrid.yaml"] = package("vendor", dependencies={"worker": "^1"})
    assert check(["PGV015", "PGV068"], manifests, files={}) == []
    # What is wrong in it is still found.
    manifests[f"{unused}/p.yaml"] = process("gone@^1")
    assert where(check(["PGV015"], manifests)) == [("PGV015", f"{unused}/p.yaml", USES)]


def locked(manifests: Mapping[str, JsonValue], package_name: str, lib: str, calls: bool) -> bytes:
    """Return the lockfile of a package that selects worker and the version ``lib`` of lib."""
    root = {"1.0.0": "lib-old", "1.1.0": "lib-new"}[lib]

    def digest(directory: str) -> str:
        contents = {
            name.removeprefix(directory + "/"): json.dumps(value).encode()
            for name, value in manifests.items()
            if name.startswith(directory + "/") and not name.endswith("processgrid.yaml")
        }
        return str(package_digest(manifests[f"{directory}/processgrid.yaml"], contents))

    reference: JsonObject = {
        "from": "worker",
        "kind": "Skill",
        "reference": "mix@^1",
        "package": "lib",
        "version": "1.0.0",
        "digest": str(manifest_digest(manifests["lib-old/mix.yaml"])),
    }
    data: JsonObject = {
        "lockfileVersion": 1,
        "package": package_name,
        "packages": {
            "worker": {
                "version": "1.0.0",
                "digest": digest("worker"),
                "dependencies": {"lib": lib},
            },
            "lib": {"version": lib, "digest": digest(root)},
        },
        "references": [reference] if calls else [],
    }
    return json.dumps(data).encode()


@pytest.mark.parametrize(("first", "second"), DIRECTORIES)
def test_a_lockfile_is_compared_with_the_references_of_its_own_graph(
    first: str, second: str
) -> None:
    manifests = shared(first, second)
    files: dict[str, bytes | Link] = {
        name: json.dumps(manifests.pop(name)).encode()
        for name in list(manifests)
        if not name.endswith("processgrid.yaml")
    }
    everything = {
        **manifests,
        **{name: json.loads(str(b, "utf-8")) for name, b in files.items() if isinstance(b, bytes)},
    }
    rules = ["PGV073", "PGV074", "PGV075"]
    files[f"{first}/processgrid.lock"] = locked(everything, "bench", "1.0.0", calls=True)
    files[f"{second}/processgrid.lock"] = locked(everything, "hall", "1.1.0", calls=False)
    assert check(rules, manifests, files=files) == []
    files[f"{first}/processgrid.lock"] = locked(everything, "bench", "1.0.0", calls=False)
    files[f"{second}/processgrid.lock"] = locked(everything, "hall", "1.1.0", calls=True)
    assert set(where(check(rules, manifests, files=files))) == {
        ("PGV073", f"{first}/processgrid.lock", "/references"),
        ("PGV073", f"{second}/processgrid.lock", "/references/0"),
    }


def test_there_are_as_many_views_as_the_graphs_of_a_shared_package_need() -> None:
    manifests = shared()
    context = context_of(manifests)
    first, second = context.views()
    assert first is context
    assert [c.checks("worker/work.yaml") for c in (first, second)] == [True, True]
    assert [c.checks("one/processgrid.yaml") for c in (first, second)] == [True, False]
    assert [c.checks("two/processgrid.yaml") for c in (first, second)] == [False, True]
    assert [c.checks("elsewhere.yaml") for c in (first, second)] == [True, True]
    # A third that selects as the first does needs no view of its own, nor does one apart.
    manifests["three/processgrid.yaml"] = package(
        "annexe", dependencies={"worker": "^1", "lib": "1.0.0"}
    )
    manifests["four/processgrid.yaml"] = package("cellar")
    contexts = context_of(manifests).views()
    assert [c.checks("three/processgrid.yaml") for c in contexts] == [True, False]
    assert [c.checks("four/processgrid.yaml") for c in contexts] == [True, False]
    # Without packages there is one.
    assert len(context_of({"p.yaml": process()}).views()) == 1


def test_a_memo_is_of_one_view() -> None:
    first, second = context_of(shared()).views()
    assert first.memo(("key",), lambda: 1) == 1
    assert second.memo(("key",), lambda: 2) == 2
    assert first.memo(("key",), lambda: 3) == 1


def test_a_graph_that_is_not_reported_on_hides_nothing_in_one_that_is() -> None:
    manifests: dict[str, JsonValue] = {
        "lab/processgrid.yaml": package(dependencies={"worker": "^1", "vendor": "^2"}),
        "vendor/processgrid.yaml": package("vendor", "2.0.0"),
        "worker/processgrid.yaml": package("worker", dependencies={"lib": "^1"}),
        "worker/work.yaml": process("mix@^1", name="work"),
        # No package selects vendor 1.0.0: what its graph lacks is not reported.
        "vendor-old/processgrid.yaml": package("vendor", dependencies={"worker": "^1"}),
    }
    assert where(check(["PGV015", "PGV068"], manifests, files={})) == [
        ("PGV068", "worker/processgrid.yaml", "/spec/dependencies/lib"),
        ("PGV015", "worker/work.yaml", USES),
    ]
