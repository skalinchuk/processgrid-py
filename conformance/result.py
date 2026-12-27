"""Judge a conformance result file: valid, complete, and 100 % passed.

Called by ``conformance/check.sh``; not meant to be run on its own. Standard library
only, so it runs with any Python 3.11 or later, whatever the repository's language.

The file must first be valid under the result schema of the pinned specification,
``conformance/result.schema.json`` in its verified archive. The schema is applied by a
small validator for the JSON Schema keywords the result schema uses; a schema that
uses any other keyword fails the check rather than being half applied. Then the check
adds the rules a schema cannot express: the totals agree with the cases, the result is
for the pinned version, every case of the suite has exactly one entry, and every
entry passed. A skipped case counts as not passed.

The suite is the one of the directory, which may have lost cases. With a file that
lists cases, one id per line, each of them has to be in the suite too.

With ``--engine`` the result is judged for a claim as an engine, the scope the
conformance README of the specification defines: every case but those of the type
``http`` must pass, and an ``http`` case may be skipped instead.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import cast

OUTCOMES = ("pass", "fail", "skip", "error")
CASE_ID = re.compile(r"^[a-z][a-z0-9]*(-[a-z0-9]+)*$")
ARGS = (3, 4)
ENGINE = "--engine"
NOT_OF_AN_ENGINE = frozenset({"http"})
"""The case types a claim as an engine leaves out: an engine has no HTTP interface."""
SCHEMA = Path("conformance") / "result.schema.json"


def as_dict(value: object) -> dict[str, object]:
    """Return ``value`` as a JSON object, or an empty one."""
    if isinstance(value, dict):
        # cast: JSON objects hold only JSON values; they are checked on use.
        items = cast("dict[object, object]", value)
        return {str(k): v for k, v in items.items()}
    return {}


def as_list(value: object) -> list[object]:
    """Return ``value`` as a JSON array, or an empty list."""
    if isinstance(value, list):
        # cast: a JSON array holds only JSON values, checked on use.
        return cast("list[object]", value)
    return []


# --- A validator for the keywords of the result schema ------------------------------
# JSON Schema 2020-12, restricted to what a result schema needs. Any other keyword is
# reported as unsupported, so a newer schema can never be applied only in part.

ANNOTATIONS = frozenset(
    {"$schema", "$id", "$comment", "title", "description", "examples", "default"}
)
APPLIED = frozenset(
    {
        "type",
        "const",
        "enum",
        "properties",
        "required",
        "additionalProperties",
        "items",
        "$ref",
        "$defs",
        "oneOf",
        "anyOf",
        "allOf",
        "pattern",
        "minLength",
        "maxLength",
        "minimum",
        "maximum",
        "exclusiveMinimum",
        "exclusiveMaximum",
        "minItems",
        "maxItems",
    }
)


class SchemaError(Exception):
    """The schema uses something the validator cannot apply."""


def is_type(value: object, name: str) -> bool:
    """Tell whether ``value`` is of the JSON type ``name``."""
    number = isinstance(value, (int, float)) and not isinstance(value, bool)
    checks = {
        "object": isinstance(value, dict),
        "array": isinstance(value, list),
        "string": isinstance(value, str),
        "boolean": isinstance(value, bool),
        "null": value is None,
        "number": number,
        "integer": (isinstance(value, int) and not isinstance(value, bool))
        or (isinstance(value, float) and value.is_integer()),
    }
    if name not in checks:
        message = f"unknown type {name!r}"
        raise SchemaError(message)
    return checks[name]


def json_equal(a: object, b: object) -> bool:
    """Compare two JSON values as JSON does: 1 equals 1.0, but not true."""
    return json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True) or (
        is_type(a, "number") and is_type(b, "number") and a == b
    )


def ecma_pattern(pattern: str) -> re.Pattern[str]:
    """Compile a schema pattern; ``$`` matches only at the very end, as in ECMA 262."""
    out: list[str] = []
    in_class = escaped = False
    for char in pattern:
        if escaped:
            out.append(char)
            escaped = False
        elif char == "\\":
            out.append(char)
            escaped = True
        elif char == "[":
            in_class = True
            out.append(char)
        elif char == "]":
            in_class = False
            out.append(char)
        elif char == "$" and not in_class:
            out.append(r"\Z")
        else:
            out.append(char)
    try:
        return re.compile("".join(out))
    except re.error as error:
        message = f"pattern {pattern!r} cannot be compiled: {error}"
        raise SchemaError(message) from error


def resolve(root: dict[str, object], ref: str) -> object:
    """Resolve a reference within the schema document: ``#/<json-pointer>``."""
    if not ref.startswith("#"):
        message = f"$ref {ref!r} points outside the schema"
        raise SchemaError(message)
    node: object = root
    for raw in [p for p in ref[1:].split("/") if p]:
        part = raw.replace("~1", "/").replace("~0", "~")
        node = as_dict(node).get(part)
        if node is None:
            message = f"$ref {ref!r} does not resolve"
            raise SchemaError(message)
    return node


