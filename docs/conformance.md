# Conformance

This engine implements one release of the ProcessGrid specification, pinned in [`conformance/spec-release.txt`](../conformance/spec-release.txt) with the SHA-256 of its release archive, and is tested against the whole conformance suite of that release. The figures (the version, the digest and how many cases pass) are in the [README](../README.md#conformance); a test runs the suite and fails when they differ from what it finds.

## What the suite tests

The conformance suite is part of the specification: a set of cases, each a YAML document with what is `given` to an engine and what it must `expect`. There are three types of case:

- **validation**: manifests (and the files they refer to, and what the case says about the engine and the registry) are given, and the outcome, `valid` or `invalid`, and the diagnostics of static validation are expected, each with its code, severity and JSON pointer;
- **expression**: an expression of the CEL profile, with the types and values of its variables, is given, and its type and value, or the diagnostics of a type error or an evaluation error, are expected;
- **decide**: the manifests of a run and its history of events are given, and the commands that the interpreter decides next are expected.

The engine passes a case only when its whole output matches, by the comparison rules of the specification; a case that the engine skipped counts as not passed. What the suite does not test is what this engine does beyond the interpreter: how the embedded runtime carries the commands out, the adapters, `@skill`, the embedded API and `pg`. Those are tested by the tests of this repository.

## Running it

In a clone of this repository, with [uv](https://docs.astral.sh/uv/) (the job `conformance` of the CI workflow runs exactly these commands):

<!-- test: job ci.yml conformance -->
```sh
uv sync --locked
scripts/verify.sh conformance
```

The check downloads the release archive, fails unless its SHA-256 is the pinned one, runs every case and fails unless every case passes. With `PROCESSGRID_SPEC_ARCHIVE` set to a local copy of the archive, that copy is used instead of the download, with the same check of its digest. `scripts/verify.sh conformance <spec-dir> <result-file>` runs the suite of a release already unpacked in `<spec-dir>` and writes the result, in the specification's conformance result format, to `<result-file>`. [conformance/README.md](../conformance/README.md) describes the check, and what 100 % means, in full.

The suite of a later release than the pinned one can be run before the engine pins it, from a local copy of its archive given with its version and SHA-256: `conformance/check.sh candidate <archive> <version> <sha256>` checks the archive's digest against the one given, every file against the release's own `SHA256SUMS` and the version against its `CHANGELOG.md`, runs every case with the schemas and data of that release rather than the vendored ones, prints the counts of each outcome per case type and every skipped case with its reason, and fails unless every case type has a case and every case but the `http` cases passes, as a claim of conformance as an engine requires. It is a local command beside the pinned run, never a replacement for it; [A later release than the pinned one](../conformance/README.md#a-later-release-than-the-pinned-one) says what it does in full.

## `processgrid.checking`

A tool that judges manifests without running them, such as a checker of an authoring benchmark or an editor, needs the engine's verdict and nothing else. `processgrid.checking` gives it in the formats of the conformance cases: each function takes the `given` of a case as JSON data and returns what such a case expects of an engine. The conformance check calls the same functions for its validation and expression cases, so the suite tests them too.

| Function | Takes | Returns |
|---|---|---|
| `validate(given)` | the `given` of a `validation` case: `{"manifests": {<name>: <manifest>, ...}}`, and the `files`, `environment`, `registry` and `now` that the case format allows | `{"outcome": "valid" \| "invalid", "diagnostics": [...]}`, the diagnostics in the specification's format and order; `invalid` when one of them is an error |
| `evaluate(given)` | the `given` of an `expression` case: `language` (only `cel`), `expression`, optionally `form`, and `variables`, each with its `type` and `value` | `{"outcome": "value", "value": ..., "type": ...}`, `{"outcome": "absent", "type": ...}`, or `type-error` or `evaluation-error` with `diagnostics` |
| `scopes(given)` | the `given` of a `validation` case | for every place of a manifest that holds expressions: `manifest`, `pointer`, the schema of each variable there (`variables`), the type the place `requires`, and the `form` in which a string there is read |
| `validate_files(files, *, given=None)` | a package given wholly as files, with no manifest embedded: `files` as in a `validation` case, the descriptor `processgrid.yaml` and the manifests included; `given` optionally holds `environment`, `registry` and `now`, and never `manifests` or `files` | what `validate` returns |
| `scopes_files(files, *, given=None)` | the same as `validate_files` | what `scopes` returns, with the name of a file of manifests in `manifest` |
| `admits(schema, value)` | a self-contained type (an object or a boolean, its references inside it) and a value | `{"valid": …, "diagnostics": […]}`: whether the engine admits the value under the type, by the validation it applies to the values of a manifest (portable patterns, exact numbers), the diagnostics pointing into the value |

A `given` that its case format rejects is a mistake of the caller, and raises `ValueError`. That is the case format's JSON Schema and the rules that the specification's `conformance/README.md` adds to it, which no JSON Schema can express:

- a validation case gives at least one manifest, so `validate` and `scopes` refuse `{"manifests": {}}`: a package given wholly as files goes to `validate_files` or `scopes_files`, which refuse files that hold no file of manifests, an empty map among them, since there would be nothing to check;
- a name of `files` is never also the name of an embedded manifest;
- `now` is an RFC 3339 date and time that exists: `2026-02-30T10:00:00Z` has the form, but is no instant;
- the `type` of a variable of an expression case is a schema of the type profile;
- the `value` of a variable is a value of its `type` exactly when `valueOutsideType` is not `true`: a value inside its type with the flag, and one outside it without the flag, are both refused.

The manifests are given as JSON data, by their file names; the files that they refer to, and the documents of a package that are read from its files, are given with their text under `files`.

```python
from processgrid.checking import evaluate, scopes, validate

greet = {
    "apiVersion": "processgrid/v1alpha1",
    "kind": "Process",
    "metadata": {"name": "greet", "version": "1.0.0"},
    "spec": {
        "input": {
            "type": "object",
            "properties": {"name": {"type": "string"}},
            "required": ["name"],
            "additionalProperties": False,
        },
        "output": {"type": "string"},
        "start": "done",
        "steps": {"done": {"kind": "end", "output": "Hello, ${ input.nme }!"}},
    },
}

verdict = validate({"manifests": {"greet.yaml": greet}})
print(verdict["outcome"])
for diagnostic in verdict["diagnostics"]:
    print(diagnostic["code"], diagnostic["pointer"], diagnostic["message"])

for place in scopes({"manifests": {"greet.yaml": greet}}):
    print(place["pointer"], sorted(place["variables"]))

numbers = {"type": {"type": "array", "items": {"type": "integer"}}, "value": [1, 2, 3]}
print(evaluate({"language": "cel", "expression": "size(n) > 2", "variables": {"n": numbers}}))
```

<!-- test: output -->
```text
invalid
PGX202 /spec/steps/done/output The field 'nme' does not exist on input; did you mean 'name'?
/spec/steps/done/output ['input', 'steps']
{'outcome': 'value', 'value': True, 'type': {'type': 'boolean'}}
```
