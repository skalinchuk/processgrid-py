# processgrid — the Python engine of ProcessGrid

The Python implementation of the ProcessGrid specification (`processgrid-spec`). It reads typed, versioned process manifests, validates them before they run, and runs them through a pure interpreter. The engine is built as a pure core, which decides, and adapters, which connect it to files, stores, model providers and clocks.

Behaviour is defined by the specification and its conformance suite, never by this engine. Where the two disagree, the engine is wrong or the specification is changed; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Status

Pre-alpha. Nothing has been released and nothing is published to a package index. The package layout, the import rules and the quality checks are in place; the modules of the engine are still to be written. Until they are, the package holds a sample function (an Adler-32 checksum in the core and a file adapter that uses it) that keeps every check exercised.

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
| `processgrid.core.interpreter` | The interpreter: a pure function from a run's state and an event to the next decisions |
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
| `tests` | pytest with coverage | line coverage of the core at least 90 %, and branch coverage at least 90 %, each on its own |
| `compatibility` | pytest | the unit, property and gate-script tests pass on the interpreter `UV_PYTHON` names (default: `.python-version`), and fail when that interpreter is not the one running; no gate that measures |
| `property` | Hypothesis | every property holds on at least 2,000 examples (`HYPOTHESIS_PROFILE`, default `verify`; derandomized on CI) |
| `api` | griffe | no breaking change of the public API without a major version bump |
| `build` | uv build | wheel and source distribution written to `dist/`; the wheel imports as `processgrid` |
| `mutation` | mutmut, on the core only | score at least `mutation-min-score` (100 %: every mutant killed); a timeout fails |
| `benchmark` | pytest-benchmark | no benchmark more than 5 % slower than the baseline |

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

### Mutation testing

`mutation` mutates the core, runs the unit and property tests against every mutant (`MUTATION_WORKERS`, default 2, in parallel) and writes the score to `reports/mutation-score.json`. Only a killed mutant counts as caught: a surviving mutant, a mutant that timed out and a mutant no test covers each fail the check, whatever the score. A surviving mutant shows a behaviour of the core that no test pins down: add the test. If the mutant is equivalent (no test can tell it from the original), exclude it at its line with `# pragma: no mutate` and a comment that says why; the threshold stays at 100 %.

## Shared controls

Security, release, API-schema and conformance controls are common to every engine of ProcessGrid: see [docs/quality-controls.md](docs/quality-controls.md).

## Contributing, conduct and security

- How to contribute, the commit style and the sign-off: [CONTRIBUTING.md](CONTRIBUTING.md).
- Everyone who takes part follows the [Code of Conduct](CODE_OF_CONDUCT.md).
- Report a security problem privately, as described in [SECURITY.md](SECURITY.md), not in a public issue.
- Coding agents: [AGENTS.md](AGENTS.md).

## Licence

Apache License 2.0: see [LICENSE](LICENSE) and [NOTICE](NOTICE).