class Validator:
    """Apply one schema document to instances."""

    def __init__(self, root: dict[str, object]) -> None:
        """Keep the document that ``$ref`` resolves against."""
        self.root = root

    def errors(self, value: object, schema: object, at: str = "$") -> list[str]:
        """Return every way ``value`` breaks ``schema``, with its location."""
        if schema is True:
            return []
        if schema is False:
            return [f"{at}: no value is allowed here"]
        rules = as_dict(schema)
        unknown = sorted(set(rules) - ANNOTATIONS - APPLIED)
        if not isinstance(schema, dict) or unknown:
            message = f"keyword(s) {', '.join(unknown) or '?'} cannot be applied"
            raise SchemaError(message)
        found: list[str] = []
        if "$ref" in rules:
            found += self.errors(value, resolve(self.root, str(rules["$ref"])), at)
        found += self.type_errors(value, rules, at)
        found += self.combined(value, rules, at)
        if isinstance(value, dict):
            found += self.object_errors(as_dict(value), rules, at)
        if isinstance(value, list):
            found += self.array_errors(as_list(value), rules, at)
        if isinstance(value, str):
            found += self.string_errors(value, rules, at)
        if is_type(value, "number"):
            found += self.number_errors(cast("float", value), rules, at)
        return found

    def type_errors(
        self, value: object, rules: dict[str, object], at: str
    ) -> list[str]:
        """Apply ``type``, ``const`` and ``enum``."""
        found: list[str] = []
        if "type" in rules:
            names = rules["type"]
            allowed = [names] if isinstance(names, str) else as_list(names)
            if not any(is_type(value, str(n)) for n in allowed):
                found.append(f"{at}: is not of type {' or '.join(map(str, allowed))}")
        if "const" in rules and not json_equal(value, rules["const"]):
            found.append(f"{at}: is not {json.dumps(rules['const'])}")
        if "enum" in rules and not any(
            json_equal(value, v) for v in as_list(rules["enum"])
        ):
            found.append(f"{at}: is not one of the allowed values")
        return found

    def combined(self, value: object, rules: dict[str, object], at: str) -> list[str]:
        """Apply ``allOf``, ``anyOf`` and ``oneOf``."""
        found: list[str] = []
        for sub in as_list(rules.get("allOf")):
            found += self.errors(value, sub, at)
        if "anyOf" in rules and all(
            self.errors(value, sub, at) for sub in as_list(rules["anyOf"])
        ):
            found.append(f"{at}: matches none of the allowed forms (anyOf)")
        if "oneOf" in rules:
            matching = [
                sub
                for sub in as_list(rules["oneOf"])
                if not self.errors(value, sub, at)
            ]
            if len(matching) != 1:
                found.append(
                    f"{at}: matches {len(matching)} of the allowed forms,"
                    " not exactly one (oneOf)"
                )
        return found

    def object_errors(
        self, value: dict[str, object], rules: dict[str, object], at: str
    ) -> list[str]:
        """Apply the object keywords."""
        found: list[str] = []
        properties = as_dict(rules.get("properties"))
        found += [
            f"{at}: '{name}' is required"
            for name in map(str, as_list(rules.get("required")))
            if name not in value
        ]
        for name, item in value.items():
            if name in properties:
                found += self.errors(item, properties[name], f"{at}.{name}")
            elif "additionalProperties" in rules:
                extra = rules["additionalProperties"]
                if extra is False:
                    found.append(f"{at}: '{name}' is not allowed")
                else:
                    found += self.errors(item, extra, f"{at}.{name}")
        return found

    def array_errors(
        self, value: list[object], rules: dict[str, object], at: str
    ) -> list[str]:
        """Apply the array keywords."""
        found: list[str] = []
        if "items" in rules:
            for index, item in enumerate(value):
                found += self.errors(item, rules["items"], f"{at}[{index}]")
        if len(value) < cast("int", rules.get("minItems", 0)):
            found.append(f"{at}: has fewer than {rules['minItems']} items")
        if "maxItems" in rules and len(value) > cast("int", rules["maxItems"]):
            found.append(f"{at}: has more than {rules['maxItems']} items")
        return found

    def string_errors(self, value: str, rules: dict[str, object], at: str) -> list[str]:
        """Apply the string keywords."""
        found: list[str] = []
        if len(value) < cast("int", rules.get("minLength", 0)):
            found.append(f"{at}: is shorter than {rules['minLength']} characters")
        if "maxLength" in rules and len(value) > cast("int", rules["maxLength"]):
            found.append(f"{at}: is longer than {rules['maxLength']} characters")
        if "pattern" in rules and not ecma_pattern(str(rules["pattern"])).search(value):
            found.append(f"{at}: does not match the pattern {rules['pattern']}")
        return found

    def number_errors(
        self, value: float, rules: dict[str, object], at: str
    ) -> list[str]:
        """Apply the numeric bounds."""
        bounds = (
            ("minimum", lambda limit: value < limit, "below"),
            ("exclusiveMinimum", lambda limit: value <= limit, "not above"),
            ("maximum", lambda limit: value > limit, "above"),
            ("exclusiveMaximum", lambda limit: value >= limit, "not below"),
        )
        return [
            f"{at}: is {words} {rules[key]}"
            for key, broken, words in bounds
            if key in rules and broken(cast("float", rules[key]))
        ]


