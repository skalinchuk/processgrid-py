# processgrid — the Python engine of ProcessGrid

The Python implementation of the ProcessGrid specification (`processgrid-spec`). It reads typed, versioned process manifests, validates them before they run, and runs them through a pure interpreter. The engine is built as a pure core, which decides, and adapters, which connect it to files, stores, model providers and clocks.

Behaviour is defined by the specification and its conformance suite, never by this engine. Where the two disagree, the engine is wrong or the specification is changed; see [CONTRIBUTING.md](CONTRIBUTING.md).

## Status

Pre-alpha. Nothing has been released and nothing is published to a package index. The engine reads and validates manifests, and runs every kind of step of a process inside a Python program or the command `pg`. What it does not do yet is listed under [limits](#limits).

## Running a process in a program

A package is a directory of manifests. This is the process of [`examples/quotes/package`](examples/quotes/package), which prices each sample of a request and gives a discount for three samples or more:

```yaml
apiVersion: processgrid/v1alpha1
kind: Process
metadata:
  name: quote
  version: 1.0.0
  description: Price every sample, and give a discount for three samples or more.
spec:
  input:
    type: object
    properties:
      samples:
        type: array
        items:
          type: object
          properties:
            id: {type: string}
            tests: {type: integer}
          required: [id, tests]
          additionalProperties: false
    required: [samples]
    additionalProperties: false
  output:
    type: object
    properties:
      prices:
        type: array
        items: {type: integer}
      discount: {type: boolean}
    required: [prices, discount]
    additionalProperties: false
  start: prices
  steps:
    prices:
      kind: map
      items: ${ input.samples }
      concurrency: 2
      body:
        start: price
        steps:
          price:
            kind: skill
            uses: price-sample@^1
            with: ${ item }
            next: priced
          priced:
            kind: end
            output: ${ steps.price.output }
      next: size
    size:
      kind: branch
      cases:
        - when: ${ size(input.samples) >= 3 }
          next: large
      default: small
    large:
      kind: end
      output:
        prices: ${ steps.prices.output }
        discount: true
    small:
      kind: end
      output:
        prices: ${ steps.prices.output }
        discount: false
```

The skill `price-sample` that it uses is a Python function. `@skill` derives the types of its input and output from the annotations, with Pydantic. The program loads the package with the skill, runs the process and prints `{'discount': False, 'prices': [75, 25]}`:

```python
"""Run the process ``quote`` with a skill written here."""

import asyncio
from pathlib import Path

from pydantic import BaseModel

from processgrid import Engine, skill


class Sample(BaseModel):
    id: str
    tests: int


@skill(effects=[])
def price_sample(sample: Sample) -> int:
    """Price the tests of one sample in euros."""
    return 25 * sample.tests


async def main() -> None:
    async with Engine() as engine:
        await engine.load(Path(__file__).parent / "package", skills=[price_sample])
        samples = [{"id": "S-1", "tests": 3}, {"id": "S-2", "tests": 1}]
        run = await engine.start("quote", {"samples": samples})
        print(await engine.result(run))


if __name__ == "__main__":
    asyncio.run(main())
```

`processgrid.sync.Engine` has the same methods for a program without an event loop ([`examples/quotes/quote_sync.py`](examples/quotes/quote_sync.py)); it also works in a thread where an event loop runs, which it blocks while it waits.

- `load` validates the package and refuses it with its diagnostics (`InvalidPackageError`) before anything of it runs. The packages that it depends on are read from the directories of their names beside it.
- `result` returns the output of the process, or raises `RunFailedError` with the typed error of the process. A number with a fraction is a `decimal.Decimal`.
- A human step waits until `answer_task` answers one of the `tasks`; an agent's call that needs an approval waits for `decide_approval`; `signal` sends a signal. What cannot be recorded, such as data that is not JSON, is raised to the caller, and the run goes on.
- A skill or a model that does not answer is called again with the same idempotency key, after 15 minutes and then after twice as long each time; `Engine(redeliver_after=...)` changes that. A skill that takes longer has to expect a second call.
- A model is called through a `ModelProvider` given to `Engine(models=...)`. `processgrid.adapters.memory.ScriptedModels` replays recorded responses.
- A secret `lab/api-key` is read from the environment variable `LAB_API_KEY`, unless the engine is given another `SecretStore`. Its value is replaced in everything that the engine records or reports: as it is, as Python and JSON quote it in a text, and as a URL quotes it. Other encodings of it, such as base64 or a hash, are not recognised: a skill must not return them.

## Running a process from the command line

```sh
pg validate packages/sample-reception packages/lab-records
pg run packages/sample-reception sample-request \
  --input tests/data/worked/urgent.input.json \
  --responses tests/data/worked/urgent.responses.yaml \
  --answers tests/data/worked/urgent.answers.yaml
```

`packages` is the directory `examples/packages` of the specification release. `pg run` never calls a model or waits for a person: `--responses` holds what models answered and what skills written for another runtime returned, and `--answers` what people decide; a recording has one result, and one without any, or with several, is refused with its place. A skill that the engine cannot run itself needs a recording even when the run does not reach it. The files are described in [`processgrid.cli.recordings`](src/processgrid/cli/recordings.py). The run ends when it waits for people and no answer is left that fits any open task or approval.

| Code | Standard output | Meaning |
|---|---|---|
| 0 | the output of the process, as JSON | the process completed |
| 1 | `{"error": {"type": ..., "message": ..., "payload": ...}}`, or nothing | the run failed or was cancelled; or the package or the process is not valid, with the diagnostics on standard error |
| 2 | nothing | nothing was run: a file cannot be read, the process does not exist or the input is not of its type, with the reason on standard error |

## Limits

- Runs live in the memory of the program. There is no durable store: a run ends with the program, and nothing is taken up again after a restart.
- Triggers are validated and never fire. A program starts each run.
- No adapter to a model vendor is included, and no routing between models. A program implements `ModelProvider`.
- The code of a skill runs in the program itself, without isolation, and its effects are declared but not enforced. Only Python skills with their source in the package, or given with `@skill`, run; wheels, remote skills and skills of other runtimes are refused unless a `SkillExecutor` runs them.
- What a skill or a model returns has at most 50,000 values (`processgrid.runtime.jsondata.VALUES`): each string, number, boolean, `null`, array and object counts, wherever it appears. A larger result fails with `output-invalid`; an input, an answer or the data of a signal that is larger is refused. The event loop stands still while a result is checked, and this keeps it to about a second.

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
| `processgrid.cli` | The command line: `pg validate`, `pg run` and `pg version` |

How the layers fit together and which may import which: [docs/architecture.md](docs/architecture.md). The rules every change follows: [docs/conventions.md](docs/conventions.md).

## Repository layout

| Path | Content |
|---|---|
| `src/processgrid/` | The package |
| `examples/` | Programs that run a process, held by the tests |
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
| `tests` | pytest with coverage | line coverage at least 90 % and branch coverage at least 90 %, of each part on its own: the core, the command line, the runtime, the adapters, the ports, authoring, and the engine with and without an event loop |
| `compatibility` | pytest | the unit, property and gate-script tests pass on the interpreter `UV_PYTHON` names (default: `.python-version`), and fail when that interpreter is not the one running; no gate that measures |
| `property` | Hypothesis | every property holds on at least 2,000 examples (`HYPOTHESIS_PROFILE`, default `verify`; derandomized on CI) |
| `conformance` | the conformance runner | every case of the whole suite passes: of the pinned release, fetched (from `PROCESSGRID_SPEC_ARCHIVE` when it is set), or, as `conformance <spec-dir> <result-file>`, of the specification unpacked in `<spec-dir>` and the version pinned, with the result written to `<result-file>`; a case of `conformance/passing.txt` that the suite does not have fails it; see [conformance/README.md](conformance/README.md) |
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

Notes on the API as it stands: `processgrid.core.cel` exports `CelValue`, the type of a value within an evaluation, and its `evaluate` takes an optional `converted`, a dictionary of the CEL values of variables that it reuses and fills in, so that a value read by several expressions is converted once.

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

A benchmark that the baseline does not name yet (a new one, or every one before the first import) is measured and reported as "no baseline yet", each on its own line, and their count is a line of its own; a baseline that names no benchmark at all is reported on a line that says nothing is compared. Locally that does not fail: the benchmark gets its baseline from the next import. The nightly run passes `--require-baseline` (`scripts/verify.sh benchmark --require-baseline`), under which an empty baseline, or a benchmark it does not name, fails the check without measuring again; the results are uploaded as the `benchmark-results` artefact before the job ends, so the nightly stays red, with the results to import, until the maintainer imports a baseline from them. A benchmark that the baseline names and that is no longer measured fails the check until it is removed from the baseline, with the change that removes the benchmark. The benchmarks measure the evaluation of a checked expression, a decision of assignability, the canonical JSON of a document, decisions of the interpreter (on a short and a long history, and over the items of a large `map`) and the static validation of the specification's worked example (its two packages, read from the archive that `PROCESSGRID_SPEC_ARCHIVE` names, without which the benchmark fails), each against the calibration loop. Only a positive finite number is a measurement: a time, a ratio or a baseline entry that is zero, negative, not a number or infinite fails the check, naming the benchmark, when it is measured, imported and compared.

### Mutation testing

`mutation` mutates the core, runs the unit and property tests against every mutant (`MUTATION_WORKERS`, default 2, in parallel; the properties on the same examples in every run) and scores each shard of the core on its own. A shard is a sub-package of `processgrid.core` that holds code (`canonical`, `cel`, `diagnostics`, `digests`, `documents`, `interpreter`, `model`, `schema`, `validator`), or `core` for the modules directly in `processgrid.core`; `scripts/mutation_gate.py shards` lists them.

```sh
scripts/verify.sh mutation                     # the modules of the core changed against the default branch, or every shard
scripts/verify.sh mutation --changed           # the changed modules alone
scripts/verify.sh mutation --shard cel         # one shard (repeat --shard for more)
scripts/verify.sh mutation --all               # every shard
```

Without an argument, the modules mutated are those that differ between the merge base of the default branch and the working tree: committed, staged, unstaged or new. The default branch is the one the remote names, else `main`; `MUTATION_BASE` names another. When no module of the core changed (at the tip of the default branch, or after a change to the documents alone), it mutates every shard instead and says so, so that `scripts/verify.sh` without an argument, which runs `mutation` without one, verifies any checkout and never passes having mutated nothing. `--changed` mutates the changed modules alone and fails, naming `--shard` and `--all`, when none changed. The nightly workflow runs one job per shard, each with `--shard`.

Before scoring, the results are reconciled with the inventory of the mutants generated for the run (the `.meta` files mutmut writes under `mutants/`): a selected module whose mutants lack a result, a module without an inventory, and a result for a mutant that was not generated each fail the check, naming the module and the count missing; a module in which no mutant was generated is reported as such and recorded under its shard. Each shard prints its score, the killed mutants over those that were not skipped, and the number of `# pragma: no mutate` exclusions in its modules; the scores are written to `reports/mutation-score.json`. Only a killed mutant counts as caught: a surviving mutant, a mutant that timed out, one that was not checked and one no test covers each fail its shard, whatever the score. A surviving mutant shows a behaviour of the core that no test pins down: add the test. If the mutant is equivalent (no test can tell it from the original), exclude it at its line with `# pragma: no mutate` and a comment that says why, after the pragma or on the line before it; a pragma without one fails its shard. The threshold stays at 100 %.
