# Rules for AI coding agents

These rules apply to any AI coding agent that works in this repository. They apply to human contributors too; they are written down here because an agent will not infer them. Read [README.md](README.md) first for what the repository is.

## Read before you change anything

- [docs/conventions.md](docs/conventions.md): the rules every change follows. They bind you; this file only summarises them.
- [docs/architecture.md](docs/architecture.md): the layers of the engine and which may import which.
- [CONTRIBUTING.md](CONTRIBUTING.md): the commit style and the sign-off.

## The specification decides

This engine implements the ProcessGrid specification (`processgrid-spec`). Behaviour is defined by the specification and its conformance suite, never by what this code happens to do. If the specification seems wrong, unclear or impossible to implement, stop and say so, with the case that shows it; do not work around it here. Never edit data generated from or vendored from the specification by hand.

## The rules in short

- **Types:** pyright strict and mypy strict, zero findings. No `Any`, `cast` or `# type: ignore` without a comment that says why.
- **Format and lint:** ruff, zero findings.
- **Tests:** every module of the core has tests of its negative and boundary cases. Tests assert behaviour; they never mock the thing under test and never assert their own input. State a law as a Hypothesis property where one exists. A bug fix comes with a test that fails without it.
- **Coverage:** line and branch coverage of `processgrid.core` and `processgrid.cli` each at least 90 %, each gated on its own.
- **Mutation testing:** every mutant of the core is killed. An equivalent mutant is excluded at its line with `# pragma: no mutate` and a reason; the threshold is never lowered.
- **Errors:** a stable code and a location a tool can act on; the specification's code wherever it defines one.
- **Purity of the core:** `processgrid.core` imports nothing else of the package and nothing that reaches outside the process (`asyncio`, `socket`, `subprocess`, `threading`, `time`, `random`, `os`, `pathlib`, `io`), and never reads the clock (`datetime.now`, `date.today`, `time.time`) or draws randomness. Time and randomness come in as arguments.
- **Import rules:** `ports` imports only `core`; `adapters` and `runtime` never import `cli`.
- **Dependencies:** pinned by `uv.lock`, committed with the change. Do not add a run-time dependency without saying why it is needed and asking first.
- **Checks that fail on nothing:** a check, gate or comparator you write prints what it counted and fails on missing input, empty input and a count of zero; its tests seed one violation of each kind and show it fail with output naming the cause.
- **Writing:** British spelling; one Markdown paragraph per line, no hard wrapping; relative links that resolve.

## Running the checks

From the repository root:

```sh
uv sync --locked
scripts/verify.sh            # every check, in order
scripts/verify.sh <check>    # one check
scripts/verify.sh --list     # the names of the checks
```

Run the checks that your change touches while you work, and every check before you report the work as finished. Do not report work as finished while a check fails; report the failure with its output.

## Never weaken a check to pass

When a check fails, fix the code. Do not delete or loosen a check, a test, a threshold, an import contract or a conformance case to make a failure disappear; do not add `# noqa`, `# type: ignore`, `# pragma: no mutate` or a skip to silence one without the reason the conventions require; do not bypass commit hooks. If you believe a check is wrong, say so and propose the change to the check as a separate change with its own justification.

## Commits and the remote

- Use Conventional Commits: `type(scope): subject`. The scope is optional.
- Write the subject in the imperative mood, in 72 characters or fewer.
- Keep one logical change per commit.
- Do not add AI attribution or co-author trailers.
- The project requires a Developer Certificate of Origin sign-off on every commit. The sign-off is a statement made by a person; an agent does not add it on its own initiative.
- Never push, never create or change a remote, never create a tag or a release. A person does that.
