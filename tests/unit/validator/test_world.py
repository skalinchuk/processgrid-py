"""The world of static validation: documents, files and contexts, from a case or from packages."""

import json
from datetime import UTC, datetime
from fractions import Fraction

import pytest

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, Unreadable
from processgrid.core.validator import validate
from processgrid.core.validator.engine import accept
from processgrid.core.validator.instants import instant_of
from processgrid.core.validator.world import (
    CONTAINED_KINDS,
    Document,
    Engine,
    Environment,
    Link,
    RegisteredVersion,
    Registry,
    Transition,
    World,
    followed,
    is_descriptor_name,
    is_manifest_file,
    listed_paths,
    nearest_root,
    root_of,
)

ENVIRONMENT: JsonObject = {
    "apiVersion": "processgrid/v1alpha1",
    "kind": "Environment",
    "metadata": {"name": "bench"},
    "spec": {},
}


def descriptor(**spec: JsonValue) -> JsonObject:
    return {
        "apiVersion": "processgrid/v1alpha1",
        "kind": "Package",
        "metadata": {"name": "lab", "version": "1.0.0"},
        "spec": dict(spec),
    }


def names(world: World) -> list[str]:
    return sorted(document.name for document in world.documents)


def test_a_document_is_read_by_the_syntax_of_its_name() -> None:
    assert Document("a.yaml", b"a: 1\n").read() == Parsed({"a": 1})
    assert Document("a.json", b'{"a": 1}').read() == Parsed({"a": 1})
    # YAML that is not JSON is refused by the JSON reader.
    assert isinstance(Document("a.json", b"a: 1\n").read(), Unreadable)
    reading = Document("dir/a.yaml", b"a: 1\n---\nb: 2\n").read()
    assert isinstance(reading, Unreadable)
    assert reading.diagnostics[0].source == "dir/a.yaml"
    unread = Document("dir/a.json", b"[").read()
    assert isinstance(unread, Unreadable)
    assert unread.diagnostics[0].source == "dir/a.json"
    assert Document("a.yaml", Parsed([1])).read() == Parsed([1])


def test_two_documents_of_one_name_are_refused() -> None:
    with pytest.raises(ValueError, match=r"^two documents have the same name$"):
        World((Document("a.yaml", b""), Document("a.yaml", b"")))
    assert World((Document("a.yaml", b""), Document("b.yaml", b""))).names == {"a.yaml", "b.yaml"}


@pytest.mark.parametrize(
    ("name", "roots", "root"),
    [
        ("lab/skills/a.yaml", frozenset({"lab"}), "lab"),
        ("lab/skills/a.yaml", frozenset({"lab", "lab/skills"}), "lab/skills"),
        ("lab/processgrid.yaml", frozenset({"lab"}), "lab"),
        ("other/a.yaml", frozenset({"lab"}), None),
        ("a.yaml", frozenset({"lab"}), None),
        ("a.yaml", frozenset({""}), ""),
        ("lab/a.yaml", frozenset({"", "lab"}), "lab"),
        ("other/a.yaml", frozenset({"", "lab"}), ""),
        ("labs/a.yaml", frozenset({"lab"}), None),
        # A root is a directory above the name, never the name itself.
        ("lab", frozenset({"lab"}), None),
        # A name that climbs out of the top or starts at / is never below the top.
        ("../out/p.yaml", frozenset({""}), None),
        ("..", frozenset({""}), None),
        ("/abs/p.yaml", frozenset({""}), None),
        ("../out/p.yaml", frozenset({"", "../out"}), "../out"),
        ("/abs/p.yaml", frozenset({"", "/abs"}), "/abs"),
        ("..x/p.yaml", frozenset({""}), ""),
    ],
)
def test_the_nearest_root_above_a_name(name: str, roots: frozenset[str], root: str | None) -> None:
    assert nearest_root(name, roots) == root


