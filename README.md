# processgrid — the Python engine of ProcessGrid

The Python implementation of the ProcessGrid specification (`processgrid-spec`). It reads typed, versioned process manifests, validates them before they run, and runs them through a pure interpreter, inside a Python program or the command `pg`.

Behaviour is defined by the specification and its conformance suite, never by this engine. Where the two disagree, the engine is wrong or the specification is changed; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Status

Alpha. The first release is an alpha: its API and its command line can still change between releases, and it runs processes only inside one program, in memory. What it does not do is listed under [limits](#limits).

## Install

Python 3.12 or 3.13 is required.

<!-- test: setup install -->
```sh
pip install --pre processgrid
```

`--pre` lets pip take an alpha. The command `pg` comes with the package.

## Quickstart

A package is a directory of manifests. Write two files, the package and a process that greets whoever its input names:

<!-- test: file hello/processgrid.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Package
metadata: {name: hello, version: 1.0.0}
spec: {}
```

<!-- test: file hello/processes/greet.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Process
metadata: {name: greet, version: 1.0.0}
spec:
  input: {type: object, properties: {name: {type: string}}, required: [name], additionalProperties: false}
  output: {type: string}
  start: done
  steps:
    done: {kind: end, output: "Hello, ${ input.name }!"}
```

Then run it inside a program, from the directory that holds `hello/`:

```python
from processgrid.sync import Engine

with Engine() as engine:
    engine.load("hello")
    run = engine.start("greet", {"name": "Ada"})
    print(engine.result(run))
```

<!-- test: output -->
```text
Hello, Ada!
```

`load` validates the package and refuses it, with its diagnostics, before anything of it runs. [docs/getting-started.md](docs/getting-started.md) goes on from here: a step that calls Python code, the engine with an event loop, and the command line.

## Validating manifests

`pg validate` checks manifests without running them, and names each problem with a stable code, the file and the JSON pointer of its place:

```sh
pg validate hello
```

<!-- test: output -->
```text
documents 2, errors 0, warnings 0, infos 0
```

It exits with `0` when no diagnostic is an error, `1` when one is, and `2` when a path cannot be read. `pg validate --json` writes the diagnostics as a JSON array in the format of the specification. Every command and option of `pg` is in [docs/cli.md](docs/cli.md).

## Conformance

The engine implements one release of the specification and is tested against the whole conformance suite of that release; nothing is skipped.

<!-- conformance -->
- Specification: `processgrid-spec` 0.2.0.
- Release archive: `sha256:594219249d27b6311f6f25c356ef6eb45582fa16f2c51511bc8e7e6e88e949aa`.
- Conformance suite: 1137 of 1137 cases pass (100 %).
<!-- /conformance -->

The figures are those of the conformance check, and a test runs the suite again and fails when they differ. What the suite tests and how to run it, and `processgrid.checking`, the verdicts of the engine in the formats of the conformance cases: [docs/conformance.md](docs/conformance.md).

## Limits

What this alpha runs:

- Embedded runs, inside one Python program, with a store in memory and a timer service in the same process.
- Skills whose implementation is `code` in Python (given with `@skill`, or with their source in the package) and `composite` skills. Skills of other runtimes, and wheels and remote skills, run only through a `SkillExecutor` that a program gives the engine.
- Prompt skills and agents, through the `ModelProvider` port. The only provider included is `processgrid.adapters.memory.ScriptedModels`, which replays recorded responses.
- Human steps, answered through the embedded API (`tasks`, `answer_task`, `claim_task`, `delegate_task`) or, in `pg run`, from a file of answers.

What it does not do:

- No durable store. Runs live in the memory of the program: a run ends with the program, and nothing is taken up again after a restart. There is no public API to resume a run.
- No triggers. Triggers are validated and never fire; a program starts each run.
- No adapter to a model vendor, and no routing between models. A program that calls a model implements `ModelProvider`.
- No isolation. The code of a skill runs in the program itself, and its effects are declared but not enforced.
- No evaluation. Eval suites and policies are validated; nothing runs them.
- What a skill or a model returns has at most 50,000 values: each string, number, boolean, `null`, array and object counts, wherever it appears. A larger result fails with `output-invalid`; an input, an answer or the data of a signal that is larger is refused. The event loop stands still while a result is checked, and this keeps it to about a second.
- A `pattern`, and the pattern of CEL's `matches`, is matched in one pass over the text, in time that grows linearly with the length of the text times the size of the pattern's program, never exponentially, whatever the counts of its repetitions. Besides the program, a match keeps at most one entry for each character of the text for each repetition of one class in the pattern (`a{0,1000000000}` keeps the positions of the text that it may still be counting from), so its memory grows with the length of the text times the size of the program as well. Whether a pattern is portable (`PGV004`) depends on the grammar of the portable subset alone, never on its size. The program that matches a pattern is compiled when the pattern is first matched, and this engine compiles at most 200,000 instructions (counted repetitions nested in one another multiply; a repetition of one class is one instruction): matching a pattern beyond that is an error of the engine, not of the manifest. In a CEL evaluation it is `PGX309` (a cost limit), with the limit as `expected`; a value checked against its type by the runtime stops the run with an error of the engine (`PatternTooLargeError`); static validation does not decide a value that would need such a match (`PGV110` and the values of extensions are not reported, and an assignability decision that needs it is `PGV022`).
- A secret `lab/api-key` is read from the environment variable `LAB_API_KEY`, unless the engine is given another `SecretStore`. Its value is replaced in everything that the engine records or reports: as it is, as Python and JSON quote it in a text, and as a URL quotes it. Other encodings of it, such as base64 or a hash, are not recognised: a skill must not return them.

## Documentation

| Document | What it is for |
|---|---|
| [docs/getting-started.md](docs/getting-started.md) | From an empty directory to a process that calls Python code |
| [docs/embedded.md](docs/embedded.md) | The embedded API: `Engine`, `processgrid.sync.Engine`, runs, people, models and secrets |
| [docs/skills.md](docs/skills.md) | Python functions as skills: `@skill` |
| [docs/cli.md](docs/cli.md) | Every command and option of `pg`, with its exit codes |
| [docs/conformance.md](docs/conformance.md) | What is tested, how to run it, and `processgrid.checking` |
| [docs/authoring/README.md](docs/authoring/README.md) | Writing manifests, for a person or an AI agent, with one valid example of every kind |
| [llms.txt](llms.txt) | An index of these documents for language models |

## The public API

The public API is what these modules export in `__all__`: `processgrid`, `processgrid.sync`, `processgrid.checking`, `processgrid.ports` and `processgrid.adapters.memory`. Everything else is internal and may change in any release: `processgrid.core`, `processgrid.runtime`, `processgrid.authoring`, `processgrid.cli`, `processgrid.engine` (whose names `processgrid` exports) and the modules below the public ones. `tests/unit/test_public_api.py` records the public names, and the `api` check compares the public API with the previous release.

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
| `processgrid.ports` | The protocols through which the runtime reaches stores, timers, models, skills, secrets and telemetry |
| `processgrid.adapters` | Implementations of the ports, so far in memory: a store, timers, recorded models and skills |
| `processgrid.runtime` | The embedded runtime: executes runs in-process through the ports |
| `processgrid.authoring` | Authoring in Python: the `@skill` decorator and type derivation |
| `processgrid.engine`, `processgrid.sync` | The embedded engine as a program uses it, with and without an event loop |
| `processgrid.checking` | Validation and expressions on data, in the formats of the conformance cases |
| `processgrid.cli` | The command line: `pg validate`, `pg run` and `pg version` |

How the layers fit together and which may import which: [docs/architecture.md](docs/architecture.md). The rules every change follows: [docs/conventions.md](docs/conventions.md).

## Repository layout

| Path | Content |
|---|---|
| `src/processgrid/` | The package |
| `docs/` | The user documents, the authoring guide, the architecture and the conventions |
| `examples/` | Programs that run a process, held by the tests |
| `tests/unit/` | Unit tests; the coverage gate applies to them |
| `tests/property/` | Property-based tests (Hypothesis) |
| `tests/docs/` | Tests that run every code block of the user documents |
| `tests/scripts/` | Tests of the gate scripts in `scripts/` |
| `tests/benchmarks/` | Benchmarks (pytest-benchmark) |
| `benchmarks/baseline.json` | The stored benchmark baseline |
| `scripts/verify.sh` | Every quality check, one named argument each |
| `conformance/`, `release/`, `security/` | The shared controls: conformance, release and security; see [docs/quality-controls.md](docs/quality-controls.md) |

## Development

[uv](https://docs.astral.sh/uv/) is required. The supported Python versions are 3.12 and 3.13. The default interpreter, named in `.python-version`, is 3.12; the gates that measure (coverage, mutation, benchmarks) run on it alone, and the `compatibility` check runs the tests on the other supported versions. Every tool runs from the locked environment (`uv.lock`).

In a clone:

<!-- test: setup clone -->
```sh
uv sync --locked
```

Then `scripts/verify.sh` runs every check, in order, `scripts/verify.sh --list` prints the names of the checks, and the name of one runs that check alone:

```text
scripts/verify.sh <check> [<arguments>]
```

Each check ends with one verdict line, `<check>: PASS` or `<check>: FAIL`, and exits non-zero on failure.

## Checks

| Check | Tool | Gate |
|---|---|---|
| `format` | ruff format | no file to reformat |
| `lint` | ruff | zero findings; `Any` in an annotation is a finding |
| `types` | pyright and mypy, both strict | zero errors; explicit `Any` is an error |
| `architecture` | import-linter | the import rules of [docs/architecture.md](docs/architecture.md#dependency-direction): the core imports nothing else of the package and nothing that reaches outside the process; ports import only the core; adapters and the runtime never import the command line |
| `tests` | pytest with coverage | line coverage at least 90 % and branch coverage at least 90 %, of each part on its own: the core, the command line, the runtime, the adapters, the ports, authoring, and the engine with and without an event loop |
| `compatibility` | pytest | the unit, property and gate-script tests pass on the interpreter `UV_PYTHON` names (default: `.python-version`), and fail when that interpreter is not the one running; no gate that measures |
| `property` | Hypothesis | every property holds on at least 2,000 examples (`HYPOTHESIS_PROFILE`, default `verify`; derandomized on CI) |
| `conformance` | the conformance runner | every case of the whole suite passes: of the pinned release, fetched (from `PROCESSGRID_SPEC_ARCHIVE` when it is set), or, as `conformance <spec-dir> <result-file>`, of the specification unpacked in `<spec-dir>` and the version pinned, with the result written to `<result-file>`; a case of `conformance/passing.txt` that the suite does not have fails it; see [conformance/README.md](conformance/README.md) |
| `api` | griffe | no breaking change of the public API without a major version bump |
| `build` | uv build | wheel and source distribution written to `dist/`; the wheel installs, with the run-time dependencies of `uv.lock` at their locked versions and hashes, into a new environment and imports as `processgrid` from there, outside the source tree |
| `mutation` | mutmut, on the core only, in shards | each shard scored on its own: at least `mutation-min-score` (100 %: every mutant that is not skipped killed); a timeout fails; without an argument the modules changed against the default branch, or every shard when none changed; `--changed` the changed modules alone, `--shard` or `--all` more |
| `benchmark` | pytest-benchmark | no benchmark more than 5 % slower than the baseline; a benchmark without a baseline yet is reported and passes, except under `--require-baseline` (the nightly run), where it fails, as does a baseline that names no benchmark; a baseline entry whose benchmark is gone fails |

The thresholds of `tests`, `mutation` and `benchmark` are in `[tool.quality-gates]` of `pyproject.toml`. Reports (coverage, mutation score, benchmark results) are written to `reports/`. CI runs `mutation` and `benchmark` nightly and the other checks on every change. A test marked `network` reaches the package index and is left out of `tests`; the build job of CI runs the one there is, `tests/scripts/test_verify_build.py`, which releases a first tag from a copy of the working tree with an empty uv cache (`uv run --locked pytest -m network tests/scripts/test_verify_build.py`).

### Public API

`api` compares the public API with the releases before it. The latest release is the highest release tag reachable from `HEAD` that is not on `HEAD` itself. A release tag is `v<major>.<minor>.<patch>` or a pre-release `v<major>.<minor>.<patch>-alpha.N`, `-beta.N` or `-rc.N` (the version `X.Y.ZaN`, `bN` or `rcN` in `pyproject.toml`); a pre-release sorts before its release. A tag on the commit being checked names the candidate, never its baseline, so a commit gets the same verdict before and after it is tagged. To name the latest release explicitly, as the release workflow does (`release/check.sh api <tag>` names the highest version tag before the tag being released):

```text
scripts/verify.sh api --against <tag>
```

The named tag must be a release tag, a pre-release included, on an ancestor of `HEAD`, other than `HEAD`. Before the first release there is no release to compare with, nothing is compared and the check passes: the first release defines the API. That is decided only from a successful listing of the tags with no release tag in it, and a failure of git to read `HEAD` or to list the tags fails the check with git's error. The breaking changes since the latest release are always reported. When the latest release is a final release, a breaking change passes only when the version in `pyproject.toml` bumps the major part over that release's, or, below 1.0.0, its minor part. When it is a pre-release, which promises no API, the changes since it do not fail the check by themselves; the same rule is then enforced against the latest final release in its history, so a pre-release never waives the API that a final release promised: after `v1.0.0` and `v1.0.1-rc.1`, a break of the API of `v1.0.0` fails in `1.0.1` and passes in `2.0.0a1`. With only pre-releases before it, no API is promised and any change passes. The check needs the tags, so CI checks out the full history. `tests/unit/test_public_api.py` lists the public names, and fails when one of them lacks a docstring or a type annotation.

### Benchmarks

The benchmark gate is built to hold on a shared, noisy machine:

- each benchmark is measured over many rounds, and the gate uses the fastest round, because noise only ever adds time;
- each time is divided by the time of a calibration loop that uses no project code, measured in the same attempt, so a faster or slower machine does not move the result; times of different attempts are never combined;
- a measurement that looks slower is repeated (up to three attempts, `BENCHMARK_ATTEMPTS`), and a benchmark fails only when its ratio is over the threshold in every attempt: a genuine slowdown fails every attempt.

The baseline is never measured on a local machine: it is imported from the results of a hosted nightly run, measured on the machine the gate runs on in CI. To refresh it after an intended change of performance:

1. Run the nightly workflow on the branch with the change (`gh workflow run nightly.yml --ref <branch>`), or pick a scheduled run of the commit. The run uploads its results as the `benchmark-results` artefact even when the gate fails against the old baseline.
2. Download the artefact of that run: `gh run download <run-id> --name benchmark-results --dir <dir>`.
3. Import it, naming the run:

   ```text
   scripts/verify.sh benchmark --import-baseline <run-id> <dir>/benchmark-*.json
   ```

   The import measures nothing. It writes the lowest ratio of each benchmark over the files and records the run id and the file names as the baseline's `source`. It fails, writing nothing, without a run id, without a file, on a file that is missing, empty or not a benchmark result, and on results that hold only the calibration.
4. Commit `benchmarks/baseline.json` with the change that explains it.

A benchmark that the baseline does not name yet (a new one, or every one before the first import) is measured and reported as "no baseline yet", each on its own line, and their count is a line of its own; a baseline that names no benchmark at all is reported on a line that says nothing is compared. Locally that does not fail: the benchmark gets its baseline from the next import. The nightly run passes `--require-baseline` (`scripts/verify.sh benchmark --require-baseline`), under which an empty baseline, or a benchmark it does not name, fails the check without measuring again; the results are uploaded as the `benchmark-results` artefact before the job ends, so the nightly stays red, with the results to import, until the maintainer imports a baseline from them. A benchmark that the baseline names and that is no longer measured fails the check until it is removed from the baseline, with the change that removes the benchmark. The benchmarks measure the evaluation of a checked expression, a decision of assignability, the canonical JSON of a document, decisions of the interpreter (on a short and a long history, and over the items of a large `map`) and the static validation of the specification's worked example (its two packages, read from the archive that `PROCESSGRID_SPEC_ARCHIVE` names, without which the benchmark fails), each against the calibration loop. Only a positive finite number is a measurement: a time, a ratio or a baseline entry that is zero, negative, not a number or infinite fails the check, naming the benchmark, when it is measured, imported and compared.

### Mutation testing

`mutation` mutates the core, runs the unit and property tests against every mutant (`MUTATION_WORKERS`, default 2, in parallel; the properties on the same examples in every run) and scores each shard of the core on its own. A shard is a sub-package of `processgrid.core` that holds code (`canonical`, `cel`, `diagnostics`, `digests`, `documents`, `interpreter`, `model`, `schema`, `validator`), or `core` for the modules directly in `processgrid.core`; `scripts/mutation_gate.py shards` lists them.

```text
scripts/verify.sh mutation [--changed | --all | --shard <name>...]
```

Without an argument it mutates the modules of the core changed against the default branch, or every shard; `--changed` mutates the changed modules alone, `--shard <name>` one shard (repeat it for more, as in `--shard cel`) and `--all` every shard.

Without an argument, the modules mutated are those that differ between the merge base of the default branch and the working tree: committed, staged, unstaged or new. The default branch is the one the remote names, else `main`; `MUTATION_BASE` names another. When no module of the core changed (at the tip of the default branch, or after a change to the documents alone), it mutates every shard instead and says so, so that `scripts/verify.sh` without an argument, which runs `mutation` without one, verifies any checkout and never passes having mutated nothing. `--changed` mutates the changed modules alone and fails, naming `--shard` and `--all`, when none changed. The nightly workflow runs one job per shard, each with `--shard`.

Before scoring, the results are reconciled with the inventory of the mutants generated for the run (the `.meta` files mutmut writes under `mutants/`): a selected module whose mutants lack a result, a module without an inventory, and a result for a mutant that was not generated each fail the check, naming the module and the count missing; a module in which no mutant was generated is reported as such and recorded under its shard. Each shard prints its score, the killed mutants over those that were not skipped, and the number of `# pragma: no mutate` exclusions in its modules; the scores are written to `reports/mutation-score.json`. Only a killed mutant counts as caught: a surviving mutant, a mutant that timed out, one that was not checked and one no test covers each fail its shard, whatever the score. A surviving mutant shows a behaviour of the core that no test pins down: add the test. If the mutant is equivalent (no test can tell it from the original), exclude it at its line with `# pragma: no mutate` and a comment that says why, after the pragma or on the line before it; a pragma without one fails its shard. The threshold stays at 100 %.
