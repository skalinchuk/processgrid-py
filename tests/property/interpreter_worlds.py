"""Valid processes of every kind of step, nested in each other, drawn for the interpreter.

``draw_world(choose)`` draws a process ``analysis`` with the skills, the agents and the child
process that it calls. ``choose`` makes every choice, so that Hypothesis can draw and shrink it
(``st.randoms(use_true_random=False)``). Every process passes static validation, which a property
of its own checks (``test_interpreter_runs``), and can run into every way out that a process has:

- a step leads to the next one, or by a case of a ``branch`` or its ``onError`` to a later one; a
  ``branch`` may lead back to a skill whose output it reads, which is a loop that waits;
- a ``map`` and a ``parallel`` hold graphs of the same sort, up to three levels of them;
- the values are whole numbers, read from the input, the state, the steps that are certain to have
  ended and the items of the enclosing maps; a division fails when its divisor is 0, an assignee
  that is computed is not always a principal, and a title can be empty.
"""

from dataclasses import dataclass, field
from random import Random

from tests.unit.interpreter.runs import graph, manifest, pin, process

from processgrid.core._json import JsonObject, JsonValue

VALUE: JsonObject = {
    "type": "object",
    "properties": {"v": {"type": "integer"}},
    "required": ["v"],
    "additionalProperties": False,
}
"""The type of what every step, agent, skill and process takes and gives: one whole number."""
VERDICT: JsonObject = {
    "type": "object",
    "properties": {"pass": {"type": "boolean"}, "reason": {"type": "string"}},
    "required": ["pass"],
    "additionalProperties": False,
}
INPUT: JsonObject = {
    "type": "object",
    "properties": {
        "x": {"type": "integer"},
        "name": {"type": "string"},
        "list": {"type": "array", "items": {"type": "integer"}},
    },
    "required": ["x", "name", "list"],
    "additionalProperties": False,
}
STATE: JsonObject = {
    "type": "object",
    "properties": {"n": {"type": "integer"}, "flag": {"type": "boolean"}},
    "required": ["n", "flag"],
    "additionalProperties": False,
}
EFFECTS: dict[str, frozenset[str]] = {
    "weigh": frozenset(),
    "notify": frozenset({"message.send"}),
    "store": frozenset({"message.send", "database.write"}),
    "screen": frozenset({"database.read"}),
    "vet": frozenset(),
}
"""The effects of every skill: three that a step or a model calls, and two guardrails."""
TOOLS = ("weigh", "notify", "store")
GUARDRAILS = ("screen", "vet")
AGENTS = ("classify", "answer")
CHILD = "recheck"
"""The process that the subprocess steps start."""
BRANCHES = ("b", "aB", "ab", "a", "c")
"""Names of branches, not in the order of their code points."""
CORE_ERRORS = ("unavailable", "timeout", "output-invalid", "execution-failed")
DECLARED = "rejected"
"""The error type that the process declares."""
SIGNALS = ("go", "hold")
EXITS_LOOP = 3
"""A loop is left when the skill it reads gives this number or a greater one."""
DEPTH = 3
STEPS = 14
"""The most steps of a process, besides the last ones of each graph."""
LEAVES = (
    "skill",
    "skill",
    "agent",
    "agent",
    "subprocess",
    "wait",
    "wait",
    "human",
    "set",
    "branch",
)
HOLDERS = ("map", "parallel")


@dataclass(frozen=True)
class World:
    """A process with everything it calls, and the input of a run of it."""

    manifests: list[JsonObject]
    pins: list[JsonObject]
    input: JsonObject
    steps: dict[str, JsonObject]
    """Every step of the process by its identifier, which is unique in the process."""
    policies: dict[str, JsonObject]
    """The policy of every agent by its name."""


def _skill(name: str) -> JsonObject:
    spec: JsonObject = {
        "description": "Measures.",
        "input": VALUE,
        "output": VERDICT if name in GUARDRAILS else VALUE,
        "effects": list[JsonValue](sorted(EFFECTS[name])),
        "implementation": {
            "kind": "code",
            "runtime": "python",
            "function": name,
            "artifact": {
                "digest": "sha256:" + "0" * 64,
                "name": "lab-skills",
                "version": "1.0.0",
                "module": "lab.skills",
            },
        },
    }
    return manifest("Skill", name, spec)