def test_descriptor_names_and_their_roots() -> None:
    assert is_descriptor_name("processgrid.yaml")
    assert is_descriptor_name("lab/processgrid.yaml")
    assert not is_descriptor_name("lab/myprocessgrid.yaml")
    assert not is_descriptor_name("processgrid.yml")
    assert root_of("processgrid.yaml") == ""
    assert root_of("lab/units/processgrid.yaml") == "lab/units"
    assert root_of("labX/processgrid.yaml") == "labX"


def test_the_paths_a_descriptor_lists() -> None:
    assert listed_paths(descriptor(manifests=["skills", 3, "a.json"])) == ("skills", "a.json")
    assert listed_paths(descriptor()) is None
    assert listed_paths({"spec": "x"}) is None
    assert listed_paths([]) is None


@pytest.mark.parametrize(
    ("relative", "listed", "manifest"),
    [
        ("skills/a.yaml", None, True),
        ("skills/a.yml", None, True),
        ("a.json", None, False),
        ("prompts/a.md", None, False),
        ("processgrid.yaml", None, False),
        ("skills/a.yaml", ("skills",), True),
        ("skills/deep/a.yml", ("skills",), True),
        ("skills/a.md", ("skills",), False),
        ("skillset/a.yaml", ("skills",), False),
        ("other/a.yaml", ("skills",), False),
        ("one.json", ("one.json",), True),
        ("skills", ("skills",), True),
    ],
)
def test_which_files_are_files_of_manifests(
    relative: str, listed: tuple[str, ...] | None, manifest: bool
) -> None:
    assert is_manifest_file(relative, listed) is manifest


def test_a_case_gives_its_manifests_already_read() -> None:
    world = World.from_case({"manifests": {"environments/bench.yaml": ENVIRONMENT}})
    assert world.documents == (Document("environments/bench.yaml", Parsed(ENVIRONMENT)),)
    assert world.files is None
    assert world.environment is None
    assert world.registry is None
    assert world.now is None


def test_the_files_of_a_case_and_those_read_as_manifests() -> None:
    world = World.from_case(
        {
            "manifests": {
                "lab/processgrid.yaml": descriptor(manifests=["skills"]),
                "units/processgrid.yaml": descriptor(),
                "other/processgrid.yaml": ENVIRONMENT,
            },
            "files": {
                "lab/skills/a.yaml": "a: 1\n",
                "lab/prompts/b.yaml": "b: 1\n",
                "lab/skills/c.md": "text",
                "units/x.yml": {"type": "bytes", "base64": "eDogMQo="},
                "units/link.yaml": {"type": "link", "target": "x.yml"},
                "loose.yaml": "c: 1\n",
                "other/d.yaml": "d: 1\n",
            },
        }
    )
    assert names(world) == [
        "lab/processgrid.yaml",
        "lab/skills/a.yaml",
        "loose.yaml",
        "other/d.yaml",
        "other/processgrid.yaml",
        "units/processgrid.yaml",
        "units/x.yml",
    ]
    assert world.files is not None
    assert world.files["units/x.yml"] == b"x: 1\n"
    assert world.files["units/link.yaml"] == Link("x.yml")
    assert world.files["lab/skills/c.md"] == b"text"
    read = {d.name: d.content for d in world.documents}
    assert read["lab/skills/a.yaml"] == b"a: 1\n"


def test_a_package_manifest_under_another_name_is_no_descriptor() -> None:
    # "lab-package.yaml" is as long as "processgrid.yaml": were it a descriptor, its root would be
    # "abc", whose manifests are only those of "skills".
    world = World.from_case(
        {
            "manifests": {"abc/lab-package.yaml": descriptor(manifests=["skills"])},
            "files": {"abc/x.yaml": "x: 1\n"},
        }
    )
    assert names(world) == ["abc/lab-package.yaml", "abc/x.yaml"]


