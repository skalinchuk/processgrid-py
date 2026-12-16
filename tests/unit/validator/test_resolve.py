"""Packages, visibility, and the resolution of references, names and files."""

from collections.abc import Sequence

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.validator.positions import CALLABLE, Reference
from processgrid.core.validator.resolve import (
    Ambiguous,
    Found,
    Graph,
    Manifest,
    Missing,
    OtherKind,
    Outside,
    Package,
    Rejected,
    Resolved,
    Resolver,
    Suppressed,
    Unavailable,
    resolve_file,
)
from processgrid.core.validator.versions import Version
from processgrid.core.validator.world import Link


def make(  # noqa: PLR0917 - the fields of a manifest, in their order
    source: str,
    kind: str,
    name: str,
    version: str | None = "1.0.0",
    root: str | None = None,
    spec: JsonValue = None,
) -> Manifest:
    value: JsonObject = {"kind": kind, "metadata": {"name": name}, "spec": spec or {}}
    return Manifest(source, value, kind, name, Version.parse(version) if version else None, root)


def descriptor(root: str, name: str, version: str = "1.0.0", **spec: JsonValue) -> Manifest:
    source = f"{root}/processgrid.yaml" if root else "processgrid.yaml"
    return make(source, "Package", name, version, root, spec)


def ref(text: str, kinds: tuple[str, ...] = CALLABLE) -> Reference:
    return Reference("/spec/x", text, kinds, ranged=True)


def name(text: str, kind: str) -> Reference:
    return Reference("/spec/x", text, (kind,), ranged=False)


def sources(resolution: object) -> list[str]:
    assert isinstance(resolution, Resolved | Ambiguous)
    manifests = resolution.manifests if isinstance(resolution, Resolved) else resolution.candidates
    return [m.source for m in manifests]


def test_a_manifest_knows_its_directory_and_how_it_is_named() -> None:
    skill = make("lab/skills/a.yaml", "Skill", "a")
    assert skill.directory == "lab/skills"
    assert skill.describe() == "Skill 'a' 1.0.0 in lab/skills/a.yaml"
    environment = make("bench.yaml", "Environment", "bench", None)
    assert environment.directory == ""
    assert environment.describe() == "Environment 'bench' in bench.yaml"


def test_without_packages_every_manifest_sees_every_other() -> None:
    process = make("p.yaml", "Process", "p")
    old = make("s1.yaml", "Skill", "s", "1.0.0")
    new = make("s2.yaml", "Skill", "s", "1.4.0")
    newest = make("s3.yaml", "Skill", "s", "2.0.0")
    resolver = Resolver([process, old, new, newest], [], frozenset())
    assert resolver.package_of(process) is None
    resolved = resolver.resolve(process, ref("s@^1"))
    assert isinstance(resolved, Resolved)
    assert resolved.manifest is new
    assert sources(resolved) == ["s2.yaml"]
    assert sources(resolver.resolve(process, ref("s@^2"))) == ["s3.yaml"]
    assert len(resolver.visible(process)) == 4


def test_a_name_resolves_to_every_version_in_order() -> None:
    trigger = make("t.yaml", "Trigger", "t", None)
    two = make("p2.yaml", "Process", "intake", "2.0.0")
    one = make("p1.yaml", "Process", "intake", "1.0.0")
    resolver = Resolver([trigger, two, one], [], frozenset())
    resolved = resolver.resolve(trigger, name("intake", "Process"))
    assert sources(resolved) == ["p1.yaml", "p2.yaml"]
    assert isinstance(resolved, Resolved)
    assert resolved.manifest is two


