# Writing manifests

A guide for whoever writes ProcessGrid manifests, a person or an AI agent: what a manifest is, the rules that are easiest to get wrong, and one valid example of every kind of manifest of the specification. The examples form one package, [`label-desk/`](label-desk/), which passes `pg validate`; the tests of this repository check that, and that each file shown here is the file in that directory. The specification is the reference: every rule below is stated there, with the code of its diagnostic.

## How to work

1. Write the manifests of a package into one directory: `processgrid.yaml` and one manifest per file, in the directories that the package lists.
2. Run `pg validate --json <package>` and read the diagnostics. Each names the file (`source`), the place (`pointer`, a JSON pointer, and `span` for a part of a string), a stable `code` and often a `fix`, with the value to write at the pointer.
3. Change what the diagnostics name, and validate again, until no diagnostic is an error. Read the warnings too.
4. Name every package of a dependency graph to `pg validate` together.

Do not guess at a rule that validation can tell you: run it.

## Rules that hold for every manifest

- **The envelope.** Every manifest has `apiVersion: processgrid/v1alpha1`, a `kind`, a `metadata` and a `spec`, and nothing else. `metadata.name` is required; `metadata.version` is required for the versioned kinds (`Package`, `Process`, `Skill`, `Agent`). `metadata.description` is for people and changes nothing.
- **Names** are kebab case, at most 63 characters: `print-label`, `label-desk`. Step identifiers and the names of the branches of a `parallel` step are lower camelCase: `format`, `review2`.
- **Versions** are Semantic Versioning, `1.0.0`. A reference to a versioned manifest is `name@range` in the style of npm: `format-label@^1` takes the highest `1.x.y` available. A range that names no pre-release never selects one.
- **Types** are JSON Schema in the specification's profile. An object states `additionalProperties`: `false` for a closed record, `true` for an open one, or a schema for a map; every name in `required` is in `properties`. A type may refer to a schema file of the package with `$ref`, such as `../types/sample.schema.json#/$defs/Sample`.
- **Expressions** are CEL, in strings: `${ ... }`. A string that is only `${ ... }` is a whole value of any type; a string with text around it is a template, and its value is a string. `$${` writes `${` literally. Quote a value in a YAML flow mapping, and one that YAML would read as something else: `{label: "${ input.label }"}`.
- **Scopes.** An expression of a process reads `input`; `state`, when the process has a state type; `steps.<id>.output` of every step that is certain to have completed on every path to it; `steps.<id>.error` after an `onError` that routes to it; and, in the body of a `map`, the current item as `item` (or the name in `as`). Validation reports a read of anything else, and every value whose type does not fit where it goes.
- **Effects.** A skill lists every effect it can have, `[]` for one that only computes: `network.read`, `network.write`, `database.read`, `database.write`, `filesystem.read`, `filesystem.write`, `message.send`, `money.move`, `code.execute`, `model.invoke`, or an effect that a package declares, `<package>/<domain>.<action>`.
- **Connections.** A skill or an agent names a connection by a local name; an `Environment` binds each local name to a `Connection` manifest. Secrets are named (`secret: label-model/api-key`), never written into a manifest.
- **Failures.** A process declares in `errors` the error types it fails with, in kebab case, each with a `description`. A step fails with the error types of what it calls, and `onError` routes a failure to a step or turns it into another failure.

## Package

The `Package` manifest, `processgrid.yaml`, names the package, lists the directories that hold its manifests and says what other packages may use of it.

<!-- test: file label-desk/processgrid.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Package
metadata:
  name: label-desk
  version: 1.0.0
  description: Prints the labels of the samples that a laboratory receives.
spec:
  manifests:
    - processes
    - skills
    - agents
    - connections
    - triggers
    - environments
    - policies
    - evals
  exports:
    processes:
      - print-label
