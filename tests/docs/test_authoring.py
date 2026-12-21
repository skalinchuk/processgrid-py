"""Every manifest of the authoring guide passes ``pg validate``, and every kind has one.

The kinds are those of the vendored schemas of the specification: each schema whose ``kind`` is a
constant in PascalCase, as the specification writes the kinds of manifests (the kinds of steps and
of triggers are lower case). The test prints how many manifests of each kind it validated, and
fails on a directory without manifests, on a kind without an example, and on a diagnostic that is
an error.
"""

import shutil
from pathlib import Path

import pytest

from processgrid import _spec
from processgrid.cli.main import main
from processgrid.core.documents import Parsed, read_yaml

ROOT = Path(__file__).resolve().parents[2]
AUTHORING = ROOT / "docs" / "authoring"
SUFFIXES = (".yaml", ".yml", ".json")


def kinds_of_the_specification() -> set[str]:
    """Return the kinds of manifest that the vendored schemas define."""
    found: set[str] = set()
    for schema in _spec.schemas().values():
        if not isinstance(schema, dict):
            continue
        properties = schema.get("properties")
        kind = properties.get("kind") if isinstance(properties, dict) else None
        const = kind.get("const") if isinstance(kind, dict) else None
        if isinstance(const, str) and const[:1].isupper():
            found.add(const)
    return found


def manifests(directory: Path) -> dict[Path, str]:
    """Return every manifest below ``directory`` with its kind."""
    found: dict[Path, str] = {}
    for path in sorted(directory.rglob("*")):
        if path.suffix not in SUFFIXES or not path.is_file():
            continue
        reading = read_yaml(path.read_bytes(), source=str(path))
        assert isinstance(reading, Parsed), f"{path} cannot be read"
        value = reading.value
        if isinstance(value, dict) and isinstance(value.get("kind"), str):
            found[path] = str(value["kind"])
    return found


def packages(directory: Path) -> list[Path]:
    """Return the package directories below ``directory``."""
    return sorted(path.parent for path in directory.rglob("processgrid.yaml"))


def test_the_specification_has_kinds() -> None:
    assert len(kinds_of_the_specification()) >= 9


def test_every_manifest_is_valid(
    capsys: pytest.CaptureFixture[str],
) -> None:
    found = manifests(AUTHORING)
    roots = packages(AUTHORING)
    assert found, "docs/authoring/ has no manifest"
    assert roots, "docs/authoring/ has no package"
    outside = [path for path in found if not any(root in path.parents for root in roots)]
    assert not outside, f"manifests outside a package, which pg validate would not see: {outside}"
    code = main(["validate", *map(str, roots)])
    shown = capsys.readouterr()
    assert code == 0, shown.out + shown.err
    assert f"documents {len(found)}, errors 0" in shown.out, shown.out
    counts = {kind: sorted(found.values()).count(kind) for kind in sorted(set(found.values()))}
    with capsys.disabled():
        print(f"\nauthoring manifests: {len(found)} valid, by kind {counts}")


def test_every_kind_has_an_example() -> None:
    missing = kinds_of_the_specification() - set(manifests(AUTHORING).values())
    assert not missing, f"no example of the kinds {sorted(missing)}"


def test_an_invalid_manifest_fails(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """A manifest that is not valid fails the check: here a step names a skill that is not there."""
    copy = tmp_path / "label-desk"
    shutil.copytree(AUTHORING / "label-desk", copy)
    process = copy / "processes" / "print-label.yaml"
    process.write_text(process.read_text().replace("format-label@^1", "missing-label@^1"))
    assert main(["validate", str(copy)]) == 1
    assert "PGV015" in capsys.readouterr().out


def test_a_missing_kind_is_found(tmp_path: Path) -> None:
    copy = tmp_path / "label-desk"
    shutil.copytree(AUTHORING / "label-desk", copy)
    (copy / "policies" / "development.yaml").unlink()
    assert "Policy" in kinds_of_the_specification() - set(manifests(copy).values())


def test_an_empty_directory_has_nothing(tmp_path: Path) -> None:
    assert not manifests(tmp_path)
    assert not packages(tmp_path)
