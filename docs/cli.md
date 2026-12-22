# The command line: `pg`

`pg` comes with the package `processgrid`. It has three commands: `pg validate` checks manifests without running them, `pg run` runs a process inside the command, and `pg version` names the engine and the specification. Every block below is run by the tests of this repository, in that order.

```sh
pg --help
```

`pg --help`, and `--help` after a command, print the usage.

## Exit codes

| Code | `pg validate` | `pg run` | `pg version` |
|---|---|---|---|
| `0` | no diagnostic is an error | the process completed | the versions were printed |
| `1` | a diagnostic is an error | the run failed or was cancelled; or the package or the process is not valid, with the diagnostics on standard error | never |
| `2` | a path cannot be read | nothing was run: a file cannot be read, the process does not exist or the input is not of its type, with the reason on standard error | a usage error, such as an unknown option |

Every command exits with `2` on a usage error (an unknown command or option, a missing argument) and on an unexpected failure inside the command, with the reason on standard error: `1` always means an error in the manifests or a failure of the process.

## The package of this page

A process in which a model reviews a label and a technician corrects it when the model doubts it:

<!-- test: file desk/processgrid.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Package
metadata: {name: desk, version: 1.0.0}
spec: {}
```

<!-- test: file desk/processes/check-label.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Process
metadata: {name: check-label, version: 1.0.0}
spec:
  input:
    type: object
    properties: {label: {type: string}}
    required: [label]
    additionalProperties: false
  output: {type: string}
  start: review
  steps:
    review:
      kind: agent
      uses: reviewer@^1
      with: {label: "${ input.label }"}
      next: decide
    decide:
      kind: branch
      cases:
        - when: ${ steps.review.output.legible }
          next: done
      default: ask
    ask:
      kind: human
      title: Correct the label ${ input.label }
      form:
        type: object
        properties: {label: {type: string}}
        required: [label]
        additionalProperties: false
      assignees: [group:technicians]
      next: corrected
    corrected: {kind: end, output: "${ steps.ask.output.label }"}
    done: {kind: end, output: "${ input.label }"}
```

<!-- test: file desk/agents/reviewer.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Agent
metadata: {name: reviewer, version: 1.0.0}
spec:
  description: Says whether a label can be read without doubt.
  model:
    connection: desk-model
  instructions: Say whether a technician can read this label without doubt.
  input:
    type: object
    properties: {label: {type: string}}
    required: [label]
    additionalProperties: false
  output:
    type: object
    properties: {legible: {type: boolean}}
    required: [legible]
    additionalProperties: false
  policy:
    maxTurns: 1
```

<!-- test: file desk/connections/desk-model.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Connection
metadata: {name: desk-model}
spec:
  type: model-provider
  configuration:
    provider: example
    model: example-small
  secrets:
    credentials:
      secret: desk/model-key
```

<!-- test: file desk/environments/local.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Environment
metadata: {name: local}
spec:
  connections:
    desk-model: {connection: desk-model}
  principals: [group:technicians]
  effects:
    allow: [model.invoke]
```

## `pg validate`

```text
pg validate [--json] PATH...
```

Validates package directories and manifest files together, without running them, by every rule of the specification's static catalogue, and writes the diagnostics to standard output: one line each, `<file>#<pointer>: <code> <severity>: <message>`, then a line with the counts.

```sh
pg validate desk
```

<!-- test: output -->
```text
documents 5, errors 0, warnings 0, infos 0
```

| Option | Meaning |
|---|---|
| `PATH...` | One or more package directories (each with its `processgrid.yaml`) or manifest files. Name every package of a dependency graph: a package that depends on another is validated with it. |
| `--json` | Write the diagnostics as one JSON array, one diagnostic to a line, each in the format of the specification (`code`, `severity`, `pointer`, `source`, `message`, and `span`, `expected`, `actual` and `fix` where they apply), and no counts. |

A manifest file named on its own, outside its package, is checked without the other manifests and files of the package; what its types and prompts keep in files is not read, and each such manifest is named on standard error. Here the process names an agent that is not given:

<!-- test: exit 1 -->
```sh
pg validate --json desk/processes/check-label.yaml
```

<!-- test: output -->
```text
[
  {"code": "PGV015", "severity": "error", "pointer": "/spec/steps/review/uses", "source": "desk/processes/check-label.yaml", "message": "No Agent named 'reviewer' in the range '^1' is available.", "fix": {"description": "Refer to an available Agent: none is available."}}
]
```

The rules that depend on what an engine supports (the runtimes of code, the providers of models, the currencies of cost) are not checked by `pg validate`; `Engine.start` and `pg run` check them for the process that they run.

