# The embedded engine

`processgrid.Engine` runs processes inside a Python program: it loads packages, starts runs, waits for their results and takes what people and other programs tell them. `processgrid.sync.Engine` is the same engine for a program without an event loop. Every block below is run by the tests of this repository, in that order.

The runs of an engine live in the memory of the program, and its timers in the program's event loop: when the program ends, so do they. There is no durable store and no public API to take a run up again. The engine starts no run by itself (triggers never fire) and calls no model unless it is given a `ModelProvider`.

## The package of this page

A package with an agent that reviews a label, a person who corrects it when the agent doubts it, and a process that waits for a signal from a scale:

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

The agent names a connection `desk-model`, which the package defines and its environment binds:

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

<!-- test: file desk/processes/weigh.yaml -->
```yaml
apiVersion: processgrid/v1alpha1
kind: Process
metadata: {name: weigh, version: 1.0.0}
spec:
  input: {type: object, additionalProperties: false}
  output: {type: number}
  errors:
    empty-scale:
      description: The scale weighed nothing.
  start: scale
  steps:
    scale:
      kind: wait
      until:
        type: signal
        signal: weighed
        payload:
          type: object
          properties: {grams: {type: number}}
          required: [grams]
          additionalProperties: false
      next: check
    check:
      kind: branch
      cases:
        - when: ${ steps.scale.output.grams > 0.0 }
          next: done
      default: empty
    done: {kind: end, output: "${ steps.scale.output.grams }"}
    empty:
      kind: end
      fail: {error: empty-scale, message: The scale weighed nothing.}
```

## Making an engine

```python
import asyncio

from processgrid import Engine


async def main() -> None:
    async with Engine() as engine:
        await engine.load("desk")
        run = await engine.start("weigh")
        await engine.signal(run, "weighed", {"grams": 12.5})
        print(repr(await engine.result(run)))


asyncio.run(main())
```

<!-- test: output -->
```text
Decimal('12.5')
```

Every method of `Engine` is awaited, in one event loop: the first that the engine is used in. `async with` closes the engine at the end of the block; `close()` does the same, and a run that has not ended by then never will.

`Engine()` takes only keyword arguments, each an adapter of a port (`processgrid.ports`); without them it uses those of `processgrid.adapters.memory`:

| Argument | What it is | By default |
|---|---|---|
| `models` | a `ModelProvider`, which calls the models of agents and prompt skills | none: an agent or a prompt skill cannot run |
| `secrets` | a `SecretStore`, where the values of secrets are | `EnvironmentSecrets`: a secret `lab/api-key` is the variable `LAB_API_KEY` |
| `executors` | `SkillExecutor`s, which run skills that the engine does not run itself, such as those of other runtimes | none |
| `groups` | the groups each user is in, `{"user:ada": ["group:technicians"]}` | none |
| `store` | a `StateStore`, which keeps the histories of runs | `MemoryStore`, in the memory of the program |
| `timers` | a `Timers`, which wakes the runs that wait | `MemoryTimers`, on the clock of the system |
| `telemetry` | a `Telemetry`, told every event with its payloads reduced | none |
| `redeliver_after` | how long a skill or a model has to answer before the same call is made again | 15 minutes, doubled each time |

A skill or a model that does not answer within `redeliver_after` is called again with the same idempotency key, beside the first call; the first answer counts. A skill that takes longer has to expect a second call.

## The same without an event loop

`processgrid.sync.Engine` takes the same arguments and has the same methods, which return when their work is done. It runs the asynchronous engine on an event loop of its own, in a thread of its own, so it can be used from any thread, also one in which an event loop runs already, such as a notebook: the call then holds up that loop until it returns. The rest of this page uses it.

```python
from processgrid.sync import Engine

with Engine() as engine:
    engine.load("desk")
    run = engine.start("weigh")
    engine.signal(run, "weighed", {"grams": 3.5})
    print(engine.result(run))
```

<!-- test: output -->
```text
3.5
```

## Loading a package

`load(package, *, environment=None, skills=())` reads the package in the directory `package`, validates it and makes it ready to run. The packages that it depends on are read from the directories of their names beside it. It raises:

- `InvalidPackageError`, with the `diagnostics` of the specification, when the package is not valid; nothing of it runs;
- `PathError`, when there is no package to read.

`environment` names the `Environment` manifest of the package whose connections, principals and allowed effects the runs have; it may be left out when the package has one or none. `skills` are functions decorated with `@skill` ([skills.md](skills.md)), which become skills of the package.

## Runs

`start(process, input=None)` starts a run and returns its identifier. The process is named `name`, `package/name` or `name@version`; of several versions the highest is taken. The input is JSON data of the input type of the process: `None`, `bool`, `int`, `float`, `str`, lists and dictionaries; `None` is the empty object for a process whose input type does not take `null`. It raises:

- `InvalidInputError` when the input is not of the input type; no run is started;
- `InvalidPackageError` when this engine cannot run the process, with diagnostics that say what is missing: a model, a secret, a binding in the environment, the runtime of a skill;
- `LookupError` when no package that was loaded has the process.