def test_a_descriptor_at_the_top_makes_the_whole_case_one_package() -> None:
    world = World.from_case(
        {
            "manifests": {"processgrid.yaml": descriptor(manifests=["skills"])},
            "files": {"skills/a.yaml": "a: 1\n", "b.yaml": "b: 1\n"},
        }
    )
    assert names(world) == ["processgrid.yaml", "skills/a.yaml"]


LAB = b"kind: Package\nspec: {manifests: [skills]}\n"
"""A descriptor, as a file, that looks for manifests only in ``skills``."""


def test_a_descriptor_file_decides_which_files_are_manifests_as_an_embedded_one() -> None:
    files: JsonObject = {
        "lab/processgrid.yaml": LAB.decode(),
        "lab/skills/a.yaml": "a: 1\n",
        "lab/prompts/b.yaml": "b: 1\n",
    }
    world = World.from_case({"manifests": {}, "files": files})
    assert names(world) == ["lab/processgrid.yaml", "lab/skills/a.yaml"]
    read = {d.name: d.content for d in world.documents}
    assert read["lab/processgrid.yaml"] == LAB


def test_a_descriptor_file_at_the_top_makes_the_whole_case_one_package() -> None:
    files: JsonObject = {"processgrid.yaml": LAB.decode(), "skills/a.yaml": "a: 1\n", "b.yaml": "b"}
    world = World.from_case({"manifests": {}, "files": files})
    assert names(world) == ["processgrid.yaml", "skills/a.yaml"]


def test_a_descriptor_file_inside_another_package_is_the_root_of_its_own() -> None:
    # Each is read wherever it lies, inside the paths the outer descriptor lists (skills) or not
    # (other), and the nearest root above a file decides whether it is a manifest.
    files: JsonObject = {
        "lab/other/processgrid.yaml": "kind: Package\n",
        "lab/other/c.yaml": "c: 1\n",
        "lab/processgrid.yaml": LAB.decode(),
        "lab/skills/processgrid.yaml": "kind: Package\nspec: {manifests: [none]}\n",
        "lab/skills/a.yaml": "a: 1\n",
        "lab/skills/b/x.yaml": "x: 1\n",
    }
    world = World.from_case({"manifests": {}, "files": files})
    assert names(world) == [
        "lab/other/c.yaml",
        "lab/other/processgrid.yaml",
        "lab/processgrid.yaml",
        "lab/skills/processgrid.yaml",
    ]
    context, _ = accept(world, _spec.schema_set())
    assert set(context.resolver.packages) == {"lab", "lab/other", "lab/skills"}


def test_an_outer_descriptor_file_read_after_a_nested_one_changes_nothing() -> None:
    # Whatever the order of the files, the package below owns what lies below it.
    files: JsonObject = {
        "lab/skills/w/processgrid.yaml": "kind: Package\nspec: {manifests: [p]}\n",
        "lab/skills/w/p/a.yaml": "a: 1\n",
        "lab/skills/w/b.yaml": "b: 1\n",
        "lab/processgrid.yaml": LAB.decode(),
        "lab/skills/c.yaml": "c: 1\n",
    }
    world = World.from_case({"manifests": {}, "files": files})
    assert names(world) == [
        "lab/processgrid.yaml",
        "lab/skills/c.yaml",
        "lab/skills/w/p/a.yaml",
        "lab/skills/w/processgrid.yaml",
    ]


def test_a_descriptor_file_that_cannot_be_read_lists_nothing() -> None:
    files: JsonObject = {"lab/processgrid.yaml": "a: [", "lab/x/a.yaml": "a: 1\n", "b.yaml": "b"}
    world = World.from_case({"manifests": {}, "files": files})
    assert names(world) == ["b.yaml", "lab/processgrid.yaml", "lab/x/a.yaml"]
    nested = World.from_case(
        {
            "manifests": {},
            "files": {**files, "lab/x/processgrid.yaml": "kind: Package\nspec: {manifests: []}\n"},
        }
    )
    # The descriptor that cannot be read makes no root, so the one below it is a root of its own,
    # which lists no path: its file is no manifest.
    assert names(nested) == ["b.yaml", "lab/processgrid.yaml", "lab/x/processgrid.yaml"]
    context, _ = accept(nested, _spec.schema_set())
    assert set(context.resolver.packages) == {"lab/x"}
    assert set(context.unreadable) == {"lab/processgrid.yaml"}