def schema_problems(data: object, spec_dir: Path) -> list[str]:
    """Return why ``data`` is not valid under the result schema of the specification."""
    path = spec_dir / SCHEMA
    try:
        schema: object = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        return [f"cannot read the result schema {SCHEMA} of the specification: {error}"]
    try:
        errors = Validator(as_dict(schema)).errors(data, schema)
    except SchemaError as error:
        return [f"cannot apply the result schema {SCHEMA}: {error}"]
    return [f"schema: {error}" for error in errors]


def suite_ids(spec_dir: Path) -> set[str]:
    """Return the ids of the suite: ``conformance/cases/<type>/<id>.yaml``."""
    return set(suite_types(spec_dir))


def suite_types(spec_dir: Path) -> dict[str, str]:
    """Return the type of each case of the suite, by its id: the directory it is in."""
    cases = spec_dir / "conformance" / "cases"
    return {path.stem: path.parent.name for path in cases.glob("*/*.yaml")}


def listed_problems(listed: Path, suite: set[str]) -> list[str]:
    """Return why the suite does not hold every case that the file ``listed`` names."""
    try:
        lines = [line.strip() for line in listed.read_text("utf-8").splitlines()]
    except (OSError, UnicodeDecodeError) as error:
        return [f"cannot read the list of cases {listed}: {error}"]
    ids = [line for line in lines if line and not line.startswith("#")]
    if not ids:
        return [f"the list of cases {listed} names no case"]
    missing = sorted(set(ids) - suite)
    return [f"case {i}, listed in {listed}, is not in the suite" for i in missing]


