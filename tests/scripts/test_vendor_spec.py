"""The vendoring script copies the run-time data of a pinned release and finds any change to it."""

import io
import json
import tarfile
from pathlib import Path

import pytest

from vendor_spec import (
    ENVIRONMENT,
    MANIFEST,
    VendorError,
    archive_path,
    check,
    main,
    pinned,
    read_release,
    select,
    sha256,
    vendored_files,
    write,
)

TOP = "processgrid-spec-9.8.7"
INDEX = {
    "thing": "schemas/thing.schema.json",
    "json-schema-profile": "profiles/json-schema-profile.schema.json",
    "conformance-case": "conformance/case.schema.json",
}
RELEASE = {
    "schemas/index.json": json.dumps(INDEX).encode(),
    "schemas/thing.schema.json": b'{"type": "string"}',
    "schemas/common/name.schema.json": b'{"type": "string", "maxLength": 3}',
    "schemas/README.md": b"# Schemas\n",
    "profiles/json-schema-profile.schema.json": b"{}",
    "profiles/README.md": b"# Profiles\n",
    "conformance/case.schema.json": b'{"type": "object", "additionalProperties": true}',
    "conformance/cases/valid/one/case.yaml": b"id: one\n",
    "examples/valid/thing/one.yaml": b"text\n",
    "docs/README.md": b"# Docs\n",
}
VENDORED = {
    "conformance/case.schema.json",
    "profiles/json-schema-profile.schema.json",
    "schemas/common/name.schema.json",
    "schemas/index.json",
    "schemas/thing.schema.json",
}


def make_archive(
    path: Path, files: dict[str, bytes], top: str = TOP, extra: list[tarfile.TarInfo] | None = None
) -> str:
    """Write a release archive of ``files`` under ``top``; return its SHA-256."""
    with tarfile.open(path, "w:gz") as archive:
        for name, data in files.items():
            info = tarfile.TarInfo(f"{top}/{name}")
            info.size = len(data)
            archive.addfile(info, io.BytesIO(data))
        for info in extra or []:
            archive.addfile(info)
    return sha256(path.read_bytes())


@pytest.fixture
def archive(tmp_path: Path) -> tuple[Path, str]:
    path = tmp_path / f"{TOP}.tar.gz"
    return path, make_archive(path, RELEASE)


def test_the_release_gives_the_schemas_and_the_files_the_index_names(
    archive: tuple[Path, str],
) -> None:
    release = read_release(*archive)
    assert release.version == "9.8.7"
    assert set(release.files) == VENDORED
    assert list(release.files) == sorted(VENDORED)


def test_test_data_and_documents_stay_out() -> None:
    chosen = select(RELEASE)
    assert not any(path.endswith(".md") for path in chosen)
    assert not any(path.startswith(("examples/", "conformance/cases/")) for path in chosen)


def test_writing_records_the_version_the_pin_and_every_digest(
    archive: tuple[Path, str], tmp_path: Path
) -> None:
    target = tmp_path / "_spec"
    assert main([str(archive[0]), "--sha256", archive[1], "--target", str(target)]) == 0
    manifest = json.loads((target / MANIFEST).read_text())
    assert manifest["specVersion"] == "9.8.7"
    assert manifest["archiveSha256"] == archive[1]
    assert manifest["files"] == {path: sha256(RELEASE[path]) for path in sorted(VENDORED)}
    assert set(vendored_files(target)) == VENDORED | {MANIFEST}
    assert pinned(target) == archive[1]


