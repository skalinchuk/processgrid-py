# Skills in Python

A **skill** is a typed unit of work that a step of a process, a composite skill or an agent calls. This engine runs three kinds of skill itself:

- `code` skills in Python: a function given to the engine with `@skill`, or a manifest whose implementation names a Python source file of the package;
- `composite` skills: a sequence of calls of other skills, written in the manifest;
- `prompt` skills, which call a model through the `ModelProvider` of the engine ([embedded.md](embedded.md#models)).

A skill of another runtime (`typescript`, `dotnet`, `java`), one shipped as an artifact (a wheel) and a remote skill run only through a `SkillExecutor` that the program gives the engine; without one, a process that uses them is refused when it starts. Every block below is run by the tests of this repository, in that order.

## `@skill`

`@skill` makes a Python function a `code` skill without a manifest written by hand. The function stays what it was: it can be called and tested as before.

<!-- test: file lab_skills.py -->
```python
"""Skills of a laboratory, written in Python."""

from pydantic import BaseModel, Field

from processgrid import Call, TypedError, skill


class Sample(BaseModel):
    id: str
    grams: float = Field(gt=0)


class Weighed(BaseModel):
    id: str
    milligrams: int


@skill(effects=[])
def weigh_sample(sample: Sample) -> Weighed:
    """Convert the mass of a sample to milligrams."""
    return Weighed(id=sample.id, milligrams=round(sample.grams * 1000))


@skill(effects=[], name="check-sample", version="2.1.0", description="Refuse a sample of soil.")
def check(sample: Sample, call: Call) -> bool:
    if sample.id.startswith("SOIL-"):
        raise TypedError("sample-refused", f"{sample.id} is soil", {"attempt": call.attempt})
    return True
```

What `@skill` takes, all by keyword:

| Argument | Meaning |
|---|---|
| `effects` | Required. What the skill does to the world, such as `network.read` or `database.write`; `[]` for a skill that only computes. |
| `name` | The name of the skill; by default the name of the function in kebab case (`weigh_sample` is `weigh-sample`). |
| `version` | The version of the skill; by default `1.0.0`. |
| `description` | What it does; by default the docstring of the function. A skill without either is refused. |
| `connections` | The connection types that it needs, by the local names it gives the connections, such as `{"lims": "lab-records/lims"}`. |
| `include` | Other source files that it uses, relative to the directory of its own file. |

The function:

- takes its input as its first parameter and, when it has a second, the `Call`: the idempotency key of the call (`key`, the same for every attempt), the `attempt`, and the `connections` of the skill by their local names, with their configuration and their secrets;
- annotates its input and what it returns. The types of the skill are derived from the annotations with Pydantic, and must be types of the specification's type profile; one that is not is refused with `SkillError`, whose `diagnostics` give the code and the place of each problem;
- may be a coroutine function. A plain function runs in a thread of its own;
- is defined at the top level of a module or of a class, in a source file. The digest of the skill covers that file and those of `include`, so a change of the code is a change of the skill;
- fails with a typed failure by raising `TypedError(type, message, payload)`; a process can route it with `onError`. Any other exception fails the call with the core error type `execution-failed`.

The input is validated against the input type before the function is called, and what it returns against the output type: a value of the wrong type fails the call with `input-invalid` or `output-invalid`.

`Engine.load` adds the skills to the package:

<!-- test: file lab/processgrid.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Package
metadata: {name: lab, version: 1.0.0}
spec: {}
```

<!-- test: file lab/processes/receive.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Process
metadata: {name: receive, version: 1.0.0}
spec:
  input:
    type: object
    properties:
      id: {type: string}
      grams: {type: number, exclusiveMinimum: 0}
    required: [id, grams]
    additionalProperties: false
  output: {type: integer}
  errors:
    sample-refused:
      description: The laboratory does not take the sample.
      payload: {type: object, additionalProperties: true}
  start: check
  steps:
    check:
      kind: skill
      uses: check-sample@^2
      with: ${ input }
      next: weigh
    weigh:
      kind: skill
      uses: weigh-sample@^1
      with: ${ input }
      next: done
    done: {kind: end, output: "${ steps.weigh.output.milligrams }"}
```

```python
from lab_skills import check, weigh_sample
from processgrid import RunFailedError
from processgrid.sync import Engine

with Engine() as engine:
    engine.load("lab", skills=[weigh_sample, check])
    print(engine.result(engine.start("receive", {"id": "W-1", "grams": 1.25})))
    try:
        engine.result(engine.start("receive", {"id": "SOIL-2", "grams": 3}))
    except RunFailedError as failure:
        print(failure.error.type, failure.error.payload)
```

<!-- test: output -->
```text
1250
sample-refused {'attempt': 1}
```

A function that cannot be a skill is refused when it is decorated, with `SkillError`: here because nothing says what it is for.

```python
from processgrid import SkillError, skill

try:

    @skill(effects=[])
    def double(value: int) -> int:
        return 2 * value

except SkillError as refused:
    print(refused)
```

<!-- test: output -->
```text
double needs a docstring or a description: it says what it is for
```

## A Python skill in the package

A skill can also be a manifest of the package whose implementation names a Python source file and a function in it. `pg run` and every program that loads the package can then run it, without `@skill`. The function takes the input as JSON data (and, with a second parameter, the `Call`) and returns JSON data:

<!-- test: file lab/src/units.py -->
```python
"""The code of the skills of the package ``lab``."""


def to_kilograms(given: dict[str, float]) -> dict[str, float]:
    """Return the mass in kilograms."""
    return {"kilograms": given["grams"] / 1000}
```

<!-- test: file lab/skills/to-kilograms.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Skill
metadata: {name: to-kilograms, version: 1.0.0}
spec:
  description: Converts a mass in grams to kilograms.
  input:
    type: object
    properties: {grams: {type: number}}
    required: [grams]
    additionalProperties: false
  output:
    type: object
    properties: {kilograms: {type: number}}
    required: [kilograms]
    additionalProperties: false
  effects: []
  implementation:
    kind: code
    runtime: python
    function: to_kilograms
    source:
      file: ../src/units.py
```

The source file and the modules it imports from the package (listed under `source.include`) are run from the bytes that the digest of the skill covers, never read again from the disk.

## A composite skill

A composite skill calls other skills in sequence; each step reads the input and the outputs of the steps before it, and `result` is the output:

<!-- test: file lab/skills/weigh-in-kilograms.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Skill
metadata: {name: weigh-in-kilograms, version: 1.0.0}
spec:
  description: Converts a mass in grams to kilograms, rounded down to whole grams first.
  input:
    type: object
    properties: {grams: {type: number}}
    required: [grams]
    additionalProperties: false
  output: {type: number}
  effects: []
  implementation:
    kind: composite
    steps:
      - id: convert
        uses: to-kilograms@^1
        with: ${ input }
    result: ${ steps.convert.output.kilograms }
```

<!-- test: file lab/processes/kilograms.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Process
metadata: {name: kilograms, version: 1.0.0}
spec:
  input:
    type: object
    properties: {grams: {type: number}}
    required: [grams]
    additionalProperties: false
  output: {type: number}
  start: weigh
  steps:
    weigh:
      kind: skill
      uses: weigh-in-kilograms@^1
      with: ${ input }
      next: done
    done: {kind: end, output: "${ steps.weigh.output }"}
```

```python
from lab_skills import check, weigh_sample
from processgrid.sync import Engine

with Engine() as engine:
    engine.load("lab", skills=[weigh_sample, check])
    print(engine.result(engine.start("kilograms", {"grams": 1500})))
```

<!-- test: output -->
```text
1.5
```