def problems_of(
    data: dict[str, object],
    version: str,
    suite: set[str],
    skippable: frozenset[str] = frozenset(),
) -> list[str]:
    """Return every reason the result is not a complete, passing result.

    A case of ``skippable`` may be skipped instead of passed.
    """
    problems: list[str] = []
    if data.get("formatVersion") != 1:
        problems.append("formatVersion is not 1")
    engine = as_dict(data.get("engine"))
    if not engine.get("name") or not engine.get("version"):
        problems.append("engine.name and engine.version are required")
    if data.get("specVersion") != version:
        problems.append(
            f"specVersion is {data.get('specVersion')!r}, pinned {version!r}"
        )
    counts = dict.fromkeys(OUTCOMES, 0)
    ids: list[str] = []
    for item in as_list(data.get("cases")):
        case = as_dict(item)
        case_id, outcome = str(case.get("id", "")), str(case.get("outcome", ""))
        if not CASE_ID.match(case_id) or outcome not in OUTCOMES:
            problems.append(f"malformed case entry {json.dumps(item)[:80]}")
            continue
        ids.append(case_id)
        counts[outcome] += 1
        if outcome != "pass" and not (outcome == "skip" and case_id in skippable):
            problems.append(f"case {case_id}: {outcome}")
    totals = as_dict(data.get("totals"))
    expected_totals = {"cases": len(ids), **counts}
    for key, value in expected_totals.items():
        if totals.get(key) != value:
            problems.append(
                f"totals.{key} is {totals.get(key)!r}, the cases give {value}"
            )
    duplicates = sorted({i for i in ids if ids.count(i) > 1})
    problems += [f"case {i} has more than one entry" for i in duplicates]
    missing = sorted(suite - set(ids))
    problems += [f"case {i} of the suite has no entry" for i in missing]
    unknown = sorted(set(ids) - suite)
    problems += [f"case {i} is not in the suite" for i in unknown]
    if not suite:
        problems.append("the suite has no case: is the specification unpacked right?")
    return problems


def main(argv: list[str]) -> int:
    """Check ``[--engine] <result-file> <version> <spec-dir> [<list-of-cases>]``."""
    engine = bool(argv) and argv[0] == ENGINE
    if engine:
        argv = argv[1:]
    if len(argv) not in ARGS:
        print(
            "usage: result.py [--engine] <result-file> <version> <spec-dir>"
            " [<list-of-cases>]",
            file=sys.stderr,
        )
        return 2
    result_file, version, spec_dir = Path(argv[0]), argv[1], Path(argv[2])
    types = suite_types(spec_dir)
    suite = set(types)
    skippable = frozenset(
        case for case, kind in types.items() if engine and kind in NOT_OF_AN_ENGINE
    )
    try:
        raw: object = json.loads(result_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as error:
        print(f"conformance: FAIL (cannot read {result_file}: {error})")
        return 1
    data = as_dict(raw)
    problems = schema_problems(raw, spec_dir)
    problems += problems_of(data, version, suite, skippable)
    for listed in argv[3:]:
        problems += listed_problems(Path(listed), suite)
    total = len(as_list(data.get("cases")))
    passed = sum(
        1 for c in as_list(data.get("cases")) if as_dict(c).get("outcome") == "pass"
    )
    rate = f"{passed}/{total} passed"
    required = "100 % of the suite is required"
    if engine:
        skipped = sum(
            1
            for c in as_list(data.get("cases"))
            if as_dict(c).get("outcome") == "skip" and as_dict(c).get("id") in skippable
        )
        kinds = ", ".join(sorted(NOT_OF_AN_ENGINE))
        rate += f", {skipped} {kinds} skipped as an engine"
        required = f"as an engine, every case but those of the type {kinds} must pass"
    if problems:
        for problem in problems[:50]:
            print(f"  {problem}")
        print(f"conformance: FAIL ({rate}; {required})")
        return 1
    print(f"conformance: OK ({rate}, specification {version})")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