def test_an_unavailable_reference_says_what_is_there() -> None:
    process = make("p.yaml", "Process", "p")
    skills = [make("a.yaml", "Skill", "s", "1.0.0"), make("b.yaml", "Skill", "s", "1.2.0")]
    other = make("c.yaml", "Skill", "t")
    connection = make("d.yaml", "Connection", "u", None)
    resolver = Resolver([process, *skills, other, connection], [], frozenset())
    assert resolver.resolve(process, ref("s@^2")) == Unavailable(
        ("1.0.0", "1.2.0"), ("p", "s", "t")
    )
    assert resolver.resolve(process, ref("x@^1", ("Skill",))) == Unavailable((), ("s", "t"))
    # A range outside the grammar admits nothing.
    assert resolver.resolve(process, ref("s@bad")) == Unavailable(
        ("1.0.0", "1.2.0"), ("p", "s", "t")
    )
    assert resolver.resolve(process, name("x", "Connection")) == Unavailable((), ("u",))


def test_a_pre_release_is_admitted_only_by_a_range_that_names_it() -> None:
    process = make("p.yaml", "Process", "p")
    skill = make("a.yaml", "Skill", "s", "1.0.0-rc.1")
    resolver = Resolver([process, skill], [], frozenset())
    assert resolver.resolve(process, ref("s@^1")) == Unavailable(("1.0.0-rc.1",), ("p", "s"))
    assert sources(resolver.resolve(process, ref("s@^1.0.0-rc.1"))) == ["a.yaml"]


def test_a_reference_to_another_kind_only() -> None:
    process = make("p.yaml", "Process", "p")
    skill = make("a.yaml", "Skill", "s")
    agent = make("b.yaml", "Agent", "s")
    resolver = Resolver([process, skill, agent], [], frozenset())
    assert resolver.resolve(process, ref("s@^1", ("Process",))) == OtherKind(("Agent", "Skill"))
    # A manifest of the allowed kind that the range does not admit is not "another kind".
    assert resolver.resolve(process, ref("s@^2", ("Skill",))) == Unavailable(("1.0.0",), ("s",))


def test_a_reference_to_several_kinds_is_ambiguous() -> None:
    process = make("p.yaml", "Process", "p")
    skill = make("a.yaml", "Skill", "s", "1.0.0")
    agent = make("b.yaml", "Agent", "s", "1.1.0")
    old_agent = make("c.yaml", "Agent", "s", "1.0.0")
    resolver = Resolver([process, skill, agent, old_agent], [], frozenset())
    assert sources(resolver.resolve(process, ref("s@^1"))) == ["a.yaml", "b.yaml"]
    # Only the agent satisfies the range: no ambiguity.
    assert sources(resolver.resolve(process, ref("s@>=1.1.0"))) == ["b.yaml"]
    # The order of the candidates is the order of the kinds of the position.
    candidates = resolver.resolve(process, ref("s@^1", ("Agent", "Skill")))
    assert sources(candidates) == ["b.yaml", "a.yaml"]


def lab() -> tuple[Manifest, ...]:
    return (
        descriptor("lab", "lab", dependencies={"units": "^1", "tools": "^1", "lab": "^1"}),
        make("lab/p.yaml", "Process", "p", root="lab"),
        make("lab/private.yaml", "Skill", "mine", root="lab"),
        descriptor("units", "units", "1.0.0", exports={"skills": ["weigh"], "other": ["x"]}),
        make("units/w.yaml", "Skill", "weigh", root="units"),
        make("units/h.yaml", "Skill", "hidden", root="units"),
        descriptor("units2", "units", "1.5.0", exports={"skills": ["weigh"]}),
        make("units2/w.yaml", "Skill", "weigh", "1.5.0", root="units2"),
        descriptor("tools", "tools", "1.0.0", dependencies={"units": "<1.5.0"}),
        make("tools/t.yaml", "Skill", "tool", root="tools"),
    )


ROOTS = frozenset({"lab", "units", "units2", "tools"})


