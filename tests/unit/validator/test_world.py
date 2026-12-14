"""The world of static validation: documents, files and contexts, from a case or from packages."""

from datetime import UTC, datetime

import pytest

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, Unreadable
from processgrid.core.validator.world import (
    Document,
    Engine,
    Environment,
    Link,
    RegisteredVersion,
    Registry,
    Transition,
    World,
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
    assert world.now == datetime(2026, 3, 1, 10, tzinfo=UTC)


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
    loose: dict[str, bytes | Link] = {"y.yml": b"y: 1\n", "z.md": b"z"}
    environment = Environment("bench")
    registry = Registry()
    now = datetime(2026, 1, 1, tzinfo=UTC)
    engine = Engine(runtimes=frozenset({"python"}))
    world = World.from_packages(
        {"lab": lab, "units": units, "": loose},
        environment=environment,
        registry=registry,
        now=now,
        engine=engine,
    )
    assert names(world) == [
        "lab/processgrid.yaml",
        "lab/skills/a.yaml",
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
        "units/processgrid.yaml",
        "units/x.yaml",
        "y.yml",
        "z.md",
    ]
    assert world.files["lab/skills/l.yaml"] == Link("a.yaml")
    assert world.files["z.md"] == b"z"
    assert {d.name: d.content for d in world.documents}["lab/skills/a.yaml"] == b"a: 1\n"
    assert (world.environment, world.registry, world.now) == (environment, registry, now)
    assert world.engine == engine


def test_package_directories_without_contexts() -> None:
    world = World.from_packages({"lab": {"a.yaml": b"a: 1\n", "processgrid.yaml": Link("x")}})
    assert names(world) == ["lab/a.yaml"]
    assert (world.environment, world.registry, world.now) == (None, None, None)
