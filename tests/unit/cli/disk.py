"""Helpers of the tests of the command line: worlds of the static corpus on disk, and the schema.

Writing the worlds of the static corpus to a directory, as a person would lay them out on disk.

An entry of ``tests/corpus/static/`` gives its manifests as data and its files as text, bytes or
links, each by its name. Each manifest is written at its name as JSON, which is YAML too, with its
numbers exact; each file is written at its name, a link as a symbolic link. ``paths`` returns what
a person names on the command line to validate the world: the root of every package (``.`` for the
top), then every manifest that lies in no package.
"""

import base64
import json
from pathlib import Path

from jsonschema import Draft202012Validator

from processgrid import _spec
from processgrid.cli.report import dump_json
from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.documents import Parsed, read_yaml
from processgrid.core.validator.world import is_descriptor_name, nearest_root, root_of

CORPUS = Path(__file__).resolve().parents[2] / "corpus" / "static"

# An array of diagnostics, the schema read by the standard library, so that no output of the engine
# is checked by the engine itself.
_DIAGNOSTICS = Draft202012Validator(
    {
        "type": "array",
        "items": json.loads(_spec.read_bytes("schemas/common/diagnostic.schema.json")),
    }
)


def schema_errors(text: str) -> list[str]:
    """Return how the JSON text ``text`` fails to be an array of diagnostics: empty if it is one."""
    # The stub's second overload of iter_errors, deprecated and untyped, makes the member partly
    # unknown; the one-argument call used here is typed.
    errors = _DIAGNOSTICS.iter_errors(json.loads(text))  # pyright: ignore[reportUnknownMemberType]
    return [f"{error.json_path}: {error.message}" for error in errors]


def entry(identifier: str) -> JsonObject:
    """Return the entry ``identifier`` of the static corpus, read with exact numbers."""
    for path in sorted(CORPUS.glob("*.yaml")):
        reading = read_yaml(path.read_bytes(), source=path.name)
        assert isinstance(reading, Parsed)
        assert isinstance(reading.value, dict)
        entries = reading.value["entries"]
        assert isinstance(entries, list)
        for found in entries:
            assert isinstance(found, dict)
            if found["id"] == identifier:
                return found
    raise AssertionError(f"no entry {identifier} in the static corpus")


def _object(value: JsonValue) -> JsonObject:
    assert isinstance(value, dict)
    return value


def write(given: JsonObject, directory: Path) -> list[str]:
    """Write the world ``given`` under ``directory``; return the paths that name it, from there."""
    manifests = _object(given["manifests"])
    for name, value in manifests.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(dump_json(value), encoding="utf-8")
    for name, content in _object(given.get("files", {})).items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, str):
            target.write_bytes(content.encode())
        elif _object(content)["type"] == "bytes":
            target.write_bytes(base64.b64decode(str(_object(content)["base64"])))
        else:
            target.symlink_to(str(_object(content)["target"]))
    roots = frozenset(root_of(name) for name in manifests if is_descriptor_name(name))
    loose = sorted(name for name in manifests if nearest_root(name, roots) is None)
    return [root or "." for root in sorted(roots)] + loose
