"""The vendored specification data loads from the package and is handed on as values."""

import re

import pytest

from processgrid import _spec


def test_the_data_records_its_version_and_is_unchanged() -> None:
    assert re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+.*", _spec.spec_version())
    assert len(_spec.files()) >= 60
    assert _spec.altered() == []


def test_every_schema_of_the_index_loads_as_json_data() -> None:
    schemas = _spec.schemas()
    assert "process" in schemas
    assert all(isinstance(schema, dict) for schema in schemas.values())
    index = _spec.read("schemas/index.json")
    assert isinstance(index, dict)
    assert {str(path) for path in index.values()} <= set(_spec.files())


def test_a_changed_file_is_found(monkeypatch: pytest.MonkeyPatch) -> None:
    original = _spec.read_bytes

    def changed(path: str) -> bytes:
        data = original(path)
        return data + b" " if path == "schemas/process.schema.json" else data

    monkeypatch.setattr(_spec, "read_bytes", changed)
    assert _spec.altered() == ["schemas/process.schema.json"]


@pytest.mark.parametrize(
    ("content", "error", "call"),
    [
        (b"{", ValueError, _spec.manifest),
        (b"[]", TypeError, _spec.manifest),
        (b'{"specVersion": 1}', TypeError, _spec.spec_version),
        (b'{"files": []}', TypeError, _spec.files),
    ],
)
def test_a_malformed_manifest_is_refused(
    monkeypatch: pytest.MonkeyPatch,
    content: bytes,
    error: type[Exception],
    call: object,
) -> None:
    def malformed(_path: str) -> bytes:
        return content

    monkeypatch.setattr(_spec, "read_bytes", malformed)
    assert callable(call)
    with pytest.raises(error):
        call()


def test_a_malformed_index_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    def malformed(_path: str) -> bytes:
        return b"[]"

    monkeypatch.setattr(_spec, "read_bytes", malformed)
    with pytest.raises(TypeError, match="index"):
        _spec.schemas()


def test_the_schemas_load_as_a_schema_set_once() -> None:
    schemas = _spec.schema_set()
    assert schemas is _spec.schema_set()
    assert schemas.kinds["Process"] == "schemas/process.schema.json"
    assert len(schemas.schemas) == len([p for p in _spec.files() if p.endswith(".schema.json")])