def _agent(choose: Random, name: str) -> JsonObject:
    wanted = [e for e in ("message.send", "database.write", "database.read") if _one_in(choose, 2)]
    policy: JsonObject = {
        "maxTurns": choose.choice([1, 2, 3, 4, 4]),
        "approvals": [{"effect": effect} for effect in wanted],
        "guardrails": [
            {
                "uses": f"{choose.choice(GUARDRAILS)}@^1",
                "check": choose.choice(("input", "output")),
            }
            for _ in range(choose.choice([0, 0, 1, 2, 3]))
        ],
    }
    if _one_in(choose, 4):
        cost: JsonObject = {"amount": choose.randint(0, 30), "currency": "EUR"}
        policy["budget"] = {"tokens": choose.randint(0, 90), "cost": cost}
    spec: JsonObject = {
        "description": "Answers.",
        "model": {"connection": "model"},
        "instructions": "Answer with a number.",
        "input": VALUE,
        "output": VALUE,
        "skills": [f"{tool}@^1" for tool in TOOLS if not _one_in(choose, 4)],
        "policy": policy,
    }
    return manifest("Agent", name, spec)


def _one_in(choose: Random, count: int) -> bool:
    return choose.randint(1, count) == 1


@dataclass(frozen=True)
class _Place:
    """What the expressions of a step can read."""

    outputs: dict[str, str]
    """The steps that are certain to have completed, each with a whole number of its output."""
    items: tuple[str, ...] = ()
    """The names of the items of the enclosing maps."""