def test_an_embedded_descriptor_inside_another_package_is_the_root_of_its_own() -> None:
    world = World.from_case(
        {
            "manifests": {
                "lab/processgrid.yaml": descriptor(manifests=["skills"]),
                "lab/skills/processgrid.yaml": descriptor(manifests=["none"]),
                "lab/units/processgrid.yaml": descriptor(),
            },
            "files": {
                "lab/skills/a.yaml": "a: 1\n",
                "lab/b.yaml": "b: 1\n",
                "lab/units/c.yaml": "c: 1\n",
            },
        }
    )
    assert names(world) == [
        "lab/processgrid.yaml",
        "lab/skills/processgrid.yaml",
        "lab/units/c.yaml",
        "lab/units/processgrid.yaml",
    ]
    context, _ = accept(world, _spec.schema_set())
    assert set(context.resolver.packages) == {"lab", "lab/skills", "lab/units"}


@pytest.mark.parametrize(
    "skipped",
    [
        {"processgrid.yaml": {"type": "link", "target": "x.txt"}},
        {"processgrid.yaml": "kind: Skill\n"},
        {"processgrid.yaml": "a: ["},
        {"a/processgrid.yaml": "kind: Package\n", "a/b/processgrid.yaml": "kind: Package\n"},
    ],
)
def test_a_descriptor_file_after_one_that_describes_nothing_is_read(skipped: JsonObject) -> None:
    # The descriptor of zz lies deeper than files named as a descriptor that describe no package
    # around it: a link, a manifest of another kind, one that cannot be read, packages beside it.
    files: JsonObject = {
        **skipped,
        "zz/y/x/processgrid.yaml": LAB.decode(),
        "zz/y/x/skills/a.yaml": "a: 1\n",
        "zz/y/x/b.yaml": "b: 1\n",
    }
    world = World.from_case({"manifests": {}, "files": files})
    assert "zz/y/x/skills/a.yaml" in names(world)
    assert "zz/y/x/b.yaml" not in names(world)


@pytest.mark.parametrize("value", [5, ["kind", "Package"], None])
def test_a_descriptor_that_is_not_an_object_describes_no_package(value: JsonValue) -> None:
    world = World.from_case({"manifests": {"processgrid.yaml": value}, "files": {"b.yaml": "b"}})
    assert names(world) == ["b.yaml", "processgrid.yaml"]
    text = "- kind\n- Package\n"
    as_file = World.from_case({"manifests": {}, "files": {"processgrid.yaml": text, "b.yaml": "b"}})
    assert names(as_file) == ["b.yaml", "processgrid.yaml"]


def test_a_file_named_as_a_descriptor_of_another_kind_is_a_manifest_of_no_package() -> None:
    files: JsonObject = {
        "processgrid.yaml": "kind: Skill\nspec: {manifests: [skills]}\n",
        "b.yaml": "b: 1\n",
    }
    world = World.from_case({"manifests": {}, "files": files})
    assert names(world) == ["b.yaml", "processgrid.yaml"]


def test_a_hidden_or_linked_descriptor_file_is_no_manifest() -> None:
    files: JsonObject = {
        ".hidden/processgrid.yaml": LAB.decode(),
        ".hidden/b.yaml": "b: 1\n",
        "lab/processgrid.yaml": {"type": "link", "target": "../x.txt"},
        "lab/a.yaml": "a: 1\n",
        "x.txt": LAB.decode(),
    }
    world = World.from_case({"manifests": {}, "files": files})
    assert names(world) == ["lab/a.yaml"]