def test_a_package_sees_its_own_and_what_its_selected_dependencies_export() -> None:
    manifests = lab()
    resolver = Resolver(manifests, [], ROOTS)
    process = manifests[1]
    package = resolver.package_of(process)
    assert isinstance(package, Package)
    assert package.complete
    assert package.dependencies == (("units", "^1"), ("tools", "^1"), ("lab", "^1"))
    # "tools" asks for "units" <1.5.0, so the graph holds units 1.0.0, not 1.5.0.
    assert package is not None
    assert getattr(resolver.dependency(package, "units"), "root", None) == "units"
    assert getattr(resolver.dependency(package, "tools"), "root", None) == "tools"
    # A package that depends on itself is still one that nothing else depends on.
    assert resolver.tops == {"lab"}
    assert resolver.dependency(package, "lab") is package
    assert sources(resolver.resolve(process, ref("weigh@^1"))) == ["units/w.yaml"]
    assert sources(resolver.resolve(process, ref("mine@^1"))) == ["lab/private.yaml"]
    # Not exported, or exported by nothing: neither is visible.
    assert isinstance(resolver.resolve(process, ref("hidden@^1")), Unavailable)
    assert isinstance(resolver.resolve(process, ref("tool@^1")), Unavailable)
    assert {seen.origin for seen in resolver.visible(process)} == {"lab", "units"}
    # The packages export what their descriptors list, by kind.
    assert resolver.packages["units"].exports == {("Skill", "weigh")}


def test_a_dependency_that_no_version_satisfies_is_not_selected() -> None:
    lab_package = descriptor("lab", "lab", dependencies={"units": "^2", "none": "^1", "bad": "x"})
    bad = descriptor("bad", "bad")
    units = descriptor("units", "units", exports={"skills": ["weigh"]})
    weigh = make("units/w.yaml", "Skill", "weigh", root="units")
    process = make("lab/p.yaml", "Process", "p", root="lab")
    resolver = Resolver(
        [lab_package, bad, units, weigh, process], [], frozenset({"lab", "units", "bad"})
    )
    graph = resolver.graphs["lab"]
    assert graph.selected == {"lab": resolver.packages["lab"]}
    assert graph.unresolved == {"bad": ("x",), "none": ("^1",), "units": ("^2",)}
    assert graph.unknown == frozenset()
    assert isinstance(resolver.resolve(process, ref("weigh@^1")), Unavailable)


def vendors() -> list[Manifest]:
    return [
        descriptor("lab", "lab", dependencies={"vendor": "^1"}),
        make("lab/p.yaml", "Process", "p", root="lab"),
        descriptor("old", "vendor", "1.0.0", dependencies={"units": "^2"}),
        make("old/p.yaml", "Process", "q", root="old"),
        descriptor("new", "vendor", "1.1.0", dependencies={"units": "^1"}),
        make("new/p.yaml", "Process", "q", "1.1.0", root="new"),
        descriptor("units", "units", exports={"skills": ["weigh"]}),
    ]


VENDORS = frozenset({"lab", "old", "new", "units"})


def test_each_graph_counts_the_ranges_of_its_selected_versions_only() -> None:
    manifests = vendors()
    resolver = Resolver(manifests, [], VENDORS)
    assert resolver.tops == {"lab"}
    graph = resolver.graphs["lab"]
    assert {name: p.root for name, p in graph.selected.items()} == {
        "lab": "lab",
        "vendor": "new",
        "units": "units",
    }
    assert graph.unresolved == {}
    # A version that is not selected has a graph of its own, which is not the one it is seen in.
    assert resolver.graphs["old"].unresolved == {"units": ("^2",)}
    assert resolver.home["new"] is graph
    assert resolver.home["old"] is resolver.graphs["old"]
    assert resolver.home["units"] is graph
    # What it cannot see for want of a selection nothing reports is not known.
    assert resolver.resolve(manifests[3], ref("weigh@^1")) == Suppressed()
    assert isinstance(resolver.resolve(manifests[5], ref("weigh@^1")), Unavailable)


def test_a_dependency_unresolved_in_a_top_s_graph_is_reported_unavailable() -> None:
    manifests = [*vendors()[:2], descriptor("units", "units", "2.0.0")]
    resolver = Resolver(manifests, [], frozenset({"lab", "units"}))
    assert resolver.graphs["lab"].unresolved == {"vendor": ("^1",)}
    assert isinstance(resolver.resolve(manifests[1], ref("weigh@^1")), Unavailable)


