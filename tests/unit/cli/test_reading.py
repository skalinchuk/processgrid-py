"""Reading package directories and manifest files into the world of static validation."""

import os
from pathlib import Path

import pytest

from processgrid.cli.reading import PathError, name_of, read_directory, read_file, read_world
from processgrid.core.validator import Link

DESCRIPTOR = (
    b"apiVersion: processgrid/v1alpha1\nkind: Package\nmetadata: {name: lab, version: 1.0.0}\n"
)


def _package(root: Path, *, listed: str = "") -> Path:
    root.mkdir(parents=True)
    spec = f"spec: {{manifests: [{listed}]}}\n" if listed else ""
    (root / "processgrid.yaml").write_bytes(DESCRIPTOR + spec.encode())
    return root


@pytest.mark.parametrize(
    ("path", "name"),
    [
        (".", ""),
        ("./", ""),
        ("pkg", "pkg"),
        ("./pkg/", "pkg"),
        ("pkg/../other/./x.yaml", "other/x.yaml"),
        ("../pkg", "../pkg"),
        ("/abs/pkg", "/abs/pkg"),
    ],
)
def test_a_path_is_named_with_slashes_and_no_needless_segment(path: str, name: str) -> None:
    assert name_of(path) == name


def test_a_directory_is_read_whole_links_not_followed(tmp_path: Path) -> None:
    (tmp_path / "b" / "c").mkdir(parents=True)
    (tmp_path / "a.yaml").write_bytes(b"a")
    (tmp_path / "b" / "c" / "d.txt").write_bytes(b"d")
    (tmp_path / "b" / "link").symlink_to("./c/d.txt")
    (tmp_path / "loop").symlink_to(".")
    (tmp_path / "empty").mkdir()
    files, directories = read_directory(tmp_path)
    assert directories == {"b", "b/c", "empty"}
    assert files == {
        "a.yaml": b"a",
        "b/c/d.txt": b"d",
        "b/link": Link("./c/d.txt"),
        "loop": Link("."),
    }


def test_an_entry_that_is_not_a_file_is_left_out(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "a.yaml").write_bytes(b"a")
    assert read_directory(tmp_path) == ({"a.yaml": b"a"}, frozenset())


def test_an_unreadable_directory_is_refused(tmp_path: Path) -> None:
    locked = tmp_path / "locked"
    locked.mkdir()
    locked.chmod(0)
    try:
        with pytest.raises(PathError) as refusal:
            read_directory(tmp_path)
    finally:
        locked.chmod(0o700)
    assert str(refusal.value) == f"cannot read the directory {locked}: Permission denied"


def test_an_unreadable_file_is_refused(tmp_path: Path) -> None:
    locked = tmp_path / "locked.yaml"
    locked.write_bytes(b"a")
    locked.chmod(0)
    with pytest.raises(PathError) as refusal:
        read_file(locked)
    assert str(refusal.value) == f"cannot read the file {locked}: Permission denied"