```

## Process

A `Process` is a typed graph of steps: `input` and `output` types, a `start` step and the `steps`, each with a `kind`: `skill`, `agent`, `branch`, `map`, `parallel`, `subprocess`, `wait`, `human`, `set` or `end`. Every step but a `branch` and an `end` names its `next`; a `branch` has `cases` and a `default`; an `end` has exactly one of `output` and `fail`. This one formats a label with a skill, has an agent review it, and asks a technician when the agent doubts it.

<!-- test: file label-desk/processes/print-label.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Process
metadata:
  name: print-label
  version: 1.0.0
  description: Writes the label of a sample, and asks a technician when the reviewer doubts it.
spec:
  input:
    type: object
    properties:
      sampleId: {type: string, pattern: "^S-[0-9]{6}$"}
      matrix: {type: string, enum: [water, soil, food]}
    required: [sampleId, matrix]
    additionalProperties: false
  output:
    type: object
    properties:
      label: {type: string}
      checkedBy: {type: string, enum: [reviewer, technician]}
    required: [label, checkedBy]
    additionalProperties: false
  start: format
  steps:
    format:
      kind: skill
      uses: format-label@^1
      with:
        sampleId: ${ input.sampleId }
        matrix: ${ input.matrix }
      next: review
    review:
      kind: agent
      uses: label-reviewer@^1
      with:
        label: ${ steps.format.output.label }
      timeout: 2m
      next: decide
    decide:
      kind: branch
      cases:
        - when: ${ steps.review.output.legible }
          next: done
      default: ask
    ask:
      kind: human
      title: Check the label of ${ input.sampleId }
      instructions: The reviewer doubts that the label can be read. Correct it.
      form:
        type: object
        properties:
          label: {type: string, minLength: 1}
        required: [label]
        additionalProperties: false
      assignees:
        - group:technicians
      timeout: 1d
      next: corrected
    corrected:
      kind: end
      output:
        label: ${ steps.ask.output.label }
        checkedBy: technician
    done:
      kind: end
      output:
        label: ${ steps.format.output.label }
        checkedBy: reviewer
```

## Skill

A `Skill` is a typed unit of work: a `description`, written for whoever decides whether to call it, a person or a model; its `input` and `output` types; its `effects`; and one `implementation`, of the kind `code`, `composite`, `prompt` or `remote`. This one is Python code in the package. This engine runs Python code itself, and the code of other runtimes only through an executor that the program gives it.

<!-- test: file label-desk/skills/format-label.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Skill
metadata:
  name: format-label
  version: 1.0.0
spec:
  description: Writes the text of the label of a sample from its identifier and its matrix. It only computes.
  input:
    type: object
    properties:
      sampleId: {type: string}
      matrix: {type: string}
    required: [sampleId, matrix]
    additionalProperties: false
  output:
    type: object
    properties:
      label: {type: string}
    required: [label]
    additionalProperties: false
  effects: []
  implementation:
    kind: code
    runtime: python
    function: format_label
    source:
      file: ../src/labels.py
```

The source file holds the functions of both skills of the package. A function takes the input as JSON data and returns the output:

<!-- test: file label-desk/src/labels.py -->
```python
"""The code of the skills of the package ``label-desk``."""


def format_label(sample: dict[str, str]) -> dict[str, str]:
    """Return the text of the label of ``sample``."""
    return {"label": f"{sample['sampleId']} / {sample['matrix'].upper()}"}


def match_label(given: dict[str, dict[str, object]]) -> dict[str, float]:
    """Score 1 when the reviewer judged the legibility as the case expects, else 0."""
    expected = given["case"].get("expected")
    observed = given["observation"].get("output")
    if not isinstance(expected, dict) or not isinstance(observed, dict):
        return {"score": 0.0}
    return {"score": 1.0 if expected.get("legible") == observed.get("legible") else 0.0}
```

A second skill is a metric of the eval suite below. Its input type accepts every input that the specification gives a metric (`case` and `observation`), and its output has a `score` from 0 to 1:

<!-- test: file label-desk/skills/match-label.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Skill
metadata:
  name: match-label
  version: 1.0.0
spec:
  description: Scores a case of the suite legibility 1 when the reviewer judged as the case expects, and 0 otherwise.
  input:
    type: object
    properties:
      case: {}
      observation: {}
    required: [case, observation]
    additionalProperties: true
  output:
    type: object
    properties:
      score: {type: number, minimum: 0, maximum: 1}
    required: [score]
    additionalProperties: false
  effects: []
  implementation:
    kind: code
    runtime: python
    function: match_label
    source:
      file: ../src/labels.py
```

## Agent

An `Agent` runs a model in a loop until it produces its typed output: a `description`, a `model` (a connection by its local name, and parameters), `instructions`, `input` and `output` types, and a `policy` with `maxTurns` and, when it has them, its tools, approvals and budgets.

<!-- test: file label-desk/agents/label-reviewer.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Agent
metadata:
  name: label-reviewer
  version: 1.0.0