def test_a_package_selected_by_several_tops_is_seen_in_the_first() -> None:
    manifests = [
        descriptor("b", "b", dependencies={"units": "^1"}),
        descriptor("a", "a", dependencies={"units": "^1", "base": "1.0.0"}),
        descriptor("units", "units", dependencies={"base": "^1"}),
        descriptor("base", "base", "1.0.0"),
        descriptor("base2", "base", "1.2.0"),
    ]
    resolver = Resolver(manifests, [], frozenset({"a", "b", "units", "base", "base2"}))
    assert resolver.tops == {"a", "b"}
    assert resolver.home["units"] is resolver.graphs["a"]
    units = resolver.packages["units"]
    assert getattr(resolver.dependency(units, "base"), "root", None) == "base"
    assert resolver.graphs["b"].selected["base"].root == "base2"


def test_a_selection_that_does_not_settle_stops() -> None:
    manifests = [
        descriptor("r", "r", dependencies={"x": "^1", "y": "^1"}),
        descriptor("x", "x", "1.0.0"),
        descriptor("x2", "x", "1.1.0", dependencies={"y": "<1.1.0"}),
        descriptor("y", "y", "1.0.0"),
        descriptor("y2", "y", "1.1.0", dependencies={"x": "<1.1.0"}),
    ]
    resolver = Resolver(manifests, [], frozenset({"r", "x", "x2", "y", "y2"}))
    assert set(resolver.graphs["r"].selected) == {"r", "x", "y"}


def test_a_dependency_a_descriptor_not_accepted_may_describe_is_not_known() -> None:
    lab_package = descriptor("lab", "lab", dependencies={"vendor": "^1"})
    process = make("lab/p.yaml", "Process", "p", root="lab")
    roots = frozenset({"lab", "vendor"})
    named = Rejected("vendor/processgrid.yaml", "Package", "vendor", "vendor")
    resolver = Resolver([lab_package, process], [named], roots)
    assert resolver.graphs["lab"].unknown == {"vendor"}
    assert resolver.graphs["lab"].unresolved == {}
    assert resolver.resolve(process, ref("weigh@^1")) == Suppressed()
    # A descriptor that could not be read may describe any package.
    unread = Resolver([lab_package, process], [], roots)
    assert unread.graphs["lab"].unknown == {"vendor"}
    assert unread.resolve(process, ref("weigh@^1")) == Suppressed()
    # One that names another package, or a manifest that is no descriptor, does not.
    other = Rejected("vendor/processgrid.yaml", "Package", "tools", "vendor")
    manifest = Rejected("vendor/x/s.yaml", None, None, "vendor")
    for rejected in ([other], [other, manifest]):
        known = Resolver([lab_package, process], rejected, roots)
        assert known.graphs["lab"].unknown == frozenset()
        assert known.graphs["lab"].unresolved == {"vendor": ("^1",)}
        assert isinstance(known.resolve(process, ref("weigh@^1")), Unavailable)


def test_a_descriptor_without_a_version_selects_nothing() -> None:
    lab_package = descriptor("lab", "lab", dependencies={"units": "^1"})
    lab_package = Manifest(lab_package.source, lab_package.value, "Package", "lab", None, "lab")
    process = make("lab/p.yaml", "Process", "p", root="lab")
    resolver = Resolver([lab_package, process], [], frozenset({"lab"}))
    package = resolver.packages["lab"]
    assert package.complete
    assert resolver.graphs == {}
    assert resolver.dependency(package, "units") is None
    assert isinstance(resolver.resolve(process, ref("weigh@^1")), Unavailable)


def test_a_manifest_and_an_export_of_one_name_are_ambiguous() -> None:
    lab_package = descriptor("lab", "lab", dependencies={"units": "^1"})
    own = make("lab/w.yaml", "Skill", "weigh", root="lab")
    units = descriptor("units", "units", exports={"skills": ["weigh"]})
    theirs = make("units/w.yaml", "Skill", "weigh", "2.0.0", root="units")
    process = make("lab/p.yaml", "Process", "p", root="lab")
    resolver = Resolver([lab_package, own, units, theirs, process], [], frozenset({"lab", "units"}))
    assert sources(resolver.resolve(process, ref("weigh@^1"))) == ["lab/w.yaml", "units/w.yaml"]


