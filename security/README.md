# Security controls

Every control runs locally with one command from the repository root, and in CI through [`.github/workflows/security.yml`](../.github/workflows/security.yml) (the forbidden-terms check through [`.github/workflows/forbidden-terms.yml`](../.github/workflows/forbidden-terms.yml)), which calls the same command.
The threshold is the same for all of them: no high finding that is not accepted.

| Control | Command | Tool (pinned in [`check.sh`](check.sh)) | What counts as high |
| --- | --- | --- | --- |
| Accepted findings | `security/check.sh accepted` | — | An expired or unreadable line in [`accepted-findings.txt`](accepted-findings.txt) |
| Static analysis | `security/check.sh sast` | Semgrep, public registry rule packs for the repository's language | A result of severity `ERROR` (or `HIGH`, `CRITICAL`) |
| Dependency audit | `security/check.sh deps` | OSV-Scanner, on `uv.lock` or `pnpm-lock.yaml` | A vulnerability with a CVSS score of 7.0 or more, or with no score |
| Secret scan | `security/check.sh secrets` | Gitleaks, every commit reachable from any ref | Every secret found |
| SBOM | `security/check.sh sbom [out-file]` | Syft, CycloneDX JSON of the lockfile, default `dist/sbom.cdx.json` | An SBOM that cannot be written or lists no component |
| Forbidden terms | `security/check.sh forbidden-terms [<repository>]` | [`findings.py`](findings.py) | Any term found |

`security/check.sh` with no argument runs them all and fails if any fails.

A clean verdict needs evidence that the scan completed: a scanner that exits with an error status fails its control whatever it wrote, and a report that is truncated or not in the format of the pinned tool version (a missing `results` array, a finding without its rule, path or fingerprint) fails it too.
Only an explicitly empty result (`"results": []`, or `[]` from Gitleaks) is clean.
It needs bash, git, curl, Python 3.11 or later and uv; no account or token.
Semgrep runs through `uvx` at an exact version; OSV-Scanner, Gitleaks and Syft are release binaries that the script downloads once into `$SECURITY_TOOLS_DIR` (default `~/.cache/security-tools`) and checks against a SHA-256 written in the script before every run.
To upgrade a tool, change its version and its checksums together, taking the checksums from the release's checksum file.

## Recording an accepted finding

A failing control prints every finding with a `finding id`.
To accept one, add a line to [`accepted-findings.txt`](accepted-findings.txt):

```text
<control>  <finding-id>  <expires YYYY-MM-DD>  <reason>
```

| Control | Form of the finding id |
| --- | --- |
| `sast` | `<rule-id>:<path>` |
| `deps` | the advisory id, or any of its aliases (`GHSA-…`, `PYSEC-…`, `CVE-…`) |
| `secrets` | the Gitleaks fingerprint `<commit>:<path>:<rule>:<line>` |
| `forbidden-terms` | `<term-digest>@<place>`, where the place is an object, a path name, a ref or a working-tree file |
| `sbom` | none: the SBOM has no findings to accept |

The reason says why the finding is not a risk here, or what is being done about it.
The expiry is the last day the acceptance holds: from the next day every control fails until the line is removed or renewed with a fresh reason.
An acceptance is reviewed like code; keep it short-lived, and prefer fixing the finding.
A leaked secret is revoked first; an acceptance only stops a revoked secret that remains in published history from failing the scan.

## Forbidden terms

The forbidden-terms check searches the working tree (each file's contents and its path name), the content of every object reachable from any ref (files in every version, commit messages and authors, tag messages), every path name of every reachable commit (each name, even when its contents also exist under another name), and every ref name for a list of terms.
The list is never in the repository: it is read from the environment variable `FORBIDDEN_TERMS`, one Python regular expression per line, blank lines and lines starting with `#` ignored.
In CI it comes from the repository secret of the same name.

- With the variable empty or unset the check fails in CI (`CI=true`), so a missing secret is noticed, and is skipped locally with a message.
- A finding names the term by its position and a digest of it, never by its text. In CI, where logs are public, a ref name, path or file name is shown only as a digest too, since it may be what the term matched; locally it is shown in full.
- Nothing else in CI output names them either: `security/check.sh fetch-refs` withholds what `git fetch` prints, in success and in failure; a failing git command is reported without its error output; an invalid line of `FORBIDDEN_TERMS` is reported by its number and the position of the error, never by its text.
- Finding ids never contain a name, so recording an acceptance cannot itself add a term to the repository.
- To run it locally, export the list into `FORBIDDEN_TERMS` from wherever the maintainers keep it.

### Trust boundary

The terms are a secret, so the code that receives them must be code the maintainers have reviewed.
The [forbidden-terms workflow](../.github/workflows/forbidden-terms.yml) therefore never gives the secret to the change it checks:

- It runs on `pull_request_target`, so the workflow and the scanner (`security/check.sh` and `findings.py`) come from the base branch. On a push to `main` and on the weekly schedule they come from `main`, which is reviewed.
- The change is checked out beside the scanner, in its own directory, as data: `security/check.sh forbidden-terms <candidate>` searches it with the trusted scanner, reading its files and its git history, and runs nothing from it. Its `security/accepted-findings.txt` is read as data too, so an acceptance is reviewed with the change that needs it.
- The candidate's history, branches and tags are fetched by `security/check.sh fetch-refs`, with the job's read-only token passed on the command line and never written into the checkout.
- A pull request from a fork runs in the `external-contributions` environment. Its required reviewers (the maintainers) approve the run after looking at the change, so nobody outside the project can use the check to probe the terms one guess at a time. A pull request from a branch of the repository runs without that wait: its author can already read the repository's secrets.

Repository settings this needs: the `FORBIDDEN_TERMS` repository secret, and an environment `external-contributions` with the maintainers as required reviewers.
A run on `pull_request_target` belongs to the base branch's commit, so before making the job a required status check, confirm on a first pull request that GitHub reports it for the pull request; until then a maintainer checks its result before merging, and the run on the push to `main` checks the merged result again.
Never change the workflow to check out the candidate's scripts into the scanner's place, to run any of the candidate's code, or to use the `pull_request` trigger with the secret.