def test_the_contexts_of_a_case() -> None:
    world = World.from_case(
        {
            "manifests": {"a.yaml": ENVIRONMENT},
            "environment": {"name": "bench", "secrets": ["s/a"], "principals": ["user:x"]},
            "registry": {
                "versions": [{"manifest": ENVIRONMENT, "state": "released"}],
                "transition": {"kind": "Skill", "name": "a", "version": "1.0.0", "to": "retired"},
            },
            "now": "2026-03-01T10:00:00Z",
        }
    )
    assert world.environment == Environment("bench", frozenset({"s/a"}), frozenset({"user:x"}))
    assert world.registry == Registry(
        (RegisteredVersion(ENVIRONMENT, "released"),), Transition("Skill", "a", "1.0.0", "retired")
    )
    assert world.now is None
    assert world.checked_at == instant_of(datetime(2026, 3, 1, 10, tzinfo=UTC))


def test_the_lists_a_context_leaves_out_are_empty() -> None:
    world = World.from_case(
        {"manifests": {"a.yaml": ENVIRONMENT}, "environment": {"name": "bench"}, "registry": {}}
    )
    assert world.environment == Environment("bench")
    assert world.registry == Registry()


@pytest.mark.parametrize(
    ("given", "message"),
    [
        ({}, "the manifests is not an object"),
        ({"manifests": {}, "files": []}, "the files is not an object"),
        ({"manifests": {}, "files": {"a": 1}}, "the file a is not text, bytes or a link"),
        ({"manifests": {}, "files": {"a": {"type": "other"}}}, "is not text, bytes or a link"),
        ({"manifests": {}, "files": {"a": {"type": "bytes", "base64": "!"}}}, "not base64"),
        ({"manifests": {}, "environment": []}, "the environment is not an object"),
        ({"manifests": {}, "registry": []}, "the registry is not an object"),
        ({"manifests": {}, "registry": {"versions": [1]}}, "a version is not an object"),
        ({"manifests": {}, "registry": {"transition": 1}}, "the transition is not an object"),
    ],
)
def test_a_given_the_case_format_rejects_is_refused(given: JsonObject, message: str) -> None:
    with pytest.raises(ValueError, match=message):
        World.from_case(given)


def test_package_directories_are_read_from_their_bytes() -> None:
    lab: dict[str, bytes | Link] = {
        "processgrid.yaml": b"apiVersion: processgrid/v1alpha1\nkind: Package\n"
        b"metadata: {name: lab, version: 1.0.0}\nspec: {manifests: [skills]}\n",
        "skills/a.yaml": b"a: 1\n",
        "prompts/p.yaml": b"p: 1\n",
        "skills/l.yaml": Link("a.yaml"),
    }
    units: dict[str, bytes | Link] = {"processgrid.yaml": b"[", "x.yaml": b"x: 1\n"}
    top: dict[str, bytes | Link] = {"processgrid.yaml": b"k: 1\n", "y.yml": b"y: 1\n", "z.md": b"z"}
    environment = Environment("bench")
    registry = Registry()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    engine = Engine(runtimes=frozenset({"python"}))
    loose = Document("lab/skills/loose.yaml", b"l: 1\n")
    world = World.from_packages(
        {"lab": lab, "units": units, "": top},
        environment=environment,
        registry=registry,
        now=now,
        engine=engine,
        outside=[loose],
    )
    assert names(world) == [
        "lab/processgrid.yaml",
        "lab/skills/a.yaml",
        "lab/skills/loose.yaml",
        "processgrid.yaml",
        "units/processgrid.yaml",
        "units/x.yaml",
        "y.yml",
    ]
    assert world.files is not None
    assert sorted(world.files) == [
        "lab/processgrid.yaml",
        "lab/prompts/p.yaml",
        "lab/skills/a.yaml",
        "lab/skills/l.yaml",
        "processgrid.yaml",
        "units/processgrid.yaml",
        "units/x.yaml",
        "y.yml",
        "z.md",
    ]
    assert world.files["lab/skills/l.yaml"] == Link("a.yaml")
    assert world.files["z.md"] == b"z"
    assert {d.name: d.content for d in world.documents}["lab/skills/a.yaml"] == b"a: 1\n"
    assert world.documents[-1] == loose
    assert world.outside == frozenset({"lab/skills/loose.yaml"})
    assert (world.environment, world.registry, world.now) == (environment, registry, now)
    assert world.engine == engine