def test_a_package_without_a_valid_descriptor_suppresses_what_it_cannot_resolve() -> None:
    process = make("lab/p.yaml", "Process", "p", root="lab")
    skill = make("lab/s.yaml", "Skill", "s", root="lab")
    resolver = Resolver([process, skill], [], frozenset({"lab"}))
    package = resolver.package_of(process)
    assert package is not None
    assert not package.complete
    assert (package.dependencies, package.exports) == ((), frozenset())
    assert isinstance(resolver.resolve(process, ref("s@^1")), Resolved)
    assert resolver.resolve(process, ref("x@^1")) == Suppressed()


def test_a_package_manifest_elsewhere_is_no_descriptor() -> None:
    misplaced = make("lab/extra/processgrid.yaml", "Package", "lab", root="lab")
    process = make("lab/p.yaml", "Process", "p", root="lab")
    resolver = Resolver([misplaced, process], [], frozenset({"lab"}))
    assert not resolver.packages["lab"].complete


def test_a_descriptor_with_members_of_other_shapes() -> None:
    package = descriptor("lab", "lab", dependencies=["x"], exports={"skills": "x"})
    resolver = Resolver([package], [], frozenset({"lab"}))
    assert resolver.packages["lab"].dependencies == ()
    assert resolver.packages["lab"].exports == frozenset()
    package = descriptor("lab", "lab")
    package.value["spec"] = "x"
    assert Resolver([package], [], frozenset({"lab"})).packages["lab"].complete


def test_a_rejected_manifest_that_may_be_the_target_suppresses_the_report() -> None:
    process = make("p.yaml", "Process", "p")
    resolver = Resolver([process], [Rejected("s.yaml", "Skill", "s", None)], frozenset())
    assert resolver.resolve(process, ref("s@^1")) == Suppressed()
    assert isinstance(resolver.resolve(process, ref("t@^1")), Unavailable)
    assert isinstance(resolver.resolve(process, ref("s@^1", ("Process",))), Unavailable)
    unknown = Resolver([process], [Rejected("x.yaml", None, None, None)], frozenset())
    assert unknown.resolve(process, ref("anything@^1")) == Suppressed()
    elsewhere = Resolver([process], [Rejected("x/s.yaml", "Skill", "s", "x")], frozenset({"x"}))
    assert isinstance(elsewhere.resolve(process, ref("s@^1")), Unavailable)


FILES: dict[str, bytes | Link] = {
    "lab/prompts/ph.md": b"text",
    "lab/prompts/deep/x.md": b"x",
    "lab/shared": Link("prompts"),
    "lab/alias.md": Link("prompts/ph.md"),
    "lab/out": Link("../../elsewhere"),
    "lab/absolute": Link("/etc"),
    "lab/loop": Link("loop2"),
    "lab/loop2": Link("loop"),
    "lab/up": Link(".."),
    "top.md": b"top",
}
DOCUMENTS = frozenset({"lab/skills/a.yaml"})


def at(path: str, directory: str = "lab/skills", root: str | None = "lab") -> object:
    return resolve_file(FILES, DOCUMENTS, directory, root, path)


def test_a_path_is_written_from_the_directory_of_its_manifest() -> None:
    assert at("../prompts/ph.md") == Found("lab/prompts/ph.md", b"text")
    assert at("a.yaml") == Found("lab/skills/a.yaml", None)
    assert at("./../prompts/./ph.md") == Found("lab/prompts/ph.md", b"text")
    assert at("prompts/ph.md", "lab", "lab") == Found("lab/prompts/ph.md", b"text")


def test_a_path_that_climbs_out_of_the_package_leads_outside() -> None:
    assert at("../../top.md") == Outside()
    assert at("../../../x") == Outside()
    assert at("../top.md", "", None) == Outside()
    assert at("top.md", "", None) == Found("top.md", b"top")
    assert at("../top.md", "lab", None) == Found("top.md", b"top")


