# Getting started

From an empty directory to a process that calls Python code, runs inside a program and is checked from the command line. Every block below is run by the tests of this repository, in that order, in an empty directory.

## Install

Python 3.12 or 3.13 is required.

<!-- test: skip installs from the package index -->
```sh
pip install --pre processgrid
```

This installs the package `processgrid` and the command `pg`:

```sh
pg version
```

`pg version` writes three lines: the version of the engine, the version of the specification it implements, and the SHA-256 of that specification's release archive.

## A package

A **package** is a directory, here `package/`, with a manifest `processgrid.yaml` of the kind `Package` and, in the directories `processes/`, `skills/`, `agents/` and the others of its kind, one manifest per file. Every manifest has an `apiVersion`, a `kind`, a `metadata` with its `name` (and its `version`, for the kinds that are versioned) and a `spec`.

<!-- test: file package/processgrid.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Package
metadata:
  name: quotes
  version: 1.0.0
  description: Quotes for the tests of samples.
spec: {}
```

This process prices each sample of a request with a skill, in a `map` step that handles two samples at a time, and gives a discount for three samples or more:

<!-- test: file package/processes/quote.yaml -->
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

The types are JSON Schema, in the profile that the specification defines: an object states `additionalProperties`, and every name in `required` is in `properties`. A string that holds `${ ... }` is an expression of the specification's CEL profile; its variables are `input`, the outputs of the steps that are certain to have completed (`steps.<id>.output`) and, inside the body of a `map`, `item`.

## A skill in Python

The process uses a skill `price-sample@^1` that the package does not have. `@skill` makes a Python function that skill: its name is the name of the function in kebab case, its description is the docstring, and the types of its input and output are derived from the annotations by Pydantic.

<!-- test: file quote.py -->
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

<!-- test: output -->
```text
{'discount': False, 'prices': [75, 25]}
```

`effects=[]` says that the skill changes nothing outside the engine; a skill that does lists its effects, such as `network.write`. [skills.md](skills.md) has the rest of `@skill`.

`Engine` is asynchronous: every method is awaited, in one event loop. A program without an event loop uses `processgrid.sync.Engine`, which has the same methods and blocks until each is done:

```python
from processgrid.sync import Engine
from quote import price_sample

with Engine() as engine:
    engine.load("package", skills=[price_sample])
    run = engine.start("quote", {"samples": [{"id": "S-1", "tests": 2}]})
    print(engine.result(run))
```

<!-- test: output -->
```text
{'discount': False, 'prices': [50]}
```

[embedded.md](embedded.md) describes the embedded API: runs, failures, people, models and secrets.

## When a manifest is wrong

The engine validates every manifest before anything of it runs. Here a step reads a field that the input does not have:

<!-- test: file broken/processgrid.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Package
metadata: {name: broken, version: 1.0.0}
spec: {}
```

<!-- test: file broken/processes/greet.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Process
metadata: {name: greet, version: 1.0.0}
spec:
  input: {type: object, properties: {name: {type: string}}, required: [name], additionalProperties: false}
  output: {type: string}
  start: done
  steps:
    done: {kind: end, output: "Hello, ${ input.nme }!"}
```

`pg validate` names the problem with a stable code and its place: the file, the JSON pointer and, for an expression, the characters of the string (here 16 to 19). It exits with `1`:

<!-- test: exit 1 -->
```sh
pg validate broken
```

<!-- test: output -->
```text
broken/processes/greet.yaml#/spec/steps/done/output[16:19]: PGX202 error: The field 'nme' does not exist on input; did you mean 'name'?
documents 2, errors 1, warnings 0, infos 0
```

`Engine.load` refuses the same package with `InvalidPackageError`, whose `diagnostics` are the same:

```python
from processgrid import InvalidPackageError
from processgrid.sync import Engine

with Engine() as engine:
    try:
        engine.load("broken")
    except InvalidPackageError as refused:
        for diagnostic in refused.diagnostics:
            print(diagnostic.code, diagnostic.pointer)
```

<!-- test: output -->
```text
PGX202 /spec/steps/done/output
```

## From the command line

`pg run` runs a process inside the command, with its input from a file, and writes its output as JSON. It runs Python skills that have their source in the package; one given only to a program with `@skill`, as above, is not there, so `pg run` is shown in [cli.md](cli.md) with a package of its own.

## Next

- [authoring/README.md](authoring/README.md): how to write manifests of every kind, with a valid example of each.
- [cli.md](cli.md): every command of `pg`.
- [conformance.md](conformance.md): how the engine is tested against the specification.