def test_the_check_passes_on_what_was_written_and_prints_the_count(
    archive: tuple[Path, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "_spec"
    write(read_release(*archive), target)
    (target / "__init__.py").write_text("# the loader is not vendored data\n")
    (target / "__pycache__").mkdir()
    (target / "__pycache__" / "x.pyc").write_bytes(b"\0")
    assert main([str(archive[0]), "--check", "--target", str(target)]) == 0
    assert "spec-data: 5 files of specification 9.8.7 checked" in capsys.readouterr().out


def test_one_changed_vendored_byte_fails_the_check(
    archive: tuple[Path, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "_spec"
    write(read_release(*archive), target)
    changed = target / "schemas" / "thing.schema.json"
    data = bytearray(changed.read_bytes())
    data[1] ^= 0x01
    changed.write_bytes(bytes(data))
    assert check(read_release(*archive), target) == [
        "differs from the release: schemas/thing.schema.json"
    ]
    assert main([str(archive[0]), "--check", "--target", str(target)]) == 1
    output = capsys.readouterr().out
    assert "1 difference(s)" in output
    assert "differs from the release: schemas/thing.schema.json" in output


def test_a_missing_and_an_extra_file_fail_the_check(
    archive: tuple[Path, str], tmp_path: Path
) -> None:
    target = tmp_path / "_spec"
    release = read_release(*archive)
    write(release, target)
    (target / "schemas" / "common" / "name.schema.json").unlink()
    (target / "schemas" / "added.schema.json").write_text("{}")
    assert check(release, target) == [
        "missing: schemas/common/name.schema.json",
        "not from the release: schemas/added.schema.json",
    ]


def test_writing_again_removes_what_the_release_no_longer_has(
    archive: tuple[Path, str], tmp_path: Path
) -> None:
    target = tmp_path / "_spec"
    (target / "old" / "deep").mkdir(parents=True)
    (target / "old" / "deep" / "gone.json").write_text("{}")
    (target / "__init__.py").write_text("# kept\n")
    write(read_release(*archive), target)
    assert not (target / "old").exists()
    assert (target / "__init__.py").read_text() == "# kept\n"
    assert check(read_release(*archive), target) == []


def test_an_empty_target_fails_the_check(
    archive: tuple[Path, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    target = tmp_path / "_spec"
    target.mkdir()
    assert main([str(archive[0]), "--check", "--target", str(target)]) == 1
    assert "nothing is vendored" in capsys.readouterr().out
    assert vendored_files(tmp_path / "absent") == {}


def test_a_missing_archive_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.delenv(ENVIRONMENT, raising=False)
    assert main(["--check", "--target", str(tmp_path)]) == 1
    assert "no archive" in capsys.readouterr().out
    assert main([str(tmp_path / "absent.tar.gz"), "--sha256", "0" * 64]) == 1
    assert "missing archive" in capsys.readouterr().out


def test_the_environment_names_the_archive(
    archive: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(ENVIRONMENT, str(archive[0]))
    assert archive_path(None) == archive[0]
    assert archive_path(str(archive[0])) == archive[0]


def test_an_archive_without_the_pinned_digest_is_refused(archive: tuple[Path, str]) -> None:
    with pytest.raises(VendorError, match="not the pinned"):
        read_release(archive[0], "0" * 64)


def test_a_malformed_digest_is_refused(
    archive: tuple[Path, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main([str(archive[0]), "--sha256", "abc", "--target", str(tmp_path)]) == 1
    assert "not a SHA-256: abc" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        (b"not json", "does not record"),
        (b"{}", "does not record"),
        (b'{"archiveSha256": 1}', "records no SHA-256"),
        (b'{"archiveSha256": "ABC"}', "records no SHA-256"),
    ],
)
def test_a_manifest_without_a_pin_is_refused(tmp_path: Path, manifest: bytes, message: str) -> None:
    (tmp_path / MANIFEST).write_bytes(manifest)
    with pytest.raises(VendorError, match=message):
        pinned(tmp_path)


def test_an_empty_archive_is_refused(tmp_path: Path) -> None:
    empty = tmp_path / "empty.tar.gz"
    empty.write_bytes(b"")
    with pytest.raises(VendorError, match="empty archive"):
        read_release(empty, sha256(b""))


def test_a_file_that_is_no_archive_is_refused(tmp_path: Path) -> None:
    other = tmp_path / "other.tar.gz"
    other.write_bytes(b"not an archive")
    with pytest.raises(VendorError, match="not a release archive"):
        read_release(other, sha256(b"not an archive"))


def test_a_release_with_nothing_to_vendor_fails(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = tmp_path / "zero.tar.gz"
    digest = make_archive(path, {"schemas/index.json": b"{}"})
    assert main([str(path), "--sha256", digest, "--target", str(tmp_path / "t")]) == 1
    assert "names no schema" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("files", "top", "message"),
    [
        ({"docs/a.md": b"x"}, TOP, "has no schemas/index.json"),
        ({"schemas/index.json": b"{"}, TOP, "is not JSON"),
        ({"schemas/index.json": b"[]"}, TOP, "does not map schema names"),
        ({"schemas/index.json": b'{"a": 1}'}, TOP, "does not map schema names"),
        ({"schemas/index.json": b'{"a": "schemas/a.json"}'}, TOP, "does not hold"),
        (RELEASE, "something-else", "is not processgrid-spec-<version>"),
    ],
)
def test_a_malformed_release_is_refused(
    tmp_path: Path, files: dict[str, bytes], top: str, message: str
) -> None:
    path = tmp_path / "release.tar.gz"
    digest = make_archive(path, files, top)
    with pytest.raises(VendorError, match=message):
        read_release(path, digest)


def _member(name: str, kind: bytes = tarfile.DIRTYPE, link: str = "") -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.type = kind
    info.linkname = link
    return info


@pytest.mark.parametrize(
    ("member", "message"),
    [
        (_member("/etc"), "unsafe path"),
        (_member(f"{TOP}/../escape"), "unsafe path"),
        (_member(f"{TOP}/schemas/link", tarfile.SYMTYPE, "/etc/passwd"), "link in the archive"),
        (_member(f"{TOP}/schemas/hard", tarfile.LNKTYPE, f"{TOP}/x"), "link in the archive"),
        (_member("second-top"), "2 top directories"),
    ],
)
def test_an_unsafe_archive_is_refused(
    tmp_path: Path, member: tarfile.TarInfo, message: str
) -> None:
    path = tmp_path / "unsafe.tar.gz"
    digest = make_archive(path, RELEASE, extra=[member])
    with pytest.raises(VendorError, match=message):
        read_release(path, digest)