def test_links_are_followed_inside_the_package_and_not_out_of_it() -> None:
    assert at("../shared/ph.md") == Found("lab/prompts/ph.md", b"text")
    assert at("../alias.md") == Found("lab/prompts/ph.md", b"text")
    assert at("../out/x") == Outside()
    assert at("../absolute/x") == Outside()
    assert at("../up/top.md") == Outside()
    assert at("../loop/x") == Missing("../loop/x", " (its symbolic links form a cycle)")


def test_a_missing_file_and_a_directory_are_missing() -> None:
    assert at("../prompts/acidity.md") == Missing("lab/prompts/acidity.md")
    assert at("../prompts") == Missing("lab/prompts", " (it is a directory)")
    assert at("../prompts/deep") == Missing("lab/prompts/deep", " (it is a directory)")
    assert at("..") == Missing("lab", " (it is a directory)")
    assert at("../skills") == Missing("lab/skills", " (it is a directory)")


def test_a_name_of_a_kind_without_versions_resolves_to_each_in_order_of_source() -> None:
    trigger = make("t.yaml", "Trigger", "t", None)
    second = make("b.yaml", "Connection", "u", None)
    first = make("a.yaml", "Connection", "u", None)
    resolver = Resolver([trigger, second, first], [], frozenset())
    assert sources(resolver.resolve(trigger, name("u", "Connection"))) == ["a.yaml", "b.yaml"]


def test_a_reference_without_a_range_admits_nothing() -> None:
    process = make("p.yaml", "Process", "p")
    resolver = Resolver([process, make("a.yaml", "Skill", "s")], [], frozenset())
    assert isinstance(resolver.resolve(process, ref("s")), Unavailable)


def test_kinds_of_one_name_in_two_packages_are_not_ambiguous_until_admitted() -> None:
    lab_package = descriptor("lab", "lab", dependencies={"units": "^1"})
    own = make("lab/s.yaml", "Skill", "s", "1.5.0", root="lab")
    units = descriptor("units", "units", exports={"agents": ["s"]})
    theirs = make("units/s.yaml", "Agent", "s", root="units")
    process = make("lab/p.yaml", "Process", "p", root="lab")
    resolver = Resolver([lab_package, own, units, theirs, process], [], frozenset({"lab", "units"}))
    assert isinstance(resolver.resolve(process, ref("s@^3")), Unavailable)
    assert sources(resolver.resolve(process, ref("s@^1"))) == ["lab/s.yaml", "units/s.yaml"]


def test_empty_segments_of_a_path_and_a_link_at_the_top() -> None:
    assert at("..//prompts/ph.md") == Found("lab/prompts/ph.md", b"text")
    files: dict[str, bytes | Link] = {"top": Link("lab/prompts"), "lab/prompts/ph.md": b"t"}
    assert resolve_file(files, frozenset(), "", None, "top/ph.md") == Found(
        "lab/prompts/ph.md", b"t"
    )


def test_a_path_passes_through_at_most_forty_symbolic_links() -> None:
    files: dict[str, bytes | Link] = {"here": Link("."), "x.md": b"x"}
    assert resolve_file(files, frozenset(), "", None, "here/" * 40 + "x.md") == Found("x.md", b"x")
    deeper = "here/" * 41 + "x.md"
    assert resolve_file(files, frozenset(), "", None, deeper) == Missing(
        deeper, " (its symbolic links form a cycle)"
    )