@dataclass
class _Writer:
    choose: Random
    stateful: bool
    steps: dict[str, JsonObject] = field(default_factory=dict[str, JsonObject])
    graphs: int = 0

    # --- Expressions -----------------------------------------------------------------------------

    def number(self, place: _Place) -> str:
        """Return an expression of a whole number, without its ``${ }``."""
        read = ["input.x", "size(input.list)", *place.items, *place.items, *place.outputs.values()]
        if self.stateful:
            read += ["state.n", "state.n"]
        found = self.choose.choice(read)
        match self.choose.randint(0, 15):
            case 0 | 1 | 2:
                return f"{found} + 1"
            case 3:
                return f"6 / {found}"
            case _:
                return found

    def condition(self, place: _Place) -> str:
        if self.stateful and _one_in(self.choose, 3):
            return "${ state.flag }"
        return f"${{ {self.number(place)} > {self.choose.randint(0, 2)} }}"

    def value(self, place: _Place) -> JsonObject:
        """Return a value of the type ``VALUE``."""
        return {"v": f"${{ {self.number(place)} }}"}

    # --- Graphs ----------------------------------------------------------------------------------

    def graph(self, place: _Place, depth: int) -> JsonObject:
        """Return a graph whose steps read what ``place`` gives, and those before them."""
        choose = self.choose
        prefix, count = f"g{self.graphs}", choose.randint(1, 5 if depth == 0 else 2)
        self.graphs += 1
        names = [f"{prefix}s{index}" for index in range(count)]
        kinds = [self._kind(depth) for _ in names]
        if count > 1 and _one_in(choose, 3):
            kinds[-2:] = ["skill", "branch"]  # which can be a loop
        last, failing = f"{prefix}done", f"{prefix}fail"
        steps: JsonObject = {}
        # The steps that are certain to have completed, by each edge that leads to a step.
        arriving: dict[str, list[dict[str, str]]] = {name: [] for name in [*names, last, failing]}
        arriving[names[0]].append(place.outputs)
        for index, (name, kind) in enumerate(zip(names, kinds, strict=True)):
            before = _certain(arriving[name])
            here = _Place(before, place.items)
            later = [*names[index + 1 :], last]
            step, output = self._step(kind, here, depth)
            self.steps[name] = step
            if kind == "branch":
                loops = [s for s in names[:index] if s in before and self._is(s, "skill")]
                self._route(step, here, later, loops)
                targets = {str(step["default"])}
                cases = step["cases"]
                assert isinstance(cases, list)
                targets |= {str(case["next"]) for case in cases if isinstance(case, dict)}
                for target in targets - set(loops):
                    arriving[target].append(before)
            else:
                step["next"] = later[0]
                read = {} if output is None else {name: output.format(f"steps.{name}.output")}
                arriving[later[0]].append({**before, **read})
                if kind != "set":
                    self._handle(step, name, [*later, failing], arriving, before)
            steps[name] = step
        ending = _Place(_certain(arriving[last]), place.items)
        steps[last] = {"kind": "end", "output": self.value(ending)}
        if arriving[failing]:
            end = _Place(_certain(arriving[failing]), place.items)
            steps[failing] = {"kind": "end", "fail": self._failure(f"${{ {self.number(end)} }}")}
        for name in (last, failing):
            ended = steps.get(name)
            if isinstance(ended, dict):
                self.steps[name] = ended
        return graph(steps)

    def _is(self, step: str, kind: str) -> bool:
        return self.steps[step]["kind"] == kind

    def _kind(self, depth: int) -> str:
        choose = self.choose
        if depth < DEPTH and len(self.steps) < STEPS and _one_in(choose, 3):
            return choose.choice(HOLDERS)
        kind = choose.choice(LEAVES)
        return "wait" if kind == "set" and not self.stateful else kind

    def _route(self, step: JsonObject, here: _Place, later: list[str], loops: list[str]) -> None:
        """Give a branch its cases; the first leads back to one of ``loops``, if there is one."""
        choose = self.choose
        cases: list[JsonValue] = []
        if loops and not _one_in(choose, 4):
            back = choose.choice(loops)
            when = f"${{ steps.{back}.output.v < {EXITS_LOOP} }}"
            cases.append({"when": when, "next": back})
        for _ in range(choose.randint(0 if cases else 1, 2)):
            cases.append({"when": self.condition(here), "next": choose.choice(later)})
        step["cases"], step["default"] = cases, later[0]

    def _failure(self, message: str) -> JsonObject:
        failure: JsonObject = {"error": DECLARED}
        if _one_in(self.choose, 2):
            failure["message"] = message
        return failure

    def _handle(
        self,
        step: JsonObject,
        name: str,
        later: list[str],
        arriving: dict[str, list[dict[str, str]]],
        before: dict[str, str],
    ) -> None:
        """Give the step an ``onError`` or none: a later step, or a typed failure."""
        match self.choose.randint(0, 3):
            case 0:
                target = self.choose.choice(later)
                step["onError"] = target
                arriving[target].append(before)
            case 1:
                step["onError"] = self._failure(f"Because of ${{ steps.{name}.error.type }}")
            case _:
                pass

    # --- Steps -----------------------------------------------------------------------------------

    def _step(self, kind: str, here: _Place, depth: int) -> tuple[JsonObject, str | None]:
        """Return a step without its routes, and how a whole number is read from its output."""
        step: JsonObject = {"kind": kind}
        output: str | None = "{}.v"
        match kind:
            case "skill" | "agent" | "subprocess":
                uses = {"skill": TOOLS, "agent": AGENTS, "subprocess": (CHILD,)}[kind]
                step["uses"] = f"{self.choose.choice(uses)}@^1"
                step["with"] = self.value(here)
                if kind == "subprocess" and _one_in(self.choose, 3):
                    step["mode"] = "detached"
                    output = "size({}.runId)"
                if _one_in(self.choose, 2):
                    step["retry"] = self._retry()
            case "map":
                output = self._map(step, here, depth)
            case "parallel":
                output = self._parallel(step, here, depth)
            case "wait":
                output = self._wait(step, here)
            case "human":
                self._human(step, here)
            case "set":
                step["assign"] = self._assign(here)
                output = None
            case _:
                output = None
        timed = kind not in {"human", "set", "branch"} and "timeout" not in step
        if timed and _one_in(self.choose, 2):
            step["timeout"] = "5m"
        return step, output

    def _retry(self) -> JsonObject:
        retry: JsonObject = {"maxAttempts": self.choose.randint(1, 3)}
        if _one_in(self.choose, 2):
            retry["backoff"] = {"delay": "2s", "multiplier": 3, "maxDelay": "5s"}
        if _one_in(self.choose, 3):
            retry["retryOn"] = [self.choose.choice(CORE_ERRORS)]
        return retry

    def _assign(self, here: _Place) -> JsonObject:
        number, flag = f"${{ {self.number(here)} }}", self.condition(here)
        options: list[JsonObject] = [{"n": number}, {"flag": flag}, {"n": number, "flag": flag}]
        return self.choose.choice(options)

    def _map(self, step: JsonObject, here: _Place, depth: int) -> str:
        lists = ["input.list", "input.list", f"input.list.filter(e, e != {self.number(here)})"]
        step["items"] = f"${{ {self.choose.choice(lists)} }}"
        step["concurrency"] = self.choose.choice([1, 2, 3, "unbounded"])
        name = "item"
        if here.items or _one_in(self.choose, 2):
            name = f"item{depth}"
            step["as"] = name
        step["body"] = self.graph(_Place(here.outputs, (*here.items, name)), depth + 1)
        return "size({})"

    def _parallel(self, step: JsonObject, here: _Place, depth: int) -> str | None:
        names = self.choose.sample(BRANCHES, self.choose.randint(2, 3))
        first = _one_in(self.choose, 2)
        if first or _one_in(self.choose, 2):
            step["join"] = "first" if first else "all"
        step["branches"] = {name: self.graph(here, depth + 1) for name in names}
        # The output of the join "first" is a union, which no expression can read.
        return None if first else f"{{}}.{names[0]}.v"

    def _wait(self, step: JsonObject, here: _Place) -> str | None:
        match self.choose.randint(0, 4):
            case 0:
                step["until"] = {"type": "duration", "duration": "30s"}
            case 1:
                step["until"] = {"type": "timestamp", "timestamp": "2026-03-02T08:00:00.500+01:00"}
            case 2:
                # Nothing from outside makes a condition hold, so the wait always has an end.
                step["until"] = {"type": "condition", "condition": self.condition(here)}
                step["timeout"] = "10m"
            case choice:
                until: JsonObject = {"type": "signal", "signal": self.choose.choice(SIGNALS)}
                step["until"] = until
                if choice == 3:
                    until["payload"] = VALUE
                    return "{}.v"
        return None

    def _human(self, step: JsonObject, here: _Place) -> None:
        assignees = [["user:kim"], ["group:lab", "user:kim"], ["${ 'user:' + input.name }"]]
        step["title"] = self.choose.choice(["Look", "${ input.name }", "Look ${ input.x }"])
        if _one_in(self.choose, 2):
            step["instructions"] = f"${{ {self.number(here)} }}"
        step["form"] = VALUE
        step["assignees"] = list[JsonValue](self.choose.choice(assignees))
        if _one_in(self.choose, 2):
            step["dueIn"] = "1h"
        actions: list[JsonObject] = [
            {"action": "fail"},
            {"action": "complete", "answer": self.value(here)},
            {
                "action": "escalate",
                "timeout": "2h",
                "assignees": list[JsonValue](self.choose.choice(assignees)),
            },
        ]
        if not _one_in(self.choose, 3):
            step["timeout"] = "1h"
            step["onTimeout"] = self.choose.choice(actions)


