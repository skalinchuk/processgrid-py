# Releases

How this repository is versioned and released, and the checks that keep a release honest.
Every check is a command of [`check.sh`](check.sh), run from the repository root; the logic is in [`releasing.py`](releasing.py) (Python 3.11 or later, standard library only).

## Who releases

**A release is started only by a maintainer pushing a version tag, and published only after a maintainer approves it.**
The [release workflow](../.github/workflows/release.yml) has no other trigger: no schedule, no manual dispatch, no event an automated agent or bot could cause.
It refuses a tag pushed by a bot account and a tag whose commit is not on `main`.
The tag builds and checks the release; signing and publishing run in a separate job in the `release` environment, which waits until one of the environment's required reviewers approves the run in GitHub.
That job first reads the environment's protection (`release/check.sh approval`) and fails, before signing anything, unless the environment requires a reviewer and accepts only release tags: its deployments are limited to **selected branches and tags** (not to protected branches, not to none), and the only rule there is the tag rule `v*` (no branch rule, no other pattern). The check reads the environment and the list of its deployment rules from the GitHub REST API.
Never automate the tag push or the approval.

### Repository settings a release needs

Publishing stays disabled until these are in place; check them before the first release and whenever maintainers change.

| Setting | Where | Value |
| --- | --- | --- |
| Environment `release` | Settings, Environments | **Required reviewers**: the maintainers who may publish (a team or people, not a bot); **Prevent self-review** on, so that the person who pushed the tag is not the one who approves it, where there are two maintainers or more |
| Deployment branches and tags of `release` | the same environment | **Selected branches and tags**, with the one tag rule `v*` |
| Tag ruleset for `v*` | Settings, Rules, Rulesets | Target tags `v*`; restrict creations, updates and deletions to the maintainers (bypass list), so that nobody else can push or move a release tag |
| Trusted publisher on PyPI | pypi.org, the project's Settings, Publishing (for the first release, a pending publisher under the account's Publishing) | A GitHub publisher with the owner and name of this repository, the workflow `release.yml` and the environment `release`; no API token is stored anywhere |

Without the environment GitHub creates it on the first run with no protection; the approval check then fails the job, and nothing is published.

To release version `X.Y.Z`:

1. Set the version in the package metadata (`pyproject.toml` or `package.json`) to `X.Y.Z` and merge that change to `main`.
   Then wait for the scheduled nightly workflow to run green on that commit, `Benchmarks` included. A release tag goes only on a commit whose nightly passed: the nightly is the only run of the full mutation suite and of the benchmark comparison, and the benchmark job fails while `benchmarks/baseline.json` is empty, so the baseline is imported (`scripts/verify.sh benchmark --import-baseline`) and merged first.
2. Check locally: `release/check.sh version vX.Y.Z` after tagging, or `release/check.sh schemas` and `release/check.sh changelog` before.
3. Push an annotated tag: `git tag -a vX.Y.Z -m vX.Y.Z && git push origin vX.Y.Z`. A pre-release is `vX.Y.Z-rc.1`.

The workflow then builds and checks the release, waits for a maintainer's approval, and publishes:

| Step | Command |
| --- | --- |
| Lint the commits since the previous release | `release/check.sh commits vX.Y.Z` |
| Check the version against the metadata, the commits and the schemas | `release/check.sh version vX.Y.Z` |
| Compare the public API with the version before the tag, a pre-release included, and hold it to the final release before that (the engine's `scripts/verify.sh api --against <latest-tag>`) | `release/check.sh api vX.Y.Z` |
| Build the artefacts into `dist/` | `scripts/verify.sh build` |
| Add the SBOM to `dist/` | `security/check.sh sbom dist/sbom.cdx.json` |
| Write the release notes | `release/check.sh changelog "" vX.Y.Z` |
| Wait for a required reviewer of the `release` environment to approve, then confirm the environment's protection | GitHub, then `release/check.sh approval release` |
| Sign every artefact with Sigstore, keyless; a `<file>.sigstore.json` bundle beside each | `release/check.sh sign <dir>` |
| Attach SLSA build provenance as a GitHub artifact attestation | `actions/attest-build-provenance` |
| Upload the wheel and the source distribution, exactly those that were checked and signed, to PyPI by trusted publishing | `pypa/gh-action-pypi-publish` |
| Create the GitHub release with the artefacts, bundles and notes | `release/check.sh publish vX.Y.Z <dir> <notes>` |

A user verifies an artefact with `cosign verify-blob --bundle <file>.sigstore.json --certificate-identity-regexp '<repository URL>/.github/workflows/release.yml@.*' --certificate-oidc-issuer https://token.actions.githubusercontent.com <file>`, or its provenance with `gh attestation verify <file> --repo <owner>/<repository>`.
Only the wheel and the source distribution go to PyPI; the Sigstore bundles, the SBOM and the notes are on the GitHub release. The upload comes before the GitHub release, so that a refused upload, such as one from a publisher PyPI does not trust, leaves no release behind and the job can be run again. PyPI accepts the upload only from this repository's `release.yml` running in the `release` environment, so it too waits for a maintainer's approval.

## Conventional commits

Every commit message is a [Conventional Commit](https://www.conventionalcommits.org/): `<type>(<scope>)!: <subject>`, scope and `!` optional, at most 72 characters (`COMMIT_SUBJECT_MAX` changes it), no trailing period.
Types: `feat`, `fix`, `docs`, `test`, `refactor`, `perf`, `build`, `ci`, `chore`, `style`, `revert`.
A breaking change is marked by `!` or by a `BREAKING CHANGE:` footer.
`release/check.sh commits [<range>]` fails on any other message; the [commits workflow](../.github/workflows/commits.yml) runs it on every pull request and push to `main`.
Merge commits are not linted.

**Accepted subjects.** [`accepted-subjects.txt`](accepted-subjects.txt), when it exists, lists commits whose subjects are longer than the limit and were made before the limit was checked when a commit is made; the history is not rewritten to shorten them. It holds one full commit hash per line, after a header of `#` lines that says why. `release/check.sh commits` exempts exactly the listed commits from the length rule, and from no other rule: a listed subject with another fault still fails. It prints how many subjects of the range it accepted and how many the file lists, and it fails, before linting anything, when the file lists no commit or has a line that is not a full commit hash or a hash listed twice, and when a listed commit is stale: not in the history of the end of the range (`HEAD` by default), or with a subject no longer over the limit. A commit before the start of the range, such as one before the last release, stays listed; it is in the history, and is not counted. The file is never extended to let a new commit through: a new commit meets the limit, and without the file every subject must.

## Changelog

`release/check.sh changelog [<from>] [<to>]` prints the section of a release in Markdown, from the commits: breaking changes, features, fixes, performance and reverts.
Other types are not user-facing and are left out.
The release workflow uses it as the release notes; the commits workflow shows the next release's section in its summary.

## Version and schema compatibility

`release/check.sh version <tag>` fails unless the tag equals the version in the package metadata and the step from the previous release is at least as large as the change:

| Change since the previous release | Step needed |
| --- | --- |
| A commit marked breaking, or a breaking change to a published schema | major (minor before 1.0.0) |
| A `feat` commit, or an additive change to a published schema | minor |
| Anything else | patch |

Before 1.0.0 a breaking change needs a minor step, as Semantic Versioning allows for initial development.

**The previous release** of a tag is the highest release tag (pre-releases left out) in the tag's history other than the tag itself, even one on the same commit; `release/check.sh previous <tag>` prints it.
Versions are made in one line, on `main`: a tag that is not above every earlier version tag in its history, pre-releases included, fails every check that compares with it, rather than being treated as a first release. Tags are ordered as PEP 440 orders their versions: `v1.0.0-alpha.2` before `v1.0.0-alpha.10`, `alpha` before `beta` before `rc`, and a release after each of its pre-releases; an earlier tag whose pre-release label has no PEP 440 form cannot be ordered and fails the check.
**The latest version** before a tag is the highest version tag in the tag's history other than the tag itself, pre-releases included; `release/check.sh latest <tag>` prints it. It is the baseline of the engine's public-API check in the release workflow, `release/check.sh api <tag>`, which runs `scripts/verify.sh api --against <latest-tag>`: the engine reports the changes since that version and holds the version being published to the API of the latest final release in its history, which its users already have, unless the version may break it. A pre-release in between never waives that API, and with only pre-releases before it the changes are still compared and reported. A tag on the current commit is never its own baseline, and the engine's check without `--against` chooses the same baseline before the tag is made.

**Published schemas** are the JSON Schemas the engine publishes for others to rely on.
An engine keeps them in `schemas/` at the repository root, as `*.schema.json` files, at the path they are published under.
A schema is identified by that path: moving it is removing one schema and adding another.

A change is **breaking** when a document valid under the old schema can be invalid under the new one: a schema removed, a property newly required, a type narrowed, an enum value removed, a bound tightened, `additionalProperties` closed, a `$ref`, `pattern`, `format`, `const`, conditional (`if`, `then`, `else`) or dependency keyword added or changed, a subschema replaced by one that accepts less.
It is **additive** when the new schema accepts more: a schema added, a requirement dropped, a type widened, an enum value added, a bound loosened, a constraint dropped.
Changes to annotations (`title`, `description`, `examples`, `default`, `deprecated`, ...) are patches.

A property added to `properties` is judged against what the object allowed under that name before: in an object that rejected other properties (`additionalProperties: false`) it is additive; in an open object, where any value was valid under that name, it is breaking unless its schema accepts every value (`{"label": 7}` was valid before a string property `label` was added).
A property removed from `properties` is judged the same way against what the object allows under that name now.
A name that a pattern of `patternProperties` may match, an identity keyword (`$schema`, `$id`, `$anchor`, ...) changed, and any keyword the check does not know are treated as breaking: the check does not guess.
`release/check.sh schemas [<base>]` lists the changes since a revision, the last release by default, with their level.