def test_a_rejected_manifest_of_a_dependency_suppresses_only_what_it_exports() -> None:
    lab_package = descriptor("lab", "lab", dependencies={"vendor": "^1"})
    process = make("lab/p.yaml", "Process", "p", root="lab")
    vendor = descriptor("vendor", "vendor", exports={"skills": ["s"], "agents": ["a"]})
    roots = frozenset({"lab", "vendor"})

    def resolve(rejected: Rejected, text: str) -> object:
        resolver = Resolver([lab_package, process, vendor], [rejected], roots)
        return resolver.resolve(process, ref(text))

    exported = Rejected("vendor/s.yaml", "Skill", "s", "vendor")
    assert resolve(exported, "s@^1") == Suppressed()
    # A private manifest of the dependency cannot be what another package names.
    private = Rejected("vendor/t.yaml", "Skill", "t", "vendor")
    assert isinstance(resolve(private, "t@^1"), Unavailable)
    # Exported under another kind than the one rejected: not the target.
    assert isinstance(
        resolve(Rejected("vendor/a.yaml", "Skill", "a", "vendor"), "a@^1"), Unavailable
    )
    # Of no known kind or name, it may be any manifest the dependency exports, and no other.
    unknown = Rejected("vendor/x.yaml", None, None, "vendor")
    assert resolve(unknown, "a@^1") == Suppressed()
    assert isinstance(resolve(unknown, "t@^1"), Unavailable)
    # In its own package, every rejected manifest may be the target.
    own = Rejected("lab/t.yaml", "Skill", "t", "lab")
    assert resolve(own, "t@^1") == Suppressed()


def test_a_rejected_version_above_the_one_resolved_to_suppresses_it() -> None:
    process = make("p.yaml", "Process", "p")
    accepted = make("s.yaml", "Skill", "s", "1.0.0")
    higher = Version.parse("1.1.0")

    def resolve(rejected: Rejected, text: str = "s@^1") -> object:
        return Resolver([process, accepted], [rejected], frozenset()).resolve(process, ref(text))

    assert resolve(Rejected("t.yaml", "Skill", "s", None, higher)) == Suppressed()
    assert resolve(Rejected("t.yaml", None, None, None, higher)) == Suppressed()
    # Below or equal to it, outside the range, of another name or without a version: resolved.
    for rejected in (
        Rejected("t.yaml", "Skill", "s", None, Version.parse("0.9.0")),
        Rejected("t.yaml", "Skill", "s", None, Version.parse("1.0.0+b")),
        Rejected("t.yaml", "Skill", "s", None, Version.parse("2.0.0")),
        Rejected("t.yaml", "Skill", "x", None, higher),
        Rejected("t.yaml", "Skill", "s", None),
    ):
        assert sources(resolve(rejected)) == ["s.yaml"]
    # A name without a range resolves to every version, and is not suppressed.
    assert sources(
        Resolver(
            [process, accepted], [Rejected("t.yaml", "Skill", "s", None, higher)], frozenset()
        ).resolve(process, name("s", "Skill"))
    ) == ["s.yaml"]


def test_the_root_of_a_graph_is_its_own_version_whatever_it_asks_for_itself() -> None:
    lab_package = descriptor("lab", "lab", dependencies={"lab": "^2"})
    later = descriptor("lab2", "lab", "2.0.0", dependencies={"lab": "^2"})
    resolver = Resolver([lab_package, later], [], frozenset({"lab", "lab2"}))
    package = resolver.packages["lab"]
    assert resolver.dependency(package, "lab") is package
    assert resolver.graphs["lab"].unresolved == {}


def test_each_descriptor_not_accepted_names_only_its_own_package() -> None:
    lab_package = descriptor("lab", "lab", dependencies={"vendor": "^1"})
    tools = Rejected("tools/processgrid.yaml", "Package", "tools", "tools")
    # The descriptor of "vendor" could not be read: it may be any package, "vendor" too.
    resolver = Resolver([lab_package], [tools], frozenset({"lab", "tools", "vendor"}))
    assert resolver.graphs["lab"].unknown == {"vendor"}


def test_a_rejected_manifest_outside_the_range_is_no_target() -> None:
    process = make("p.yaml", "Process", "p")

    def resolve(version: str | None, reference: Reference) -> object:
        written = Version.parse(version) if version is not None else None
        rejected = Rejected("paint.yaml", "Skill", "paint", None, written)
        return Resolver([process], [rejected], frozenset()).resolve(process, reference)

    # The range could never name it, so the missing target is reported.
    assert isinstance(resolve("1.0.0", ref("paint@^2")), Unavailable)
    assert isinstance(resolve("2.1.0-rc.1", ref("paint@^2")), Unavailable)
    # In the range, or of a version that is not known, it may be the target.
    assert resolve("2.1.0", ref("paint@^2")) == Suppressed()
    assert resolve(None, ref("paint@^2")) == Suppressed()
    # A name is written without a range: every version may be the target.
    assert resolve("1.0.0", name("paint", "Skill")) == Suppressed()


