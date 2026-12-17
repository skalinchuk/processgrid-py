# processgrid — the Python engine of ProcessGrid

The Python implementation of the ProcessGrid specification (`processgrid-spec`). It reads typed, versioned process manifests, validates them before they run, and runs them through a pure interpreter. The engine is built as a pure core, which decides, and adapters, which connect it to files, stores, model providers and clocks.

Behaviour is defined by the specification and its conformance suite, never by this engine. Where the two disagree, the engine is wrong or the specification is changed; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Status

Pre-alpha. Nothing has been released and nothing is published to a package index. The package layout, the import rules and the quality checks are in place. The core reads manifest documents, writes canonical JSON, validates manifests against the schemas of the specification and the rules of its type profile, decides the assignability of types, and type-checks and evaluates expressions; its interpreter has the rules that every step shares and the `end` step. The other kinds of step, the runtime and the adapters are still to be written.

## Package layout

| Package | Content |
|---|---|
| `processgrid.core` | The pure core: no I/O, clock, randomness, processes, threads or event loop |
| `processgrid.core.documents` | Reading manifest documents: YAML 1.2 core schema and JSON, exact numbers, source positions |
| `processgrid.core.diagnostics` | Diagnostics: stable codes, severities and locations, as the specification defines them |
| `processgrid.core.canonical` | Canonical JSON (RFC 8785) of documents and values |
| `processgrid.core.digests` | Digests of manifests, files and packages, as the specification defines them |
| `processgrid.core.model` | Typed models of the manifest kinds |
| `processgrid.core.schema` | The type profile: schema validation, normalisation and assignability |
| `processgrid.core.cel` | The expression language: parser, type checker and evaluator of the restricted CEL profile |
| `processgrid.core.validator` | Static validation: every rule of the specification's static catalogue |
| `processgrid.core.interpreter` | The interpreter: a pure function from the pinned manifests and the history of a run to the next commands |
| `processgrid.ports` | The protocols through which the runtime reaches stores, model providers and clocks |
| `processgrid.adapters` | Implementations of the ports: files, networks and other infrastructure |
| `processgrid.runtime` | The embedded runtime: executes runs in-process through the ports |
| `processgrid.authoring` | Authoring in Python: the `@skill` decorator and type derivation |
| `processgrid.cli` | The command line: `pg validate` and `pg run` |

How the layers fit together and which may import which: [docs/architecture.md](docs/architecture.md). The rules every change follows: [docs/conventions.md](docs/conventions.md).

## Repository layout

| Path | Content |
|---|---|
| `src/processgrid/` | The package |
| `tests/unit/` | Unit tests; the coverage gate applies to them |
| `tests/property/` | Property-based tests (Hypothesis) |
| `tests/scripts/` | Tests of the gate scripts in `scripts/` |
| `tests/benchmarks/` | Benchmarks (pytest-benchmark) |
| `benchmarks/baseline.json` | The stored benchmark baseline |
| `scripts/verify.sh` | Every quality check, one named argument each |
| `conformance/`, `release/`, `security/` | The shared controls: conformance, release and security; see [docs/quality-controls.md](docs/quality-controls.md) |

## Development