def test_packages_and_manifest_files_are_read_together(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _package(tmp_path / "lab", listed="skills")
    (tmp_path / "lab" / "skills").mkdir()
    (tmp_path / "lab" / "skills" / "a.yaml").write_bytes(b"a: 1\n")
    (tmp_path / "lab" / "notes.yaml").write_bytes(b"n: 1\n")
    (tmp_path / "loose.json").write_bytes(b"{}")
    world = read_world(["./lab/", "loose.json"])
    assert sorted(document.name for document in world.documents) == [
        "lab/processgrid.yaml",
        "lab/skills/a.yaml",
        "loose.json",
    ]
    assert world.files is not None
    assert sorted(world.files) == ["lab/notes.yaml", "lab/processgrid.yaml", "lab/skills/a.yaml"]


def test_the_package_at_the_top_has_names_from_its_root(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_package(tmp_path / "lab"))
    (tmp_path / "lab" / "a.yaml").write_bytes(b"a: 1\n")
    world = read_world(["."])
    assert sorted(document.name for document in world.documents) == ["a.yaml", "processgrid.yaml"]


def test_manifest_files_alone_give_no_files_of_packages(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_bytes(b"a: 1\n")
    world = read_world([str(tmp_path / "a.yaml")])
    assert [document.name for document in world.documents] == [f"{tmp_path.as_posix()}/a.yaml"]
    assert world.documents[0].content == b"a: 1\n"
    assert world.files is None


def test_a_path_that_does_not_exist_is_refused() -> None:
    with pytest.raises(PathError, match=r"^missing\.yaml does not exist$"):
        read_world(["missing.yaml"])


def test_a_directory_without_a_descriptor_is_refused(tmp_path: Path) -> None:
    (tmp_path / "a.yaml").write_bytes(b"a: 1\n")
    with pytest.raises(PathError) as refusal:
        read_world([str(tmp_path)])
    assert str(refusal.value) == (
        f"the directory {tmp_path} is not a package: it has no processgrid.yaml"
    )


def test_a_path_that_is_neither_a_directory_nor_a_file_is_refused(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe")
    with pytest.raises(PathError) as refusal:
        read_world([str(tmp_path / "pipe")])
    assert str(refusal.value) == f"{tmp_path / 'pipe'} is neither a directory nor a regular file"


@pytest.mark.parametrize(
    "paths",
    [["lab", "lab"], ["lab", "./lab/"], ["lab", "lab/a.yaml"], ["lab/a.yaml", "lab/a.yaml"]],
)
def test_a_file_named_twice_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, paths: list[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    _package(tmp_path / "lab")
    (tmp_path / "lab" / "a.yaml").write_bytes(b"a: 1\n")
    with pytest.raises(PathError) as refusal:
        read_world(paths)
    assert str(refusal.value) in {
        f"the file lab/{name} is named twice; name each package and file once"
        for name in ("a.yaml", "processgrid.yaml")
    }


def test_a_manifest_file_of_the_package_at_the_top_is_named_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_package(tmp_path / "lab"))
    (tmp_path / "lab" / "a.yaml").write_bytes(b"a: 1\n")
    with pytest.raises(PathError, match=r"^the file a\.yaml is named twice; "):
        read_world([".", "a.yaml"])


def test_files_of_different_packages_may_share_a_path_from_their_roots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _package(tmp_path / "one")
    _package(tmp_path / "two")
    world = read_world(["one", "two"])
    assert world.files is not None
    assert sorted(world.files) == ["one/processgrid.yaml", "two/processgrid.yaml"]


def test_hidden_entries_are_not_read(tmp_path: Path) -> None:
    (tmp_path / ".hidden").write_bytes(b"h")
    (tmp_path / ".github" / "workflows").mkdir(parents=True)
    (tmp_path / ".github" / "workflows" / "ci.yaml").write_bytes(b"on: push\n")
    (tmp_path / "b" / ".venv").mkdir(parents=True)
    (tmp_path / "b" / ".venv" / "python").symlink_to("/usr/bin/python3")
    (tmp_path / "b" / ".l.yaml").symlink_to("x")
    # Nothing under a hidden directory is read, not even what cannot be read.
    (tmp_path / ".git").mkdir()
    (tmp_path / ".git" / "config").write_bytes(b"c")
    (tmp_path / ".git" / "config").chmod(0)
    (tmp_path / "b" / "a.yaml").write_bytes(b"a")
    assert read_directory(tmp_path) == ({"b/a.yaml": b"a"}, frozenset({"b"}))


def test_a_descriptor_that_is_a_link_inside_the_package_is_read(tmp_path: Path) -> None:
    root = tmp_path / "lab"
    root.mkdir()
    (root / "real.yaml").write_bytes(DESCRIPTOR)
    (root / "processgrid.yaml").symlink_to("real.yaml")
    world = read_world([str(root)])
    documents = {document.name: document.content for document in world.documents}
    assert documents[f"{root.as_posix()}/processgrid.yaml"] == DESCRIPTOR


@pytest.mark.parametrize("target", ["../real.yaml", "missing.yaml", "/etc/hostname", "sub"])
def test_a_descriptor_that_is_a_link_leading_nowhere_inside_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, target: str
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "real.yaml").write_bytes(DESCRIPTOR)
    (tmp_path / "lab" / "sub").mkdir(parents=True)
    (tmp_path / "lab" / "sub" / "x.yaml").write_bytes(DESCRIPTOR)
    (tmp_path / "lab" / "processgrid.yaml").symlink_to(target)
    with pytest.raises(PathError) as refusal:
        read_world(["lab"])
    assert str(refusal.value) == (
        "the descriptor lab/processgrid.yaml is neither a regular file of the package nor a"
        " symbolic link to one inside it"
    )


def test_a_manifest_file_belongs_to_no_package_whatever_its_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(_package(tmp_path / "lab"))
    (tmp_path / "lab" / ".drafts").mkdir()
    (tmp_path / "lab" / ".drafts" / "p.yaml").write_bytes(b"p: 1\n")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "p.yaml").write_bytes(b"o: 1\n")
    world = read_world([".", ".drafts/p.yaml", "../out/p.yaml"])
    assert world.outside == frozenset({".drafts/p.yaml", "../out/p.yaml"})
    alone = read_world([".drafts/p.yaml"])
    assert alone.outside == frozenset({".drafts/p.yaml"})
    assert alone.files is None


def _twice(paths: list[str]) -> str:
    with pytest.raises(PathError) as refusal:
        read_world(paths)
    return str(refusal.value)


def test_a_file_named_by_a_relative_and_an_absolute_path_is_named_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "env.yaml").write_bytes(b"a: 1\n")
    assert _twice(["env.yaml", str(tmp_path / "env.yaml")]) == (
        f"the file {tmp_path}/env.yaml is named twice, also as env.yaml;"
        " name each package and file once"
    )