def test_package_directories_without_contexts() -> None:
    world = World.from_packages({"lab": {"a.yaml": b"a: 1\n", "processgrid.yaml": b"p: 1\n"}})
    assert names(world) == ["lab/a.yaml", "lab/processgrid.yaml"]
    assert (world.environment, world.registry, world.now) == (None, None, None)
    assert world.outside == frozenset()


def test_a_descriptor_that_is_a_link_is_read_from_the_file_it_leads_to() -> None:
    contents: dict[str, bytes | Link] = {
        "processgrid.yaml": Link("./conf/../conf/d.yaml"),
        "conf/d.yaml": Link("real.yaml"),
        "conf/real.yaml": b"d: 1\n",
    }
    world = World.from_packages({"lab": contents})
    assert {d.name: d.content for d in world.documents} == {
        "lab/processgrid.yaml": b"d: 1\n",
        "lab/conf/real.yaml": b"d: 1\n",
    }
    assert world.files is not None
    assert world.files["lab/processgrid.yaml"] == Link("./conf/../conf/d.yaml")


@pytest.mark.parametrize(
    "contents",
    [
        {"a.yaml": b"a: 1\n"},
        {"processgrid.yaml": Link("../real.yaml")},
        {"processgrid.yaml": Link("conf/../../lab/real.yaml"), "real.yaml": b"r"},
        {"processgrid.yaml": Link("/abs/real.yaml")},
        {"processgrid.yaml": Link("/real.yaml"), "real.yaml": b"r"},
        {"processgrid.yaml": Link("gone.yaml")},
        {"processgrid.yaml": Link("conf"), "conf/d.yaml": b"d"},
        {"processgrid.yaml": Link("a"), "a": Link("b"), "b": Link("processgrid.yaml")},
    ],
)
def test_a_package_without_a_descriptor_that_can_be_read_is_refused(
    contents: dict[str, bytes | Link],
) -> None:
    with pytest.raises(ValueError, match=r"^the descriptor lab/processgrid\.yaml is neither a "):
        World.from_packages({"lab": contents})
    with pytest.raises(ValueError, match=r"^the descriptor processgrid\.yaml is neither "):
        World.from_packages({"": contents})


def test_followed_reads_a_regular_file_through_links_inside_the_package() -> None:
    contents: dict[str, bytes | Link] = {
        "a/b.md": b"b",
        "a/link": Link("b.md"),
        "up": Link("a/../a/link"),
        "dot": Link("./a//b.md"),
    }
    assert followed(contents, "a/b.md") == b"b"
    assert followed(contents, "a/link") == b"b"
    assert followed(contents, "up") == b"b"
    assert followed(contents, "dot") == b"b"
    assert followed(contents, "a") is None
    assert followed({"a/l": Link("../x"), "x": b"x"}, "a/l") == b"x"
    assert followed({"a/l": Link("../../x"), "x": b"x"}, "a/l") is None
    assert followed({"a/l": Link("/x"), "x": b"x"}, "a/l") is None
    # The longest chain: every entry a link but the file it ends in.
    chain: dict[str, bytes | Link] = {"a": Link("b"), "b": Link("c"), "c": b"c"}
    assert followed(chain, "a") == b"c"
    assert followed({"a": Link("a")}, "a") is None
    assert followed({}, "a") is None


def test_a_descriptor_listed_among_the_manifests_is_one_document() -> None:
    descriptor = b"kind: Package\nspec: {manifests: [processgrid.yaml, a.yaml]}\n"
    world = World.from_packages({"": {"processgrid.yaml": descriptor, "a.yaml": b"a: 1\n"}})
    assert names(world) == ["a.yaml", "processgrid.yaml"]