[uv](https://docs.astral.sh/uv/) is required. The supported Python versions are 3.12 and 3.13. The default interpreter, named in `.python-version`, is 3.12; the gates that measure (coverage, mutation, benchmarks) run on it alone, and the `compatibility` check runs the tests on the other supported versions. Every tool runs from the locked environment (`uv.lock`).

```sh
uv sync --locked
scripts/verify.sh            # every check, in order
scripts/verify.sh <check>    # one check
scripts/verify.sh --list     # the names of the checks
```

Each check ends with one verdict line, `<check>: PASS` or `<check>: FAIL`, and exits non-zero on failure.

## Checks

| Check | Tool | Gate |
|---|---|---|
| `format` | ruff format | no file to reformat |
| `lint` | ruff | zero findings; `Any` in an annotation is a finding |
| `types` | pyright and mypy, both strict | zero errors; explicit `Any` is an error |
| `architecture` | import-linter | the import rules of [docs/architecture.md](docs/architecture.md#dependency-direction): the core imports nothing else of the package and nothing that reaches outside the process; ports import only the core; adapters and the runtime never import the command line |
| `tests` | pytest with coverage | line coverage at least 90 % and branch coverage at least 90 %, of the core and of the command line, each on its own |
| `compatibility` | pytest | the unit, property and gate-script tests pass on the interpreter `UV_PYTHON` names (default: `.python-version`), and fail when that interpreter is not the one running; no gate that measures |
| `property` | Hypothesis | every property holds on at least 2,000 examples (`HYPOTHESIS_PROFILE`, default `verify`; derandomized on CI) |
| `api` | griffe | no breaking change of the public API without a major version bump |
| `build` | uv build | wheel and source distribution written to `dist/`; the wheel imports as `processgrid` |
| `mutation` | mutmut, on the core only, in shards | each shard scored on its own: at least `mutation-min-score` (100 %: every mutant that is not skipped killed); a timeout fails; without an argument the modules changed against the default branch, or every shard when none changed; `--changed` the changed modules alone, `--shard` or `--all` more |
| `benchmark` | pytest-benchmark | no benchmark more than 5 % slower than the baseline; a benchmark without a baseline yet is reported and passes, except under `--require-baseline` (the nightly run), where it fails, as does a baseline that names no benchmark; a baseline entry whose benchmark is gone fails |

The thresholds of `tests`, `mutation` and `benchmark` are in `[tool.quality-gates]` of `pyproject.toml`. Reports (coverage, mutation score, benchmark results) are written to `reports/`. CI runs `mutation` and `benchmark` nightly and the other checks on every change.

### Public API

The public API is what `processgrid` exports. `api` compares it with the previous release: the highest `v<major>.<minor>.<patch>` tag reachable from `HEAD` that is not on `HEAD` itself. A tag on the commit being checked names the candidate, never its baseline, so a commit gets the same verdict before and after it is tagged. To name the previous release explicitly, as the release workflow does:

```sh
scripts/verify.sh api --against v1.2.0
```

The named tag must be a release tag on an ancestor of `HEAD`, other than `HEAD`. Before the first release there is no previous release, nothing is compared and the check passes; that is decided only from a successful listing of the tags with no release tag in it, and a failure of git to read `HEAD` or to list the tags fails the check with git's error. A breaking change passes only when the version in `pyproject.toml` bumps the major part over the release's; below 1.0.0 a minor bump counts as major. The check needs the tags, so CI checks out the full history.

### Benchmarks

The benchmark gate is built to hold on a shared, noisy machine:

- each benchmark is measured over many rounds, and the gate uses the fastest round, because noise only ever adds time;
- each time is divided by the time of a calibration loop that uses no project code, measured in the same attempt, so a faster or slower machine does not move the result; times of different attempts are never combined;
- a measurement that looks slower is repeated (up to three attempts, `BENCHMARK_ATTEMPTS`), and a benchmark fails only when its ratio is over the threshold in every attempt: a genuine slowdown fails every attempt.

The baseline is never measured on a local machine: it is imported from the results of a hosted nightly run, measured on the machine the gate runs on in CI. To refresh it after an intended change of performance:

1. Run the nightly workflow on the branch with the change (`gh workflow run nightly.yml --ref <branch>`), or pick a scheduled run of the commit. The run uploads its results as the `benchmark-results` artefact even when the gate fails against the old baseline.
2. Download the artefact of that run: `gh run download <run-id> --name benchmark-results --dir <dir>`.
3. Import it, naming the run:

   ```sh
   scripts/verify.sh benchmark --import-baseline <run-id> <dir>/benchmark-*.json
   ```

   The import measures nothing. It writes the lowest ratio of each benchmark over the files and records the run id and the file names as the baseline's `source`. It fails, writing nothing, without a run id, without a file, on a file that is missing, empty or not a benchmark result, and on results that hold only the calibration.
4. Commit `benchmarks/baseline.json` with the change that explains it.

A benchmark that the baseline does not name yet (a new one, or every one before the first import) is measured and reported as "no baseline yet", each on its own line, and their count is a line of its own; a baseline that names no benchmark at all is reported on a line that says nothing is compared. Locally that does not fail: the benchmark gets its baseline from the next import. The nightly run passes `--require-baseline` (`scripts/verify.sh benchmark --require-baseline`), under which an empty baseline, or a benchmark it does not name, fails the check without measuring again; the results are uploaded as the `benchmark-results` artefact before the job ends, so the nightly stays red, with the results to import, until the maintainer imports a baseline from them. A benchmark that the baseline names and that is no longer measured fails the check until it is removed from the baseline, with the change that removes the benchmark. The benchmarks measure the evaluation of a checked expression, a decision of assignability, the canonical JSON of a document and the static validation of the specification's worked example (its two packages, read from the archive that `PROCESSGRID_SPEC_ARCHIVE` names, without which the benchmark fails), each against the calibration loop. Only a positive finite number is a measurement: a time, a ratio or a baseline entry that is zero, negative, not a number or infinite fails the check, naming the benchmark, when it is measured, imported and compared.

### Mutation testing

`mutation` mutates the core, runs the unit and property tests against every mutant (`MUTATION_WORKERS`, default 2, in parallel) and scores each shard of the core on its own. A shard is a sub-package of `processgrid.core` that holds code (`canonical`, `cel`, `diagnostics`, `digests`, `documents`, `model`, `schema`), or `core` for the modules directly in `processgrid.core`; `scripts/mutation_gate.py shards` lists them.

```sh
scripts/verify.sh mutation                     # the modules of the core changed against the default branch, or every shard
scripts/verify.sh mutation --changed           # the changed modules alone
scripts/verify.sh mutation --shard cel         # one shard (repeat --shard for more)
scripts/verify.sh mutation --all               # every shard
```

Without an argument, the modules mutated are those that differ between the merge base of the default branch and the working tree: committed, staged, unstaged or new. The default branch is the one the remote names, else `main`; `MUTATION_BASE` names another. When no module of the core changed (at the tip of the default branch, or after a change to the documents alone), it mutates every shard instead and says so, so that `scripts/verify.sh` without an argument, which runs `mutation` without one, verifies any checkout and never passes having mutated nothing. `--changed` mutates the changed modules alone and fails, naming `--shard` and `--all`, when none changed. The nightly workflow runs one job per shard, each with `--shard`.

Before scoring, the results are reconciled with the inventory of the mutants generated for the run (the `.meta` files mutmut writes under `mutants/`): a selected module whose mutants lack a result, a module without an inventory, and a result for a mutant that was not generated each fail the check, naming the module and the count missing; a module in which no mutant was generated is reported as such and recorded under its shard. Each shard prints its score, the killed mutants over those that were not skipped, and the number of `# pragma: no mutate` exclusions in its modules; the scores are written to `reports/mutation-score.json`. Only a killed mutant counts as caught: a surviving mutant, a mutant that timed out, one that was not checked and one no test covers each fail its shard, whatever the score. A surviving mutant shows a behaviour of the core that no test pins down: add the test. If the mutant is equivalent (no test can tell it from the original), exclude it at its line with `# pragma: no mutate` and a comment that says why, after the pragma or on the line before it; a pragma without one fails its shard. The threshold stays at 100 %.
