# Architecture

How the engine is built: its layers, which may depend on which, and where the conformance suite and the quality controls fit. The rules that enforce the layering are in [conventions.md](conventions.md#the-purity-of-the-core-and-the-import-rules).

This document describes the structure as it is laid out today. The core reads documents, writes canonical JSON, validates manifests against their schemas and the type profile, decides assignability, checks and evaluates expressions, and has the part of the interpreter that every kind of step shares; the other packages are still empty: each has a docstring that states what it is for, and the import rules already apply to it.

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

### Ports: `processgrid.ports`

The protocols (`typing.Protocol`) through which the runtime reaches what the core may not: stores for runs and their history, model providers, tools, clocks. A port is stated in the core's terms and imports only the core, so that it says what the engine needs without saying how it is provided.

### Adapters: `processgrid.adapters`

Implementations of the ports: files, networks and other infrastructure. In-memory adapters come first, for every port, so that the runtime can be run and tested end to end without any external system; adapters to real stores and providers follow behind the same protocols.

### The embedded runtime: `processgrid.runtime`

Executes runs in-process. It feeds events to the interpreter, carries out the decisions it returns through the ports, and records what happened. It is the only layer that drives the core in a loop. It works against the ports; the adapters behind them are chosen by whoever embeds it, the command line or an application.

### Authoring in Python: `processgrid.authoring`

Lets a skill be written as a Python function: the `@skill` decorator and the derivation of a skill's input and output types from the function's annotations.

### The command line: `processgrid.cli`

The `pg` command: `pg validate` checks manifests without running them, and `pg run` runs them through the embedded runtime. It sits on top of everything else, and nothing else imports it.

## Dependency direction

```text
            cli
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

The engine is tested against one pinned release of the ProcessGrid specification ([`conformance/spec-release.txt`](../conformance/spec-release.txt)). The conformance check downloads that release, verifies its digest, runs its whole conformance suite through the engine and fails unless every case passes; nothing is skipped. The check, and the eval slots beside it, are wired in [`conformance/`](../conformance/README.md) and in the conformance workflow, and become active once `scripts/verify.sh --list` names them. Until the engine can run the suite, they are skipped and say so.

## Quality controls

- [`scripts/verify.sh`](../scripts/verify.sh) holds every language-specific check: format, lint, types, architecture, tests with coverage of the core and the command line, compatibility with the other supported Python versions, property tests, the public-API diff, the build, mutation testing of the core and benchmarks. Each check runs the same locally and in CI; the list, with what each one gates, is in the [README](../README.md#checks).
- The shared controls, common to every ProcessGrid engine, are in [`security/`](../security/README.md), [`release/`](../release/README.md) and [`conformance/`](../conformance/README.md), described together in [quality-controls.md](quality-controls.md).
- The workflows in `.github/workflows/` only set up the toolchain and call those commands: `ci.yml` on every change, `nightly.yml` for mutation testing, one job per shard of the core, and benchmarks, `controls.yml` for the tests of the shared controls, `security.yml` and `forbidden-terms.yml` for the security controls, `commits.yml` for the commit messages, `conformance.yml` for the conformance and eval slots, and `release.yml` on a version tag pushed by a maintainer.