## `pg run`

```text
pg run PACKAGE PROCESS --input FILE [--responses FILE] [--answers FILE] [--environment NAME]
```

Runs a process of the package in the directory `PACKAGE` inside the command, with the embedded engine, and writes its output to standard output as JSON. The packages it depends on are read from the directories of their names beside it.

| Argument or option | Meaning |
|---|---|
| `PACKAGE` | The directory of the package. |
| `PROCESS` | The name of the process, or `name@version`. |
| `--input FILE` | Required. The input of the process, one JSON or YAML document. |
| `--responses FILE` | What models answered, and what skills that the engine does not run itself returned. |
| `--answers FILE` | What people answer to tasks and decide about approvals. |
| `--environment NAME` | The `Environment` of the package that the run has, when the package has several. |

`pg run` never calls a model and never waits for a person. A model call takes the first recorded response that fits it, and a task the first answer for its step; each is used once. The run ends when it waits for people and no answer is left that fits any open task or approval. A skill of another runtime needs a recorded result even when the run does not reach it; a Python skill with its source in the package runs.

<!-- test: file input.yaml -->
```yaml
label: S-1 / SO1L
```

<!-- test: file responses.yaml -->
```yaml
models:
  - caller: reviewer              # the agent or the prompt skill that calls
    output: {legible: false}      # or toolCalls: [{name: ..., arguments: {...}}], or error: {type: ...}
```

<!-- test: file answers.yaml -->
```yaml
tasks:
  - step: ask                     # the human step that creates the task
    by: group:technicians         # who answers it
    answer: {label: S-1 / SOIL}
```

```sh
pg run desk check-label --input input.yaml --responses responses.yaml --answers answers.yaml
```

<!-- test: output -->
```text
"S-1 / SOIL"
```

Without the answer, the run waits for a person who never comes. It is cancelled, and `pg run` writes the typed failure and exits with `1`:

<!-- test: exit 1 -->
```sh
pg run desk check-label --input input.yaml --responses responses.yaml
```

<!-- test: output -->
```text
{"error": {"type": "cancelled", "message": "No answer is given for the task of the step 'ask'."}}
```

An input that is not of the input type of the process starts nothing, and exits with `2`:

<!-- test: exit 2 -->
```sh
echo '{"text": "S-1"}' > wrong.json
pg run desk check-label --input wrong.json --responses responses.yaml
```

The files are YAML or JSON. Nothing in them is guessed: a member that is not known, or a value of the wrong kind, is refused with its place before the process is started, and so is a recording that says nothing or more than one thing. Every member:

```yaml
# --responses
models:
  - caller: reviewer                # the agent or the prompt skill that calls
    turn: 1                         # optional: the turn of the agent
    input: {label: S-1}             # optional: the input of the agent
    output: {legible: true}         # or toolCalls: [{name: ..., arguments: {...}}], or error
    usage: {inputTokens: 1, outputTokens: 2, cost: {amount: 1, currency: EUR}}    # optional
skills:                             # skills that run elsewhere, used in the same way
  - skill: register-request         # the name of the skill, or <package>/<name>
    input: {sampleId: S-1}          # optional
    output: {number: R-1}           # or error: {type: ..., message: ..., payload: ...}

# --answers
tasks:
  - step: ask
    by: group:technicians
    answer: {label: S-1 / SOIL}
approvals:
  - skill: send-mail                # the tool or the guardrail that the agent wants to call
    by: user:ada
    granted: false
    reason: Not to this address.    # optional: why it is refused
```

## The worked example of the specification

The release of the specification has a worked example, two packages in its directory `examples/packages`: a reception of a laboratory that classifies requests with an agent, asks a manager about urgent ones and registers them with a skill written in TypeScript. In a clone of this repository, beside those packages, it validates and runs with the recordings in `tests/data/worked/`; the TypeScript skill and the model are replaced by recordings:

<!-- test: skip needs the packages of the specification release; tests/unit/test_documents.py runs it beside them -->
```sh
pg validate packages/sample-reception packages/lab-records
pg run packages/sample-reception sample-request \
  --input tests/data/worked/urgent.input.json \
  --responses tests/data/worked/urgent.responses.yaml \
  --answers tests/data/worked/urgent.answers.yaml
```

## `pg version`

```sh
pg version
```

Writes three lines: `processgrid <version>`, the version of the engine; `specification <version>`, the version of the specification it implements; and `specification archive sha256 <digest>`, the SHA-256 of that specification's release archive.
