"""The engine of static validation: reading, schemas, the context and the order of diagnostics."""

from collections.abc import Iterator, Mapping
from datetime import UTC, datetime

import pytest
from tests.unit.validator.manifests import environment, package, process, skill

from processgrid import _spec
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed
from processgrid.core.validator import (
    Context,
    Document,
    Environment,
    Finding,
    Registry,
    Rule,
    World,
    accept,
    validate,
)
from processgrid.core.validator.engine import given
from processgrid.core.validator.resolve import Found, Rejected, Resolved
from processgrid.core.validator.versions import Version

SCHEMAS = _spec.schema_set()


def world(manifests: Mapping[str, JsonValue], **files: bytes) -> World:
    documents = [Document(name, Parsed(value)) for name, value in manifests.items()]
    return World(tuple(documents), files or None)


def test_the_contexts_a_world_gives() -> None:
    assert given(world({})) == frozenset()
    full = World(
        (),
        {},
        Environment("bench"),
        Registry(),
        datetime(2026, 1, 1, tzinfo=UTC),
    )
    assert given(full) == {"files", "environment", "registry", "now"}


def test_accept_keeps_the_manifests_valid_under_their_schemas() -> None:
    documents = (
        Document("skills/a.yaml", Parsed(skill())),
        Document("bad.yaml", b"a: 1\n---\nb: 2\n"),
        Document("wrong.yaml", Parsed({**environment(), "spec": {"colour": 1}})),
        Document("list.yaml", Parsed([1])),
        Document("lab/processgrid.yaml", Parsed(package())),
        Document("lab/environments/x.yaml", Parsed(environment("x"))),
        Document("broken/processgrid.yaml", b"["),
        Document("other/processgrid.yaml", Parsed(environment("other"))),
        Document("lab/odd.yaml", Parsed({"kind": 1, "metadata": {"name": "odd"}})),
    )
    context, found = accept(World(documents), SCHEMAS)
    assert [m.source for m in context.manifests] == [
        "lab/environments/x.yaml",
        "lab/processgrid.yaml",
        "other/processgrid.yaml",
        "skills/a.yaml",
    ]
    by_source = {m.source: m for m in context.manifests}
    assert by_source["skills/a.yaml"].version == Version(1, 0, 0)
    assert by_source["skills/a.yaml"].root is None
    assert by_source["skills/a.yaml"].kind == "Skill"
    assert by_source["skills/a.yaml"].name == "measure-ph"
    # A kind that is not versioned has no version, whatever its metadata gives.
    assert by_source["lab/environments/x.yaml"].version is None
    assert by_source["lab/environments/x.yaml"].root == "lab"
    assert set(context.unreadable) == {"bad.yaml", "broken/processgrid.yaml"}
    assert sorted({d.source or "" for d in found}) == ["lab/odd.yaml", "list.yaml", "wrong.yaml"]
    assert all(d.code.startswith("PGS") for d in found)
    # A descriptor that cannot be read is reported, and makes no package of its directory.
    assert set(context.resolver.packages) == {"lab"}
    assert context.resolver.rejected == (
        Rejected("wrong.yaml", "Environment", "bench", None),
        Rejected("list.yaml", None, None, None),
        Rejected("lab/odd.yaml", None, "odd", "lab"),
    )


def test_only_a_versioned_kind_has_a_version() -> None:
    odd: JsonObject = {**environment(), "metadata": {"name": "bench", "version": "1.0.0"}}
    other: JsonObject = {**skill(), "metadata": []}
    context, found = accept(world({"a.yaml": odd, "b.yaml": other}), SCHEMAS)
    assert [m.version for m in context.manifests] == [None]
    assert {d.source for d in found} == {"b.yaml"}


def finding(source: str, pointer: str, message: str = "m") -> Finding:
    return Finding(source=source, pointer=pointer, message=message)