def version_of(text: str) -> Version:
    version = Version.parse(text)
    assert version is not None
    return version


def recorded_units(*versions: str, **recorded: str) -> Resolver:
    """Return the resolver of lab, which depends on units ^1 and records versions."""
    manifests = [
        descriptor("lab", "lab", dependencies={"units": "^1"}),
        make("lab/p.yaml", "Process", "p", root="lab"),
        *(descriptor(f"units{v}", "units", v) for v in versions),
    ]
    locked = {name: version_of(text) for name, text in recorded.items()}
    roots = frozenset({"lab", *(f"units{v}" for v in versions)})
    return Resolver(manifests, [], roots, {"lab": locked})


def test_a_recorded_version_is_selected_while_it_satisfies_the_ranges() -> None:
    def selected(resolver: Resolver) -> str:
        return resolver.graphs["lab"].selected["units"].root

    supplied = ("1.0.0", "1.1.0", "1.2.0", "2.0.0")
    assert selected(recorded_units(*supplied)) == "units1.2.0"
    assert selected(recorded_units(*supplied, units="1.1.0")) == "units1.1.0"
    # Out of the range, not supplied, or recorded of another package: the highest is selected.
    assert selected(recorded_units(*supplied, units="2.0.0")) == "units1.2.0"
    assert selected(recorded_units(*supplied, units="1.1.5")) == "units1.2.0"
    assert selected(recorded_units(*supplied, tools="1.1.0")) == "units1.2.0"


def test_a_lockfile_decides_the_graph_of_its_own_package_only() -> None:
    manifests = [
        descriptor("lab", "lab", dependencies={"tools": "^1"}),
        descriptor("tools", "tools", dependencies={"units": "^1"}),
        descriptor("old", "units", "1.0.0"),
        descriptor("new", "units", "1.1.0"),
    ]
    roots = frozenset({"lab", "tools", "old", "new"})
    recorded = {"tools": {"units": Version(1, 0, 0)}}
    resolver = Resolver(manifests, [], roots, recorded)
    assert resolver.graphs["tools"].selected["units"].root == "old"
    assert resolver.graphs["lab"].selected["units"].root == "new"


def test_a_recorded_version_that_an_unaccepted_descriptor_may_be_is_not_known() -> None:
    def graph(version: str, rejected: Sequence[Rejected]) -> Graph:
        manifests = [
            descriptor("lab", "lab", dependencies={"units": "^1"}),
            descriptor("new", "units", "1.1.0"),
        ]
        recorded = {"lab": {"units": version_of(version)}}
        roots = frozenset({"lab", "new", "old"})
        return Resolver(manifests, rejected, roots, recorded).graphs["lab"]

    units = Rejected("old/processgrid.yaml", "Package", "units", "old")
    assert graph("1.0.0", [units]).unknown == {"units"}
    assert graph("1.0.0", []).unknown == {"units"}
    tools = Rejected("old/processgrid.yaml", "Package", "tools", "old")
    assert graph("1.0.0", [tools]).selected["units"].root == "new"
    # A rejected descriptor of another version is not the one that supplies it.
    later = Rejected("old/processgrid.yaml", "Package", "units", "old", version_of("1.2.0"))
    assert graph("1.0.0", [later]).selected["units"].root == "new"
    same = Rejected("old/processgrid.yaml", "Package", "units", "old", version_of("1.0.0"))
    assert graph("1.0.0", [same]).unknown == {"units"}
    # A recorded version that is supplied, or that the range does not admit, leaves no doubt.
    assert graph("1.1.0", [units]).selected["units"].root == "new"
    assert graph("2.0.0", [units]).selected["units"].root == "new"
