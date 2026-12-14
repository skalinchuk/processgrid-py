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
    (tmp_path / ".hidden").write_bytes(b"h")
    (tmp_path / "b" / "link").symlink_to("./c/d.txt")
    (tmp_path / "loop").symlink_to(".")
    (tmp_path / "empty").mkdir()
    files = read_directory(tmp_path)
    assert files == {
        ".hidden": b"h",
        "a.yaml": b"a",
        "b/c/d.txt": b"d",
        "b/link": Link("./c/d.txt"),
        "loop": Link("."),
    }


def test_an_entry_that_is_not_a_file_is_left_out(tmp_path: Path) -> None:
    os.mkfifo(tmp_path / "pipe")
    (tmp_path / "a.yaml").write_bytes(b"a")
    assert read_directory(tmp_path) == {"a.yaml": b"a"}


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