def _certain(arriving: list[dict[str, str]]) -> dict[str, str]:
    """Return what every edge that arrives at a step is certain of."""
    first, *rest = arriving
    return {name: read for name, read in first.items() if all(name in other for other in rest)}


def draw_world(choose: Random) -> World:
    """Draw a process, what it calls, and the input of a run (see the module)."""
    stateful = not _one_in(choose, 4)
    writer = _Writer(choose, stateful)
    body = writer.graph(_Place({}), 0)
    members: JsonObject = {"errors": {DECLARED: {"description": "Rejected."}}}
    if stateful:
        members["state"] = STATE
        members["initialState"] = {
            "n": choose.choice(["${ input.x }", "${ input.x }", 0, 1, 2, "${ 6 / input.x }"]),
            "flag": False,
        }
    steps = body["steps"]
    assert isinstance(steps, dict)
    analysis = process(steps, members, input_type=INPUT, output_type=VALUE)
    child = process(
        {"done": {"kind": "end", "output": {"v": 1}}}, input_type=VALUE, output_type=VALUE
    )
    child["metadata"] = {"name": CHILD, "version": "1.0.0"}
    agents = {name: _agent(choose, name) for name in AGENTS}
    given: JsonObject = {
        "x": choose.randint(0, 3),
        "name": choose.choice(["kim", "kim", "lee", "", "no body"]),
        "list": [choose.randint(0, 3) for _ in range(choose.randint(0, 4))],
    }
    return World(
        manifests=[analysis, child, *map(_skill, EFFECTS), *agents.values()],
        pins=[
            *(pin(name) for name in EFFECTS),
            *(pin(name, kind="Agent") for name in AGENTS),
            pin(CHILD, kind="Process"),
        ],
        input=given,
        steps=writer.steps,
        policies={name: _policy(agent) for name, agent in agents.items()},
    )


def _policy(agent: JsonObject) -> JsonObject:
    spec = agent["spec"]
    assert isinstance(spec, dict)
    policy = spec["policy"]
    assert isinstance(policy, dict)
    return policy
