"""Evaluating the expressions of a skill: the elements of a composite, the variables of a prompt."""

from collections.abc import Mapping

from processgrid.core._json import JsonValue
from processgrid.core.cel import Checked, Failed, evaluate
from processgrid.core.cel.templates import Form
from processgrid.core.diagnostics import ABSENT, Absent, child
from processgrid.core.validator.checked import PLAIN, Variables, check_string
from processgrid.core.validator.context import Context
from processgrid.core.validator.resolve import Manifest
from processgrid.ports import TypedError


def evaluated(  # noqa: PLR0913, PLR0917 - a value, where it is written and what it reads
    context: Context,
    manifest: Manifest,
    pointer: str,
    value: JsonValue,
    variables: Variables,
    values: Mapping[str, JsonValue],
) -> JsonValue:
    """Return ``value``, written at ``pointer`` of ``manifest``, with its expressions evaluated.

    ``variables`` are the types, ``values`` the values of what an expression may read. Members are
    evaluated in the order of their names; the first evaluation that fails raises a ``TypedError``
    of the type ``expression-error``, as a step reports one.
    """

    def walk(value: JsonValue, at: str, form: Form) -> JsonValue | Absent:
        if isinstance(value, str):
            checked = check_string(context, manifest, at, value, form, variables)
            # Static validation has checked every expression of a package that was loaded.
            assert isinstance(checked, Checked)  # noqa: S101 - see above
            found = evaluate(checked, values)
            if isinstance(found, Failed):
                code = found.diagnostics[0].code
                raise TypedError("expression-error", payload={"code": code})
            return found
        if isinstance(value, dict):
            members = {name: walk(value[name], child(at, name), "member") for name in sorted(value)}
            return {name: item for name, item in members.items() if item is not ABSENT}
        if isinstance(value, list):
            return [present(item, child(at, index)) for index, item in enumerate(value)]
        return value

    def present(value: JsonValue, at: str) -> JsonValue:
        found = walk(value, at, PLAIN)
        # Only the value of a member may be left out.
        assert not isinstance(found, Absent)  # noqa: S101 - see above
        return found

    return present(value, pointer)