spec:
  description: Says whether the text of a label can be read without doubt.
  model:
    connection: label-model
    parameters:
      temperature: 0
  instructions: Read the label. Say whether a technician can read it without doubt, and why.
  input:
    type: object
    properties:
      label: {type: string}
    required: [label]
    additionalProperties: false
  output:
    type: object
    properties:
      legible: {type: boolean}
      reason: {type: string}
    required: [legible, reason]
    additionalProperties: false
  policy:
    maxTurns: 1
```

## Connection

A `Connection` describes one external system: its `type`, its `configuration` and the names of its `secrets`. A connection of the built-in type `model-provider` names a `provider` and a `model`.

<!-- test: file label-desk/connections/label-model.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Connection
metadata:
  name: label-model
  description: The model that the reviewer of labels calls.
spec:
  type: model-provider
  configuration:
    provider: example
    model: example-small
  secrets:
    credentials:
      secret: label-model/api-key
```

## Environment

An `Environment` is where runs execute: it binds the local names of connections to `Connection` manifests, lists the `principals` (users and groups) that exist, points `channels` such as `stable` at versions, and allows `effects`.

<!-- test: file label-desk/environments/dev.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Environment
metadata:
  name: dev
  description: The desk on the machine of a developer.
spec:
  connections:
    label-model:
      connection: label-model
  principals:
    - group:technicians
  channels:
    processes:
      print-label:
        stable: 1.0.0
  effects:
    allow:
      - model.invoke
```

## Trigger

A `Trigger` starts runs of a process: its `type` (`api`, `webhook`, `schedule`, `event`, `condition`, `state`, `channel` or `manual`), the `target` process and channel, and what its type needs. This engine validates triggers and never fires them.

<!-- test: file label-desk/triggers/by-hand.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Trigger
metadata:
  name: by-hand
  description: Lets a technician print a label by hand.
spec:
  type: manual
  target:
    process: print-label
    channel: stable
  allowed:
    - group:technicians
```

## Policy

A `Policy` says what a version must pass before it runs in the environments it names, in `gates` such as `static`, `evaluation`, `security` and `drift`. This engine validates policies and applies none.

<!-- test: file label-desk/policies/development.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Policy
metadata:
  name: development
  description: Lets every version that passes static validation run in the development environment.
spec:
  environments:
    - dev
  allowUnreleased: true
  gates:
    static: {}
```

## EvalSuite

An `EvalSuite` evaluates an agent or a process on a dataset of cases, with `metrics`, each a skill with a `threshold`, and optionally budgets of latency and cost and a baseline. Each line of the dataset is a case with an `id`, an `input` of the input type of the target and, optionally, an `expected` output of its output type. This engine validates eval suites and runs none.

<!-- test: file label-desk/evals/legibility.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: EvalSuite
metadata:
  name: legibility
  description: Whether the reviewer judges labels as the technicians did.
spec:
  target:
    kind: agent
    uses: label-reviewer@^1
  dataset:
    file: legibility.jsonl
  metrics:
    legible-match:
      class: deterministic
      uses: match-label@^1
      threshold: 0.9
```

<!-- test: file label-desk/evals/legibility.jsonl -->
```json
{"id": "clear", "input": {"label": "S-000001 / WATER"}, "expected": {"legible": true, "reason": "Identifier and matrix are both printed in full."}}
{"id": "empty", "input": {"label": ""}, "expected": {"legible": false, "reason": "The label has no text."}}
```

## Validating the package

```sh
pg validate label-desk
```

<!-- test: output -->
```text
documents 10, errors 0, warnings 0, infos 0
```

A mistake is named with its code, its place and, where one is known, a fix. Here the process asks for the reviewer in a range that no version satisfies:

<!-- test: exit 1 -->
```sh
sed -i 's/label-reviewer@^1/label-reviewer@^2/' label-desk/processes/print-label.yaml
pg validate label-desk
```

<!-- test: output -->
```text
label-desk/processes/print-label.yaml#/spec/steps/review/uses: PGV015 error: No Agent named 'label-reviewer' in the range '^2' is available; the versions are 1.0.0.
documents 10, errors 1, warnings 0, infos 0
```

## Running it

The process runs with the embedded engine ([../embedded.md](../embedded.md)) or with `pg run` ([../cli.md](../cli.md)); its agent needs a `ModelProvider`, or recorded responses.