def test_a_hidden_file_is_never_a_manifest() -> None:
    contents: dict[str, bytes | Link] = {
        "processgrid.yaml": b"spec: {manifests: [ci]}\n",
        "ci/.github/workflows/ci.yaml": b"on: push\n",
        "ci/.x.yaml": b"x: 1\n",
        "ci/a.yaml": b"a: 1\n",
    }
    assert names(World.from_packages({"lab": contents})) == [
        "lab/ci/a.yaml",
        "lab/processgrid.yaml",
    ]
    searched = {"processgrid.yaml": b"k: 1\n", ".github/w/ci.yaml": b"o", "a/.b/c.yml": b"c"}
    assert names(World.from_packages({"lab": searched})) == ["lab/processgrid.yaml"]
    assert not is_manifest_file(".x.yaml", (".x.yaml",))
    assert is_manifest_file("x.yaml", ("x.yaml",))


def test_the_roots_are_those_of_descriptors_nested_or_not() -> None:
    world = World((), outside=frozenset({"out/processgrid.yaml"}))
    named = [
        "lab/processgrid.yaml",
        "lab/sub/processgrid.yaml",
        "lab/sub/deep/processgrid.yaml",
        "units/processgrid.yaml",
        "units/extra/package.yaml",
        "out/processgrid.yaml",
        "../far/processgrid.yaml",
    ]
    assert world.package_roots(named) == frozenset(
        {"lab", "lab/sub", "lab/sub/deep", "units", "../far"}
    )
    assert world.package_roots(["processgrid.yaml", "lab/processgrid.yaml"]) == frozenset(
        {"", "lab"}
    )
    assert world.package_roots([]) == frozenset()


def test_a_document_outside_every_package_belongs_to_none() -> None:
    world = World((), outside=frozenset({"lab/loose.yaml"}))
    roots = frozenset({"", "lab"})
    assert world.package_of("lab/loose.yaml", roots) is None
    assert world.package_of("lab/a.yaml", roots) == "lab"
    assert world.package_of("a.yaml", roots) == ""
    assert world.package_of("../a.yaml", roots) is None


@pytest.mark.parametrize("kind", sorted(CONTAINED_KINDS))
def test_a_package_described_by_a_manifest_of_another_kind_is_refused(kind: str) -> None:
    message = (
        f"^the descriptor lab/processgrid\\.yaml is a manifest of the kind {kind}, not a Package$"
    )
    with pytest.raises(ValueError, match=message):
        World.from_packages({"lab": {"processgrid.yaml": f"kind: {kind}\n".encode()}})


def test_the_kinds_a_package_contains_are_those_of_the_specification() -> None:
    assert frozenset(_spec.schema_set().kinds) == CONTAINED_KINDS | {"Package"}


@pytest.mark.parametrize(
    "descriptor",
    [b"a: 1\n", b"kind: Pakcage\n", b"kind: [Skill]\n", b"- 1\n", b"[", b"kind: Package\n"],
)
def test_a_rejected_descriptor_keeps_its_package(descriptor: bytes) -> None:
    contents = {"processgrid.yaml": descriptor, "e.yaml": json.dumps(ENVIRONMENT).encode()}
    world = World.from_packages({"lab": contents})
    context, _ = accept(world, _spec.schema_set())
    assert [(m.source, m.root) for m in context.manifests] == [("lab/e.yaml", "lab")]
    found = validate(world, _spec.schema_set())
    assert found
    assert {d.source for d in found} == {"lab/processgrid.yaml"}


