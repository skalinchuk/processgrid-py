# Conventions

The rules every change to this repository follows, whoever writes it. Most are enforced by a check of `scripts/verify.sh`, named with the rule; the rest stand on review. A rule is changed by a change to this document, made on its own and explained, never by relaxing a check in passing.

## Typing

- The code is checked by pyright and by mypy, both in strict mode, over `src/`, `tests/`, `scripts/` and `examples/`. Each reports zero findings.
- No `Any`, no `typing.cast` and no `# type: ignore` without a comment on the same or the preceding line that says why it is needed and why it is safe. Explicit `Any` is an error of both checkers and a lint finding in annotations; an ignore that is no longer needed is an error.
- The package ships `py.typed`: its types are part of its public API.

Enforced by: `scripts/verify.sh types` and `scripts/verify.sh lint`.

## Formatting and lint

- Code is formatted by `ruff format`; no file is left to reformat.
- `ruff check` reports zero findings under the rule set in `pyproject.toml`. A rule is disabled for a line only with `# noqa: <code>` and a reason, and for a set of files only in `pyproject.toml`, with a comment that says why.

Enforced by: `scripts/verify.sh format` and `scripts/verify.sh lint`.

## Tests

- Every module of the core has unit tests, and those tests cover its negative and boundary cases: the inputs it rejects, the empty input, the smallest and largest values it accepts, and the first value past each limit.
- A test asserts behaviour that a reader of the specification or of the module's documentation can recognise. It never mocks the thing under test, and it never asserts its own input (a value it has just put in, read back unchanged).
- Where a law can be stated (a round trip, an idempotence, an ordering, an agreement with a reference implementation), it is tested as a property with Hypothesis in `tests/property/`.
- A bug fix comes with a test that fails without the fix.

Enforced by: `scripts/verify.sh tests` and `scripts/verify.sh property` for the tests that exist; review for the tests that should.

## Coverage

The unit tests cover `processgrid.core` and `processgrid.cli` each to at least 90 % of its lines and at least 90 % of its branches. Each package and each figure is gated on its own: the command line never makes up for the core, nor covered branches for uncovered lines, nor the other way round. The thresholds are `coverage-min-lines` and `coverage-min-branches` in `[tool.quality-gates]` of `pyproject.toml`.

Enforced by: `scripts/verify.sh tests`.

## Mutation testing

The core is mutation-tested, and every mutant that is not skipped is killed: the score threshold is 100 %, and a surviving mutant, a mutant that times out and a mutant no test covers each fail the check. A surviving mutant shows behaviour that no test pins down; the answer is a test. A mutant that no test can tell from the original (an equivalent mutant) is excluded at its line with `# pragma: no mutate` and a comment that says why it is equivalent. The threshold is never lowered to let a mutant through.

The core is mutated in shards, one per sub-package and one for the modules directly in `processgrid.core`, and each shard is scored on its own and reports its count of pragmas. Before a change is proposed, `scripts/verify.sh mutation` mutates the modules of the core the change touches, and every shard when it touches none, so that the full verification of any checkout mutates something; `--changed` mutates the touched modules alone and fails when there are none, and `--shard <name>` and `--all` mutate more.

Enforced by: `scripts/verify.sh mutation`, nightly in CI, one job per shard; a pragma without a reason fails its shard.

## Errors

- Every error the engine reports about a manifest, a document or an input carries a stable code and a location a tool can act on: the file and the JSON pointer, and the source position where the document has one.
- Where the specification defines a diagnostic code for a condition, the engine reports that code, and the location the specification asks for. A code the engine adds for a condition the specification does not cover is stable too, and is never one of the specification's codes.
- A message is written for the person who must fix the manifest; it never replaces the code as the thing a tool matches on.
- An error inside the engine (a defect, not a fault of the input) is never reported as a diagnostic of the manifest.

Enforced by: review, and by the conformance suite once it runs.

## Dependencies

- Every dependency is pinned by `uv.lock`. A change that adds, removes or updates a dependency commits the updated `uv.lock` with it, and every check runs from the locked environment (`uv sync --locked`, `uv run --locked`).
- A new run-time dependency (one under `[project] dependencies`) is a deliberate choice: the change says why it is needed, why the standard library is not enough, and that its licence is compatible with the Apache License 2.0. The core in particular takes on a run-time dependency only when it is pure by the rules below.
- Development tools belong in the `dev` dependency group, never in the run-time dependencies.

Enforced by: the locked runs of `scripts/verify.sh`, the dependency audit of `security/check.sh deps`, and review.

## The purity of the core and the import rules

The core is a pure function of its inputs. The layers and why they are drawn as they are: [architecture.md](architecture.md).

- `processgrid.core` imports nothing else of the package: not `ports`, `adapters`, `runtime`, `authoring` or `cli`.
- `processgrid.core` imports nothing that reaches outside the process: not `asyncio`, `socket`, `subprocess`, `threading`, `time`, `random`, `os`, `pathlib` or `io`, nor any of their submodules. It does not call `datetime.now`, `datetime.utcnow`, `datetime.today`, `date.today`, `time.time` or any function of `random`, by whatever name they are reached: the purity test resolves the aliases of a module's imports (`import datetime as dt`, `from datetime import datetime as DateTime`) before it matches a call. The time and any randomness a decision needs come in as inputs.
- `processgrid.ports` imports only the core.
- `processgrid.adapters` and `processgrid.runtime` never import `processgrid.cli`.

Enforced by: `scripts/verify.sh architecture` (the import contracts in `pyproject.toml`) and `tests/unit/test_core_purity.py` (imports, and calls of the clock reached by any name).

## Checks that fail on nothing

A check that passes because it found nothing to check is worse than no check. So every check, gate, comparator or checker in this repository:

- prints what it counted (the files, cases, mutants, benchmarks or findings it looked at);
- fails on missing input, on empty input and on a count of zero, with a message that says so;
- has tests that seed one violation of each kind it checks and show the check fail, with output that names the cause.

Enforced by: the tests of the checks (`tests/scripts/`, and the tests in `conformance/`, `release/` and `security/`), and review of every new check.

## The specification

- The engine follows one pinned release of the ProcessGrid specification, recorded in [`conformance/spec-release.txt`](../conformance/spec-release.txt) with the SHA-256 of its archive. Moving to a new release is a change of its own.
- Behaviour is defined by the specification and its conformance suite. A conformance case the engine cannot pass because the specification is wrong is reported to the specification, not worked around here: no special case for one case, no skipped case, no behaviour that departs from the text.
- Data generated from the specification or vendored from it is never edited by hand. It is regenerated from the pinned release, or the specification is corrected.

Enforced by: the conformance check, once it runs (100 % of the pinned suite), and review.

## Commits

- Commits follow [Conventional Commits](https://www.conventionalcommits.org/en/v1.0.0/), as described in [CONTRIBUTING.md](../CONTRIBUTING.md#commit-style).
- Every commit carries a Developer Certificate of Origin sign-off (`Signed-off-by:`), as described in [CONTRIBUTING.md](../CONTRIBUTING.md#sign-off-the-developer-certificate-of-origin).
- One logical change per commit.

Enforced by: `release/check.sh commits` for the message format; review for the sign-off.

## Writing

Prose, in code comments and documents, uses British spelling. Markdown paragraphs are written on one line each, without hard wrapping. Relative links must resolve.

Enforced by: review.
