# Conformance and eval slots

Three checks that the engine activates when it can run them: the conformance suite of the specification, the engine's eval suites, and the specification's authoring benchmark.
A slot is **active** when `scripts/verify.sh --list` names it; until then its job in the [conformance workflow](../.github/workflows/conformance.yml) is skipped, and the `slots` job and `conformance/check.sh` say which command the engine must provide.

| Slot | Command the engine provides | Run by | Threshold |
| --- | --- | --- | --- |
| `conformance` | `scripts/verify.sh conformance <spec-dir> <result-file>`: run the suite of the specification unpacked in `<spec-dir>` and write the result to `<result-file>` in the specification's conformance result format | `conformance/check.sh conformance [<result-file>]` | 100 % of the suite passes |
| `evals` | `scripts/verify.sh evals`: run `pg eval` on every eval suite of the repository | `conformance/check.sh evals` | each suite's own threshold |
| `authoring-evals` | `scripts/verify.sh authoring-evals`: run the specification's authoring benchmark | `conformance/check.sh authoring-evals` | no regression in authoring success against the recorded baseline |

`conformance/check.sh slots` lists which slots are active.
Only a listing that succeeds decides it: when `scripts/verify.sh` is missing, exits with an error or names no check at all, every command of `conformance/check.sh` fails instead of skipping the slots.

## The pinned specification

The engine is tested against one release of the specification, pinned in [`spec-release.txt`](spec-release.txt): its `version`, the `url` of its release archive and the archive's `sha256`.
`conformance/check.sh fetch <dir>` downloads the archive, **fails unless its SHA-256 equals the pinned one**, fails unless it holds exactly one top-level directory `processgrid-spec-<version>/` of the pinned `version` (the only place the archive states its version), unpacks that directory's content, fails unless `conformance/cases/` and `conformance/result.schema.json` are there, and only then puts it in `<dir>`: on any failure nothing is left unpacked.
When the environment variable `PROCESSGRID_SPEC_ARCHIVE` names a file, that local copy of the archive is used instead of the `url`, with the same checks of the digest and the version; when it names no file, `fetch` fails. Unset or empty, the `url` is downloaded.
When the `url` answers 404, `fetch` fails with "specification <version> not yet published": the release is pinned before its archive is published, and until it is, every check that fetches it fails in CI with that message. This is a known gap, not a pass; locally, set `PROCESSGRID_SPEC_ARCHIVE` to a copy of the archive.
To move to a new release of the specification, change all three values in one commit, with the digest computed from the downloaded archive and checked by a reviewer.
A check that fetches the specification fails while a value is empty.

## What 100 % means

After the runner has written the result, [`result.py`](result.py) fails unless:

- the file is valid under the result schema of the pinned specification, `conformance/result.schema.json` in the verified archive (never a copy in this repository);
- it is a result for the pinned `specVersion`;
- its totals agree with its cases;
- every case of the suite (`conformance/cases/<type>/<id>.yaml` in the specification) has exactly one entry, and no other entry is present;
- every entry has the outcome `pass`; a skipped case counts as not passed.

The check also fails when the runner exits with a non-zero status.

The schema is applied by a small validator in `result.py`, standard library only like the other helpers, for the JSON Schema keywords the result schema uses (types, `const`, `enum`, properties, `required`, `additionalProperties`, `items`, local `$ref`, `oneOf`, `anyOf`, `allOf`, `pattern`, length and numeric bounds).
A schema that uses any other keyword fails the check, so a newer specification cannot be applied only in part; extend the validator, with a test, when that happens.
`test_result.py` tests the validator against a copy of the specification's schema in `testdata/`.
In CI the result file is uploaded as the `conformance-result` artefact, whatever the verdict.
