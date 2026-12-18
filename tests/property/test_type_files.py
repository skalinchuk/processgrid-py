"""Moving the types of a world into schema files changes no verdict.

A skill takes an input of one drawn type and a process, whose input is of another, passes its
input on; the edge is decided by assignability, and the expression ``${ input }`` is checked over
the type of the process. The same world with each type in a file of its own, and its definitions in
another, gives the same diagnostics. A drawn type is a schema of the profile with definitions that
may refer to each other and to themselves (``profile_documents``).
"""

from hypothesis import given
from tests.property.strategies import profile_documents
from tests.unit.validator.manifests import process, skill
from tests.unit.validator.test_type_files import filed, verdict

from processgrid.core._json import JsonObject


def _world(source: JsonObject, target: JsonObject) -> JsonObject:
    caller = process()
    spec = caller["spec"]
    assert isinstance(spec, dict)
    spec["input"] = source
    steps = spec["steps"]
    assert isinstance(steps, dict)
    step = steps["measure"]
    assert isinstance(step, dict)
    step["with"] = "${ input }"
    return {"manifests": {"p.yaml": caller, "s.yaml": skill(input_type=target)}, "files": {}}


@given(profile_documents(), profile_documents())
def test_types_in_files_give_the_verdict_of_types_written_in_place(
    source: JsonObject, target: JsonObject
) -> None:
    written = _world(source, target)
    moved_world, moved = filed(written)
    assert set(moved) == {"p.yaml", "s.yaml"}
    assert verdict(moved_world, moved) == verdict(written, moved)


@given(profile_documents())
def test_a_type_moved_into_a_file_is_assignable_to_itself(schema: JsonObject) -> None:
    written = _world(schema, schema)
    moved_world, moved = filed(written)
    found = verdict(moved_world, moved)
    assert found == verdict(written, moved)
    # An expression over a type that has no type of the profile of expressions is refused alike.
    assert {code for code, _, _ in found} <= {"PGX217"}