def test_validate_runs_the_rules_whose_contexts_are_given_and_orders_the_result() -> None:
    def first(context: Context) -> Iterator[Finding]:
        assert [m.source for m in context.manifests] == ["a.yaml", "b.yaml"]
        yield finding("b.yaml", "/spec", "z")
        yield finding("a.yaml", "/spec")

    def second(context: Context) -> Iterator[Finding]:
        del context
        yield finding("b.yaml", "/spec", "a")
        yield finding("a.yaml", "")

    def needs_files(context: Context) -> Iterator[Finding]:
        del context
        yield finding("a.yaml", "/files")

    rules = [
        Rule("PGV013", frozenset(), "error", first),
        Rule("PGV012", frozenset(), "warning", second),
        Rule("PGV018", frozenset({"files"}), "error", needs_files),
    ]
    wrong: JsonObject = {**environment("c"), "spec": {"colour": 1}}
    manifests = {
        "b.yaml": environment("b"),
        "a.yaml": environment("a"),
        "c.yaml": wrong,
    }
    found = validate(world(manifests), SCHEMAS, rules)
    assert [(d.source, d.pointer, d.code, d.message) for d in found] == [
        ("a.yaml", "", "PGV012", "m"),
        ("a.yaml", "/spec", "PGV013", "m"),
        ("b.yaml", "/spec", "PGV012", "a"),
        ("b.yaml", "/spec", "PGV013", "z"),
        ("c.yaml", "/spec/colour", "PGS005", found[4].message),
    ]
    assert found[0].severity == "warning"
    with_files = validate(world(manifests, **{"x.md": b""}), SCHEMAS, rules)
    assert ("a.yaml", "/files", "PGV018") in [(d.source, d.pointer, d.code) for d in with_files]


def test_validate_finds_the_rules_of_the_engine_by_default() -> None:
    manifests = {"a.yaml": environment(), "b.yaml": environment()}
    assert [(d.code, d.source) for d in validate(world(manifests), SCHEMAS)] == [
        ("PGV012", "a.yaml"),
        ("PGV012", "b.yaml"),
    ]
    assert validate(world({"a.yaml": environment()}), SCHEMAS) == []


def test_the_context_resolves_and_caches() -> None:
    documents = {
        "skills/a.yaml": skill(),
        "processes/p.yaml": process(),
        "processes/q.yaml": process("missing@^1", name="other"),
        "skills/b.yaml": skill("read", template={"file": "p.md"}),
    }
    context, _ = accept(world(documents, **{"skills/p.md": b"x"}), SCHEMAS)
    by_source = {m.source: m for m in context.manifests}
    caller = by_source["processes/p.yaml"]
    (reference,) = context.references(caller)
    assert context.references(caller) is context.references(caller)
    resolution = context.resolve(caller, reference)
    assert isinstance(resolution, Resolved)
    assert context.resolve(caller, reference) is resolution
    assert context.target(caller, "/spec/steps/measure/uses") is by_source["skills/a.yaml"]
    assert context.target(caller, "/spec/steps/done") is None
    assert context.target(by_source["processes/q.yaml"], "/spec/steps/measure/uses") is None
    assert context.package_of(caller) is None
    target = by_source["skills/a.yaml"]
    assert context.references(target) == ()
    assert context.file_references(target) == ()
    prompted = by_source["processes/q.yaml"]
    assert context.file_references(prompted) == ()
    assert context.resolve_file(target, "p.md") == Found("skills/p.md", b"x")
    (path,) = context.file_references(by_source["skills/b.yaml"])
    assert (path.pointer, path.path) == ("/spec/implementation/template/file", "p.md")
    assert (context.environment, context.registry, context.checked_at) == (None, None, None)
    assert context.files == {"skills/p.md": b"x"}


def test_a_file_is_resolved_only_with_the_files_of_the_packages() -> None:
    context, _ = accept(world({"a.yaml": skill()}), SCHEMAS)
    with pytest.raises(ValueError, match=r"^the files of the packages are not given$"):
        context.resolve_file(context.manifests[0], "p.md")


def test_the_types_of_a_manifest() -> None:
    bounded: JsonObject = {"type": "string", "minLength": 3, "maxLength": 2}
    typed = skill(
        input_type={"type": "object", "properties": {"a": bounded}, "additionalProperties": False}
    )
    context, _ = accept(world({"a.yaml": typed, "b.yaml": environment()}), SCHEMAS)
    manifest, other = context.manifests
    assert context.type_positions(manifest) == ("/spec/input", "/spec/output")
    assert context.type_positions(other) == ()
    assert context.type_problems(other) == ()
    assert [d.pointer for d in context.type_problems(manifest)] == ["/spec/input/properties/a"]
    assert context.type_problems(manifest) is context.type_problems(manifest)
    assert not context.type_accepted(manifest, "/spec/input")
    assert not context.type_accepted(manifest, "/spec/input/properties/a")
    assert context.type_accepted(manifest, "/spec/output")
    assert context.type_accepted(manifest, "/spec/inp")


def test_memo_computes_a_value_once_per_key() -> None:
    context, _ = accept(world({}), SCHEMAS)
    calls: list[int] = []

    def compute() -> int:
        calls.append(1)
        return len(calls)

    assert context.memo(("count", 1), compute) == 1
    assert context.memo(("count", 1), compute) == 1
    assert context.memo(("count", 2), compute) == 2