def test_a_package_named_by_a_relative_and_an_absolute_path_is_named_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    _package(tmp_path / "lab")
    (tmp_path / "alias").symlink_to("lab")
    for other in (str(tmp_path / "lab"), "alias"):
        assert _twice(["lab", other]).startswith(
            f"the file {other}/processgrid.yaml is named twice, also as lab/processgrid.yaml;"
        )


@pytest.mark.parametrize("first", ["lab", "file"])
def test_a_file_of_a_package_given_too_is_named_twice(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, first: str
) -> None:
    monkeypatch.chdir(tmp_path)
    _package(tmp_path / "lab")
    (tmp_path / "lab" / "a.yaml").write_bytes(b"a: 1\n")
    (tmp_path / "lab" / "away.yaml").symlink_to("../real.yaml")
    (tmp_path / "real.yaml").write_bytes(b"r: 1\n")
    (tmp_path / "alias.yaml").symlink_to("lab/a.yaml")
    inside = ["lab/a.yaml", str(tmp_path / "lab" / "a.yaml"), "alias.yaml", "lab/away.yaml"]
    for file in inside:
        assert " is named twice" in _twice(["lab", file] if first == "lab" else [file, "lab"])
    # What a link of the package leads to outside it is not read with the package.
    assert read_world(["lab", "real.yaml"]).outside == frozenset({"real.yaml"})


def test_a_link_and_its_target_are_one_file_and_equal_files_are_two(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    (tmp_path / "a.yaml").write_bytes(b"a: 1\n")
    (tmp_path / "copy.yaml").write_bytes(b"a: 1\n")
    (tmp_path / "one.yaml").symlink_to("a.yaml")
    (tmp_path / "two.yaml").symlink_to("a.yaml")
    for paths in (["a.yaml", "one.yaml"], ["one.yaml", "a.yaml"], ["one.yaml", "two.yaml"]):
        assert _twice(paths).startswith(f"the file {paths[1]} is named twice, also as {paths[0]};")
    world = read_world(["one.yaml", str(tmp_path / "copy.yaml")])
    assert [d.name for d in world.documents] == ["one.yaml", f"{tmp_path}/copy.yaml"]