`result(run)` waits for the end of the run and returns its output, a copy that is the caller's. A number with a fraction is a `decimal.Decimal`, whether it was given as a `float` or not. A run that failed raises `RunFailedError`, whose `error` is a `TypedError` with the `type`, the `message` and the `payload` of the failure; a run that was cancelled raises `RunCancelledError`, with its `reason`:

```python
from processgrid import RunFailedError
from processgrid.sync import Engine

with Engine() as engine:
    engine.load("desk")
    run = engine.start("weigh")
    engine.signal(run, "weighed", {"grams": 0})
    try:
        engine.result(run)
    except RunFailedError as failure:
        print(failure.error.type, "-", failure.error.message)
```

<!-- test: output -->
```text
empty-scale - The scale weighed nothing.
```

The other methods of a run:

| Method | What it does |
|---|---|
| `signal(run, name, payload=ABSENT, *, by=None)` | sends a signal; `False` when the run has ended. A payload that is not JSON data raises `ValueError`, and the run goes on |
| `cancel(run, *, reason=None, by=None)` | asks the run to be cancelled; `False` when it has ended |
| `settled(run)` | waits until the run has ended or goes no further unless somebody acts on it |
| `history(run)` | the events of the run, with their payloads reduced as its environment says |

`by` is a principal, such as `user:ada`. A failure inside the engine that stops it from going on with a run raises `EngineError`.

## People

A `human` step creates a task and waits for its answer. `settled` returns once the run waits for people; `tasks(run)` then lists the open tasks of the run and of the runs it started, each a `Task` with its `step`, `title`, `instructions`, `form` (the JSON Schema of the answer) and `assignees`. `answer_task(task, answer, *, by)` answers one: `by` must be an assignee (or a member of an assignee group, by the `groups` of the engine), or the user who claimed it. An answer that is refused raises `TaskError` and leaves the task open.

The reviewer of this package calls a model. The engine is given `ScriptedModels`, which replays recorded responses in place of a model:

```python
from processgrid.adapters.memory import RecordedModelResponse, ScriptedModels
from processgrid.sync import Engine

doubt = RecordedModelResponse(caller="reviewer", output={"legible": False})
with Engine(models=ScriptedModels([doubt])) as engine:
    engine.load("desk")
    run = engine.start("check-label", {"label": "S-1 / SO1L"})
    engine.settled(run)
    [task] = engine.tasks(run)
    print(task.step, "-", task.title, "-", task.assignees)
    engine.answer_task(task, {"label": "S-1 / SOIL"}, by="group:technicians")
    print(engine.result(run))
```

<!-- test: output -->
```text
ask - Correct the label S-1 / SO1L - ('group:technicians',)
S-1 / SOIL
```

`claim_task(task, *, by)` claims a task for a user, after which nobody else can answer it; `delegate_task(task, *, by, to)` hands a claimed task to another user.

An agent whose policy asks for an approval before a call waits for it: `approvals(run)` lists the open ones, each an `Approval` with the `skill`, its `effects` and the `arguments` of the call, and `decide_approval(approval, *, granted, by, reason=None)` decides one. The model is told the reason of a refusal.

## Models

A prompt skill or an agent calls its model through the `ModelProvider` given as `models`: a protocol with `serves(provider)`, which says whether it reaches the provider that a connection names, and `complete(request)`, which makes one call with a `ModelRequest` and returns a `ModelResponse`, with an `output` or the `tool_calls` the model asks for. No adapter to a model vendor is included, and there is no routing between models: a program that calls a real model implements `ModelProvider` itself.

`ScriptedModels` serves every provider and calls none. Each `RecordedModelResponse` names its `caller`, the agent or the prompt skill, and optionally the `turn`, `input` and `instructions` it answers; it is used once, for the first request that it fits. A request that no recording left fits fails with `execution-failed`, so a run that goes another way than the one recorded ends with a failure that says so:

```python
from processgrid import RunFailedError
from processgrid.adapters.memory import ScriptedModels
from processgrid.sync import Engine

with Engine(models=ScriptedModels()) as engine:
    engine.load("desk")
    run = engine.start("check-label", {"label": "S-2 / WATER"})
    try:
        engine.result(run)
    except RunFailedError as failure:
        print(failure.error.type)
```

<!-- test: output -->
```text
execution-failed
```

`ScriptedSkills` does the same for skills that the engine does not run itself: given in `executors`, it returns `RecordedSkillResult`s.

## Secrets

A secret is read through the `SecretStore` given as `secrets`; by default from the environment variable of its name in upper case, with `_` for every character that is not a letter or a digit (`lab/api-key` is `LAB_API_KEY`). `MemorySecrets` holds them in a dictionary. The value of a secret is replaced in everything that the engine records or reports: as it is, as Python and JSON quote it in a text, and as a URL quotes it. Other encodings of it, such as base64 or a hash, are not recognised: a skill must not return them.

## Limits of a run

- The code of a skill runs in the program itself, without isolation; the effects it declares are not enforced.
- What a skill or a model returns has at most 50,000 values (`processgrid.runtime.jsondata.VALUES`): each string, number, boolean, `null`, array and object counts. A larger result fails with `output-invalid`; an input, an answer or the data of a signal that is larger is refused.
- What cannot be recorded, such as data that is not JSON, is raised to the caller, and the run goes on.
