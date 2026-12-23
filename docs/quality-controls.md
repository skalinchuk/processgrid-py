# Shared CI controls

The quality controls that this repository shares with the other engines of the project: security, release, API stability and conformance.
Each control is one command that runs the same way locally and in CI; a workflow job only sets up the toolchain and calls it.
The language-specific checks (format, lint, types, tests, mutation, benchmarks, API diff, build) are in `scripts/verify.sh`. Its benchmarks include those of the interpreter (`tests/benchmarks/test_interpreter.py`): decisions on a short and a long history, and over the items of a large `map`.

The shared controls are tested themselves: `python3 -m unittest discover -s <directory>` for `release`, `security` and `conformance`, run on every change by [`.github/workflows/controls.yml`](../.github/workflows/controls.yml).

## Security

Details, tools and thresholds: [`security/README.md`](../security/README.md). Workflows: [`.github/workflows/security.yml`](../.github/workflows/security.yml), and [`.github/workflows/forbidden-terms.yml`](../.github/workflows/forbidden-terms.yml), which runs the trusted scanner of the base branch over a change and never runs the change's code with the secret.

| Control | Command |
| --- | --- |
| Accepted findings are valid and unexpired | `security/check.sh accepted` |
| Static analysis | `security/check.sh sast` |
| Dependency audit | `security/check.sh deps` |
| Secret scan over the full history | `security/check.sh secrets` |
| SBOM | `security/check.sh sbom [out-file]` |
| Forbidden terms, read from `$FORBIDDEN_TERMS` | `security/check.sh forbidden-terms [<repository>]` |
| All of the above | `security/check.sh` |

## Recording an accepted finding

A failing control prints a `finding id` for every finding.
Add a line `<control> <finding-id> <expires YYYY-MM-DD> <reason>` to [`security/accepted-findings.txt`](../security/accepted-findings.txt).
The acceptance holds until the end of the expiry date; after it, every control fails until the line is removed or renewed.

## Release and API stability

Details: [`release/README.md`](../release/README.md). Workflows: [`.github/workflows/commits.yml`](../.github/workflows/commits.yml) on every change, [`.github/workflows/release.yml`](../.github/workflows/release.yml) on a version tag pushed by a maintainer, and never otherwise; it publishes only after a maintainer approves the run in the protected `release` environment.

| Control | Command |
| --- | --- |
| Commit messages are conventional commits | `release/check.sh commits [<range>]` |
| Changelog | `release/check.sh changelog [<from>] [<to>]` |
| Change level of the published schemas (`schemas/**/*.schema.json`) | `release/check.sh schemas [<base>]` |
| The version tag matches the metadata and the change (breaking needs major) | `release/check.sh version <tag>` |
| The public API against the version before the tag, a pre-release included, and against the final release before that while the version promises its API | `release/check.sh api <tag>` |
| The `release` environment requires a reviewer's approval (release workflow only) | `release/check.sh approval [<environment>]` |
| Sign the artefacts in `dist/` and publish the release (release workflow only) | `release/check.sh sign <dir>`, `release/check.sh publish <tag> <dir> <notes>` |

## Conformance and eval slots

Details: [`conformance/README.md`](../conformance/README.md). Workflow: [`.github/workflows/conformance.yml`](../.github/workflows/conformance.yml).
A slot runs once `scripts/verify.sh --list` names it, and is skipped until then.

| Slot | Command | The engine provides |
| --- | --- | --- |
| Progress: the cases listed in `conformance/passing.txt` keep passing | `scripts/verify.sh conformance-progress [--update]` | the check itself |
| Conformance, 100 % of the pinned specification's suite | `conformance/check.sh conformance [<result-file>]` | `scripts/verify.sh conformance [<spec-dir> <result-file>]`: without arguments, the whole suite of the pinned release, fetched; with them, the suite of the specification unpacked in `<spec-dir>`, judged for the pinned version, its result written to `<result-file>`; a suite that lacks a case of `conformance/passing.txt` fails |
| Evals, per-suite thresholds | `conformance/check.sh evals` | `scripts/verify.sh evals` (`pg eval`) |
| Authoring evals, no regression | `conformance/check.sh authoring-evals` | `scripts/verify.sh authoring-evals` |

The pinned specification release (version, URL, SHA-256) is in [`conformance/spec-release.txt`](../conformance/spec-release.txt). `conformance/check.sh fetch <dir>` unpacks it and `conformance/check.sh archive <file>` writes the checked archive; with `PROCESSGRID_SPEC_ARCHIVE=<file>` both use a local copy instead of downloading it.
