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
`conformance/check.sh fetch <dir>` downloads the archive, **fails unless its SHA-256 equals the pinned one**, fails on any member that is absolute or has a `..` component, fails unless it holds exactly one top-level directory `processgrid-spec-<version>/` of the pinned `version` (the only place the archive states its version), unpacks that directory's content, fails unless `conformance/cases/` and `conformance/result.schema.json` are there, and only then puts it in `<dir>`: on any failure nothing is left unpacked. The new copy replaces an earlier `<dir>` by renames within its parent directory, and any step that fails (a parent that cannot be created or written, a rename that fails) fails the command before its success line and leaves the earlier `<dir>` as it was; `archive <file>` replaces `<file>` the same way.
When the environment variable `PROCESSGRID_SPEC_ARCHIVE` names a file, that local copy of the archive is used instead of the `url`, with the same checks of the digest and the version; when it names no file, `fetch` fails. Unset or empty, the `url` is downloaded.
When the `url` answers 404, `fetch` fails with "specification <version> not yet published": the release is pinned before its archive is published, and until it is, every check that fetches it fails in CI with that message. This is a known gap, not a pass; locally, set `PROCESSGRID_SPEC_ARCHIVE` to a copy of the archive.
To move to a new release of the specification, change all three values in one commit, with the digest computed from the downloaded archive and checked by a reviewer.
A check that fetches the specification fails while a value is empty.

## Progress towards conformance

Until the engine passes the whole suite, the `conformance` slot stays inactive and `scripts/verify.sh conformance-progress` guards what already passes:

- it fetches the pinned specification with `conformance/check.sh fetch`, which uses `PROCESSGRID_SPEC_ARCHIVE` when that is set;
- `scripts/conformance_runner.py` runs every case of the suite and writes `reports/conformance-result.json`, valid under the specification's result schema, with one entry for every case: `pass`, `fail` (with the engine's output and where it differs), `skip` (with the reason: the engine does not implement that part yet) or `error` (a case that cannot be read or that the case format rejects, or an output that is not JSON data; it is never dropped). A handler awards a pass only when it has established the whole verdict. An expression case in the language `cel` is type-checked and, when the checker accepts it, evaluated; the type it gets is compared with `expect.type` by assignability in both directions. A validation case that gives no context beyond its manifests and files, and no package descriptor, is read, validated against the schema of each manifest's kind, and checked at the type positions of each manifest valid under its schema; since a manifest that cannot be read or violates its schema takes part in no other rule, the handler reports what it finds only when at least one manifest is such a manifest and every other one is equal, as JSON, to the only manifest of a validation case of the same release that gives that manifest and nothing else and expects validity with no diagnostic (at most one such manifest). Any other case, every decide case included, is a `skip` with the reason. The runner fails before any case runs when a file under `conformance/cases/` does not lie at `<type>/<id>.yaml`. Before the suite, it checks its own reading of the case format on the specification's self-tests: each passes when a stub engine returns what it expects, and fails with each seeded wrong output, each of which changes exactly one thing the self-test states (a diagnostic left out, or one of its stated members changed or, for `expected`, left out; an outcome, code, type or value; a command added, left out, retyped or given a member, or the order reversed);
- `scripts/conformance_progress.py` fails when [`passing.txt`](passing.txt) is empty, when a case it lists does not pass, when any entry has the outcome `error`, when a case of the suite has no entry in the result or the result has an entry for anything else, and when the cases of the suite differ from the entries of the release's `conformance/results/schema-level.json`, an independent list of every case; it prints the counts of each outcome and of the list. It also fails when a case that [`passing.txt`](passing.txt) lists in any commit of the history of `HEAD` is no longer listed, unless [`passing-removed.txt`](passing-removed.txt) names it with a reason (one removal per line: the id, a space and the reason), reviewed with the change; when a removal gives no reason, names a case twice, names a case never listed or names one still listed; and when the history cannot be read, outside a git repository or in a shallow clone. The CI job checks out the whole history.

`scripts/verify.sh conformance-progress --update` adds the cases that newly pass to `passing.txt`, except a case named in `passing-removed.txt`; it never removes one. It judges the list it would write against the result and both inventories of the suite first, and refuses, leaving `passing.txt` byte for byte as it was, when any input cannot be read or that list would not pass; otherwise it replaces the file atomically.
The comparison of an engine's output with a case follows the specification's comparison rules, in `scripts/conformance_compare.py`; it first checks the output's shape, each reported diagnostic against the release's `schemas/common/diagnostic.schema.json`, and an output of another shape is a `fail`, never a `pass`; it is tested against the independent corpus in [`tests/corpus/comparator/`](../tests/corpus/README.md).
In CI the job of the same name runs it, and the `spec-data` job checks the vendored data against the archive that `conformance/check.sh archive <file>` writes after the same checks as `fetch`; while the pinned release is not yet published, both jobs fail with "specification not yet published" (see above).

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