def test_a_package_directory_holds_the_packages_inside_it_apart() -> None:
    contents: dict[str, bytes | Link] = {
        "processgrid.yaml": LAB,
        "skills/a.yaml": b"a: 1\n",
        "skills/w/processgrid.yaml": b"kind: Package\nspec: {manifests: [p]}\n",
        "skills/w/p/b.yaml": b"b: 1\n",
        "skills/w/c.yaml": b"c: 1\n",
        "other/processgrid.yaml": b"kind: Package\n",
        "other/d.yaml": b"d: 1\n",
        "skills/bad/processgrid.yaml": b"a: [",
        "skills/bad/e.yaml": b"e: 1\n",
        "skills/.h/processgrid.yaml": b"kind: Package\n",
        "skills/.h/f.yaml": b"f: 1\n",
        "skills/l/processgrid.yaml": Link("../w/processgrid.yaml"),
        "skills/l/g.yaml": b"g: 1\n",
    }
    world = World.from_packages({"lab": contents})
    assert names(world) == [
        "lab/other/d.yaml",
        "lab/other/processgrid.yaml",
        "lab/processgrid.yaml",
        "lab/skills/a.yaml",
        "lab/skills/bad/e.yaml",
        "lab/skills/bad/processgrid.yaml",
        "lab/skills/l/g.yaml",
        "lab/skills/w/p/b.yaml",
        "lab/skills/w/processgrid.yaml",
    ]
    assert world.roots == frozenset({"lab", "lab/skills/w", "lab/other"})
    assert world.files is not None
    assert len(world.files) == len(contents)


def test_a_directory_given_as_a_package_is_one_inside_another_too() -> None:
    world = World.from_packages(
        {
            "lab": {"processgrid.yaml": b"kind: Package\n"},
            "lab/.units": {"processgrid.yaml": b"kind: Package\n"},
        }
    )
    assert world.roots == frozenset({"lab", "lab/.units"})
    assert world.package_roots(["lab/sub/processgrid.yaml"]) == world.roots


def test_a_descriptor_is_hidden_only_by_its_path_from_the_root_above_it() -> None:
    # The root is named with a segment that begins with ".", which its files do not repeat.
    contents: dict[str, bytes | Link] = {
        "processgrid.yaml": b"kind: Package\n",
        "sub/processgrid.yaml": b"kind: Package\nspec: {manifests: [a.yaml]}\n",
        "sub/a.yaml": b"a: 1\n",
        "sub/b.yaml": b"b: 1\n",
    }
    world = World.from_packages({"lab/.units": contents})
    assert world.roots == frozenset({"lab/.units", "lab/.units/sub"})
    assert names(world) == [
        "lab/.units/processgrid.yaml",
        "lab/.units/sub/a.yaml",
        "lab/.units/sub/processgrid.yaml",
    ]


def test_the_directories_of_packages_are_named_apart_from_their_files() -> None:
    descriptor = {"processgrid.yaml": b"kind: Package\n"}
    world = World.from_packages(
        {"lab": descriptor, "": descriptor}, directories={"lab": ["a", "a/b"], "": ["c"]}
    )
    assert world.directories == frozenset({"lab/a", "lab/a/b", "c"})
    assert world.files == {
        "lab/processgrid.yaml": b"kind: Package\n",
        "processgrid.yaml": b"kind: Package\n",
    }
    assert World.from_packages({"lab": descriptor}).directories == frozenset()


def test_the_time_of_the_check_is_given_once() -> None:
    now = datetime(2026, 1, 1, tzinfo=UTC)
    assert World(()).checked_at is None
    assert World((), now=now).checked_at == instant_of(now)
    assert World((), instant=Fraction(1, 3)).checked_at == Fraction(1, 3)
    with pytest.raises(ValueError, match=r"^the time of the check is given both as now and as"):
        World((), now=now, instant=Fraction(1))


def test_the_files_of_packages_are_not_given_for_a_document_outside_them() -> None:
    world = World((), {"lab/a.md": b"a"}, outside=frozenset({"lab/loose.yaml"}))
    assert world.files_for("lab/a.yaml") == {"lab/a.md": b"a"}
    assert world.files_for("lab/loose.yaml") is None
    assert World(()).files_for("a.yaml") is None
