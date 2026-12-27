# Architecture

How the engine is built: its layers, which may depend on which, and where the conformance suite and the quality controls fit. The rules that enforce the layering are in [conventions.md](conventions.md#the-purity-of-the-core-and-the-import-rules).

This document describes the structure as it is today: the core is complete for the pinned specification, and the engine runs inside one program, in memory. Its limits are in the [README](../README.md#limits).

## The layers

### The pure core: `processgrid.core`

The core is a function from documents and state to results and decisions. It reads manifest documents, validates them, and, given the history of a run, decides what happens next. It never carries out a decision itself: it does no I/O, reads no clock, draws no random number, starts no process, thread or event loop. Whatever it needs from the world (the content of a file, the current time, the reply of a model) comes in as an argument, and whatever it wants done goes out as a value.

Because it is pure, the core is deterministic and can be tested exhaustively: the same inputs give the same results, on any machine, which is what the coverage, property and mutation gates rely on. It is also where the specification is implemented; the layers around it add no behaviour the specification defines.

| Package | What it is for |
|---|---|
| `core.documents` | Reading manifest documents: YAML 1.2 core schema and JSON, exact numbers, source positions |
| `core.diagnostics` | Diagnostics: stable codes, severities and locations, as the specification defines them |
| `core.canonical` | Canonical JSON (RFC 8785) of documents and values |
| `core.digests` | Digests of manifests, files and packages, as the specification defines them |
| `core.model` | Typed models of the manifest kinds |
| `core.schema` | The type profile: schema validation, normalisation and assignability |
| `core.cel` | The expression language: parser, type checker and evaluator of the restricted CEL profile |
| `core.validator` | Static validation: every rule of the specification's static catalogue |
| `core.interpreter` | The interpreter: a pure function from the pinned manifests and the history of a run to the next commands |
| `core.evaluation` | Evaluation: scores of metrics, aggregates, budgets, the verdicts of the evaluation and performance gates and the drift decisions, all in exact rational arithmetic; the deterministic metrics of the standard library |
| `core.rollouts` | Canary rollouts: the assignment of a run to the canary, the windows of its analysis and their verdicts |

### Ports: `processgrid.ports`

The asynchronous protocols (`typing.Protocol`) through which the runtime reaches what the core may not. A port is stated in the core's terms and imports only the core, so that it says what the engine needs without saying how it is provided.

| Port | What it is for |
|---|---|
| `StateStore` | Keeping the history of each run: events are appended, read, and replaced once by their reduced form, beside which the result is kept until the run that waits for it has recorded it |
| `Timers` | The time, and being called when a time is reached |
| `ModelProvider` | One call of a model: the conversation in, an output or tool calls out |
| `SkillExecutor` | Running a skill whose code the engine does not run itself, with the connections that it declares |
| `SkillReplay` | A `SkillExecutor` that executes nothing: it gives back recorded results, and is given no connections |
| `SecretStore` | The value of a secret by its name |
| `Telemetry` | What happened in a run, for whoever watches it |

### Adapters: `processgrid.adapters`

Implementations of the ports. `processgrid.adapters.memory` has one for every port, none of which reaches a network or a disk: a store of histories, timers driven by a clock that is passed in, secrets from environment variables, a telemetry that collects, and the scripted `ModelProvider` and `SkillExecutor`, which replay recorded answers and fail a request that they do not expect. Adapters to durable stores and to model vendors do not exist yet.

### The embedded runtime: `processgrid.runtime`

Executes runs in-process. It is the only layer that drives the core in a loop: it gives the history of a run to the interpreter, records the commands that come back, carries them out through the ports, and records each result once. It works against the ports; the adapters behind them are chosen by whoever embeds it.

| Module | What it is for |
|---|---|
| `directories`, `deployment` | Reading a package and those beside it, validating them, and pinning every manifest by its digest |
| `executor`, `ledger` | The loop of a run: commands, deliveries with their idempotency keys, timers, results, and the runs that a run starts |
| `redelivery` | Making a call again, with the same idempotency key, that nothing has answered |
| `skills`, `code`, `functions`, `conversation`, `called` | Running a skill by its implementation, and the conversation that the model of an agent is given |
| `people` | Tasks and approvals: who may answer them, and with what |
| `capture`, `redaction` | Reducing payloads as the environment says, and replacing the values of secrets |

A run ends in one final event, whatever user code does: an exception, an output of the wrong type and a timeout are typed failures, and a result that arrives after its step was given up is dropped. What a caller says is checked before the run is touched, so a mistake in it is the caller's and not one of the run. The values of secrets are replaced in everything that comes from outside before it goes any further: into a history, an error or telemetry, into the next element of a composite skill, or into the prompt of a model.

An agent or a process that is called as a skill gets a run of its own, and so does a subprocess. Giving the call up cancels that run, also while it is still being created. Its history is reduced as soon as it ends; only its result is kept in full, beside the history, until the run that waits for it has recorded it, so that an engine that stops between the two finds it after a restart. A run counts as ended when the child runs it started are in the store, and a run is taken up again only with the very content that it is pinned to. Every copy that leaves the store is reduced before.

### Authoring in Python: `processgrid.authoring`

`@skill` makes a Python function a skill. The types of its input and output are derived from the annotations by Pydantic and brought into the type profile by the normalisation rules of the specification; a type that the profile cannot express is refused with its diagnostic code. The digest of the skill covers the source file of the function and the files that `include` names.

### The embedded engine: `processgrid.Engine`

`processgrid.engine` is the API of a program: it joins the runtime to the adapters, in memory unless others are given, and turns packages, runs and tasks into plain Python values. `processgrid.sync` has the same engine for a program without an event loop; it runs the asynchronous one in a thread of its own. The public API is what `processgrid` exports, each name loaded when it is first used, `processgrid.sync`, `processgrid.checking`, `processgrid.ports` and `processgrid.adapters.memory`, each by its `__all__`; every other module is internal ([README](../README.md#the-public-api)).

### The command line: `processgrid.cli`

The `pg` command: `pg validate` checks manifests without running them, and `pg run` runs a process with the embedded engine, with recorded answers in place of models and people. It sits on top of everything else, and nothing else imports it.

## Dependency direction

```text
            cli
             |
       engine, sync
             |
   +---------+----------+
   |         |          |
runtime   authoring  adapters
   |         |          |
   +---------+----------+
             |
           ports
             |
            core
```

Dependencies point downwards only: a layer may import the layers below it, and never one above. The rules that are checked:

- `core` imports nothing else of the package, and nothing that reaches outside the process.
- `ports` imports only `core`.
- `adapters` and `runtime` never import `cli`.

`cli` is the top of the graph: it may import every other layer, and nothing imports it.

These rules are checked by `scripts/verify.sh architecture`, which runs the import contracts declared in `pyproject.toml`, and by `tests/unit/test_core_purity.py`, which also catches calls of the clock reached through a name the contracts cannot see.

## Conformance

The engine is tested against one pinned release of the ProcessGrid specification ([`conformance/spec-release.txt`](../conformance/spec-release.txt)). The conformance check downloads that release, verifies its digest, runs its whole conformance suite through the engine and fails unless every case passes; nothing is skipped. The check is `scripts/verify.sh conformance`, one of the checks of every run of `scripts/verify.sh`; it and the eval slots beside it are wired in [`conformance/`](../conformance/README.md) and in the conformance workflow, and a slot runs once `scripts/verify.sh --list` names it.

## Quality controls

- [`scripts/verify.sh`](../scripts/verify.sh) holds every language-specific check: format, lint, types, architecture, tests with coverage of each part of the package, compatibility with the other supported Python versions, property tests, the public-API diff, the build, mutation testing of the core and benchmarks. Each check runs the same locally and in CI; the list, with what each one gates, is in the [README](../README.md#checks).
- The shared controls, common to every ProcessGrid engine, are in [`security/`](../security/README.md), [`release/`](../release/README.md) and [`conformance/`](../conformance/README.md), described together in [quality-controls.md](quality-controls.md).
- The workflows in `.github/workflows/` only set up the toolchain and call those commands: `ci.yml` on every change, `nightly.yml` for mutation testing, one job per shard of the core, and benchmarks, `controls.yml` for the tests of the shared controls, `security.yml` and `forbidden-terms.yml` for the security controls, `commits.yml` for the commit messages, `conformance.yml` for the conformance and eval slots, and `release.yml` on a version tag pushed by a maintainer.
