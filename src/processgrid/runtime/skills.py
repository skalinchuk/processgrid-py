"""Running a skill: its input, whatever implements it, and its output.

``Skills.invoke`` runs what a reference to a skill is pinned to. A ``Skill`` is run by an executor
that says it runs it, and otherwise by its implementation: the function of its code, the chain of
its elements, or one call of a model. An ``Agent`` or a ``Process`` in the place of a skill is a run
of its own, which the engine starts (``Nested``).

Every failure is a ``TypedError``: code that raises fails with ``execution-failed``, and an output
that is not JSON data, or not valid against the output type, with ``output-invalid``.

Nothing that a skill returns goes any further, into a history, a run of its own or a prompt, before
the values of the secrets in it are replaced.
"""

import asyncio
from collections.abc import Awaitable, Callable, Mapping, Sequence
from copy import deepcopy
from dataclasses import dataclass, replace
from decimal import Decimal
from typing import TypedDict, cast

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.canonical import Canonical, canonical
from processgrid.core.cel.functions import format_double
from processgrid.core.diagnostics import ABSENT
from processgrid.core.interpreter.events import RunPin
from processgrid.core.interpreter.manifests import Callee, Program
from processgrid.core.validator.calls import needs_of
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.rules.skills import PLACEHOLDER
from processgrid.core.validator.scope import element_variables, input_variables
from processgrid.core.validator.values import items, member, spec_of, text
from processgrid.ports import (
    Call,
    Connection,
    ModelConnection,
    ModelProvider,
    ModelRequest,
    ModelResponse,
    SecretStore,
    SkillExecutor,
    SkillReplay,
    SkillRequest,
    ToolCall,
    TypedError,
    Usage,
)
from processgrid.runtime.code import CodeError, load_function
from processgrid.runtime.conversation import connection_to, prompt_request
from processgrid.runtime.deployment import Bindings, Content, Deployment, bind, connection_secrets
from processgrid.runtime.expressions import evaluated
from processgrid.runtime.failures import describe
from processgrid.runtime.functions import SkillCode, call_function, in_thread
from processgrid.runtime.jsondata import NotJsonError, copied, json_data
from processgrid.runtime.redaction import Redactor
from processgrid.runtime.redelivery import Redelivery


@dataclass(frozen=True, slots=True)
class Place:
    """Where a skill is called: the run's program and deployment, and the connections there."""

    program: Program
    deployment: Deployment
    bindings: Bindings


@dataclass(frozen=True, slots=True)
class Invocation:
    """One call of a skill: its input, its idempotency key and the attempt."""

    input: JsonValue
    key: str
    attempt: int = 1


def pinned_manifest(program: Program, pin: RunPin) -> Manifest:
    """Return the manifest of ``pin``, one that a command of the run names."""
    wanted = (pin.kind, pin.package, pin.name, pin.version)
    return next(
        m for m in program.context.manifests if (m.kind, m.root, m.name, str(m.version)) == wanted
    )


type Nested = Callable[[Place, RunPin, Invocation], Awaitable[JsonValue]]
"""Runs an agent or a process that stands in the place of a skill, and returns its output."""


def as_json(value: object, what: str) -> JsonValue:
    """Return ``value``, the output of ``what``, as JSON data; ``output-invalid`` if it is none."""
    try:
        return json_data(value)
    except NotJsonError as problem:
        raise TypedError(
            "output-invalid", f"The output of {what} is not JSON data: it holds {problem}."
        ) from None


def _replays(executor: SkillExecutor | None) -> bool:
    return isinstance(executor, SkillReplay) and bool(executor.replays)


def _prompt_text(value: JsonValue) -> str:
    """Return the text that a variable of a prompt puts in the place of a placeholder."""
    match value:
        case str():
            return value
        case bool():
            return "true" if value else "false"
        case int():
            return str(value)
        case Decimal():
            return format_double(float(value))
        case _:
            form = canonical(value)
            if not isinstance(form, Canonical):
                raise TypedError(
                    "execution-failed", "A variable holds a number with no exact text."
                )
            return form.data.decode()


class _Call(TypedDict):
    name: str
    arguments: JsonValue


class _Usage(TypedDict):
    input_tokens: int
    output_tokens: int
    cost: JsonObject | None


class _Answer(TypedDict):
    """The answer of a model as one piece of JSON data."""

    output: JsonValue
    calls: list[_Call]
    usage: _Usage


class Skills:
    """Runs skills with the adapters of the engine (see the module)."""

    def __init__(
        self,
        models: ModelProvider | None,
        secrets: SecretStore,
        executors: Sequence[SkillExecutor],
        redactor: Redactor,
        redelivery: Redelivery,
    ) -> None:
        """Run skills with these adapters; ``redactor`` is told of every secret resolved."""
        self._redelivery = redelivery
        self._models = models
        self._secrets = secrets
        self._executors = executors
        self._redactor = redactor
        self._functions: dict[str, SkillCode] = {}

    def executor(self, package: str, name: str) -> SkillExecutor | None:
        """Return the first executor that runs the skill ``name`` of ``package``."""
        return next((each for each in self._executors if each.runs(package, name)), None)

    def replays(self, package: str, name: str) -> bool:
        """Whether recorded results stand for the skill, so that nothing executes it."""
        return _replays(self.executor(package, name))

    async def find(self, full: str) -> str | None:
        """Return the value that the store has under the name ``full``, to see whether it does."""
        return await self._secrets.get(full)

    async def secret(self, deployment: Deployment, name: str) -> str | None:
        """Return the value of the secret ``name``, and have it replaced wherever it appears."""
        full = deployment.secret_name(name)
        value = None if full is None else await self._secrets.get(full)
        if value is not None:
            self._redactor.add(name, value)
        return value

    async def resolve(self, deployment: Deployment, bindings: Bindings) -> None:
        """Resolve every secret of ``bindings``, so that each is replaced wherever it appears."""
        for connection in bindings.values():
            for _, name in connection_secrets(connection):
                await self.secret(deployment, name)

    async def invoke(
        self, place: Place, callee: Callee, invocation: Invocation, nested: Nested
    ) -> JsonValue:
        """Run what ``callee`` is and return its output, valid and without the value of a secret."""
        pin, manifest = callee.pin, callee.manifest
        what = f"'{pin.name}'"
        try:
            if pin.kind == "Skill":
                found = await self._skill(place, callee, invocation, nested)
            else:
                found = await nested(place, pin, invocation)
            # Reading it may run code of the skill too.
            output = as_json(found, what)
        except asyncio.CancelledError:
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                raise
            raise TypedError("execution-failed", f"The code of {what} cancelled itself.") from None
        except BaseException as failure:
            # The cause is left out: its text may hold a secret.
            raise describe(failure) from None
        if not place.program.admits_output(manifest, output):
            raise TypedError("output-invalid", f"The output of {what} is not of its output type.")
        clean = self._redactor.value(output)
        if clean != output and not place.program.admits_output(manifest, clean):
            raise TypedError(
                "output-invalid",
                f"The output of {what} is not of its output type without the secret in it.",
            )
        return clean

    async def _skill(
        self, place: Place, callee: Callee, invocation: Invocation, nested: Nested
    ) -> object:
        pin, manifest = callee.pin, callee.manifest
        executor = self.executor(pin.package, pin.name)
        if executor is not None:
            return await self._executor_run(executor, place, callee, invocation)
        match member(spec_of(manifest), "implementation").get("kind"):
            case "code":
                return await self._code(place, callee, invocation)
            case "composite":
                return await self._composite(place, manifest, invocation, nested)
            case "prompt":
                return await self._prompt(place, callee, invocation)
            case _:
                raise TypedError("unavailable", "This engine calls no remote skills.")

    async def _executor_run(
        self, executor: SkillExecutor, place: Place, callee: Callee, invocation: Invocation
    ) -> JsonValue:
        pin, content = callee.pin, place.deployment.content(callee.pin)
        connections = self._once(place, None if _replays(executor) else callee.manifest)

        async def deliver() -> JsonValue:
            call = Call(invocation.key, invocation.attempt, await connections())
            given = copied(invocation.input)
            return await executor.run(
                SkillRequest(pin.package, pin.name, pin.version, content.manifest, given, call)
            )

        return await self._redelivery.answer(invocation.key, deliver)

    # --- Code --------------------------------------------------------------------------------

    async def _code(self, place: Place, callee: Callee, invocation: Invocation) -> object:
        content = place.deployment.content(callee.pin)
        if content.digest != callee.pin.digest or not content.is_intact():
            raise TypedError("execution-failed", "The code is not that of the pinned skill.")
        function = content.function or await self._function(content)
        connections = self._once(place, callee.manifest)

        async def deliver() -> object:
            call = Call(invocation.key, invocation.attempt, await connections())
            return await call_function(function, invocation.input, call)

        return await self._redelivery.answer(invocation.key, deliver)

    async def _function(self, content: Content) -> SkillCode:
        """Return the function of the files of ``content``, which are verified."""
        code = member(member(content.manifest, "spec"), "implementation")
        source, name = member(code, "source"), str(code["function"])
        entry = str(source.get("file"))
        if code.get("runtime") != "python" or not source:
            raise TypedError("unavailable", "This engine runs Python source files only.")
        listed = [entry, *(str(text(each, "file")) for each in items(source, "include"))]
        files = {path: content.files[path] for path in listed}
        if content.digest not in self._functions:
            identity = content.digest.partition(":")[2]
            try:
                # Two calls may come here at once: the code of one identity is run once.
                self._functions[content.digest] = await in_thread(
                    lambda: load_function(files, entry, name, identity)
                )
            except CodeError as problem:
                raise TypedError("execution-failed", f"{problem}.") from None
        return self._functions[content.digest]

    def _once(
        self, place: Place, skill: Manifest | None
    ) -> Callable[[], Awaitable[dict[str, Connection]]]:
        """Return what gives each delivery of a call its own copy of the connections of ``skill``.

        There are none without a skill. They are resolved until that succeeds once: a store of
        secrets that hangs is asked again by the next delivery, and one that fails later fails no
        delivery that still works.
        """
        found: Mapping[str, Connection] | None = {} if skill is None else None

        async def resolved() -> dict[str, Connection]:
            nonlocal found
            if found is None and skill is not None:
                now = await self._connections(place, skill)
                found = now if found is None else found
            return deepcopy(dict(found or {}))

        return resolved

    async def _connections(self, place: Place, skill: Manifest) -> Mapping[str, Connection]:
        """Return the connections that ``skill`` declares, with their secrets resolved."""
        found: dict[str, Connection] = {}
        for local in member(spec_of(skill), "connections"):
            bound = place.bindings.get(local)
            if bound is None:
                raise TypedError("unavailable", f"The connection '{local}' is not bound.")
            secrets: dict[str, str] = {}
            for name, reference in connection_secrets(bound):
                value = await self.secret(place.deployment, reference)
                if value is None:
                    raise TypedError("unavailable", f"The secret '{reference}' is not there.")
                secrets[name] = value
            spec = spec_of(bound)
            configuration = copied(member(spec, "configuration"))
            # A copy of an object is an object.
            assert isinstance(configuration, dict)  # noqa: S101 - see above
            found[local] = Connection(bound.name, str(spec["type"]), configuration, secrets)
        return found

    # --- Composite ---------------------------------------------------------------------------

    async def _composite(
        self, place: Place, skill: Manifest, invocation: Invocation, nested: Nested
    ) -> JsonValue:
        """Run the elements in order, each with what the ones before it returned."""
        context, program = place.program.context, place.program
        implementation = member(spec_of(skill), "implementation")
        steps: JsonObject = {}
        values: dict[str, JsonValue] = {"input": invocation.input, "steps": steps}
        for index, each in enumerate(items(implementation, "steps")):
            element = each if isinstance(each, dict) else {}
            at = f"/spec/implementation/steps/{index}"
            variables = element_variables(context, skill, index)
            # An element may have resolved a secret that the output of an earlier one holds.
            given = self._redactor.value(
                evaluated(context, skill, f"{at}/with", element.get("with", {}), variables, values)
            )
            called = program.resolve(skill, f"{at}/uses")
            identifier = str(element["id"])
            if not program.admits_input(called.manifest, given):
                raise TypedError(
                    "input-invalid",
                    f"The input of the element '{identifier}' is not of the type that"
                    f" '{called.pin.name}' takes.",
                )
            names = needs_of(context, called.manifest).names()
            inner = replace(place, bindings=bind(element, names, place.bindings))
            work = Invocation(given, f"{invocation.key}/{identifier}", invocation.attempt)
            steps[identifier] = {"output": await self.invoke(inner, called, work, nested)}
        return evaluated(
            context,
            skill,
            "/spec/implementation/result",
            implementation["result"],
            element_variables(context, skill),
            values,
        )

    # --- Models ------------------------------------------------------------------------------

    async def _prompt(self, place: Place, callee: Callee, invocation: Invocation) -> JsonValue:
        skill, context = callee.manifest, place.program.context
        implementation = member(spec_of(skill), "implementation")
        written = member(implementation, "variables")
        values = evaluated(
            context,
            skill,
            "/spec/implementation/variables",
            written,
            input_variables(context, skill),
            {"input": invocation.input},
        )
        # The value of an object is an object.
        assert isinstance(values, dict)  # noqa: S101 - see above
        texts = {name: _prompt_text(values[name]) for name in values}
        template = place.deployment.content(callee.pin).text(implementation["template"])
        # A variable that reads an optional field which is absent has no value, and no text.
        prompt = PLACEHOLDER.sub(lambda match: texts.get(match.group(1), ""), template)
        # The parts of a secret may have met in the prompt.
        prompt = self._redactor.text(prompt)
        local = str(member(implementation, "model")["connection"])
        connection = self.model_connection(place, local)
        request = prompt_request(
            place.program,
            skill,
            prompt,
            connection,
            key=invocation.key,
            attempt=invocation.attempt,
        )
        response = await self.ask(request)
        if response.output is ABSENT:
            raise TypedError("output-invalid", "The model asked for a tool; a prompt has none.")
        return response.output

    def model_connection(self, place: Place, local: str) -> ModelConnection:
        """Return the model that the local name ``local`` stands for."""
        bound = place.bindings.get(local)
        if bound is None:
            raise TypedError("unavailable", f"The connection '{local}' is not bound.")
        return connection_to(bound, lambda name: self.secret(place.deployment, name))

    async def ask(self, request: ModelRequest) -> ModelResponse:
        """Call the model; its answer holds JSON data, and either an output or tool calls."""
        models = self._models
        if models is None or not models.serves(request.connection.provider):
            raise TypedError(
                "unavailable",
                f"No model provider for '{request.connection.provider}' is configured.",
            )
        # The provider may change what it is given: the history it comes from must not change.
        response = await self._redelivery.answer(
            request.key, lambda: models.complete(deepcopy(request))
        )
        asked, what = list(response.tool_calls), f"the model of '{request.caller}'"
        if (response.output is ABSENT) == (not asked):
            raise TypedError(
                "execution-failed", "The model gave neither an output nor tool calls, or both."
            )
        usage = response.usage
        # All of it is from outside, and is bounded as one piece of data.
        taken = as_json(
            {
                "output": None if asked else response.output,
                "calls": [{"name": call.name, "arguments": call.arguments} for call in asked],
                "usage": {
                    "input_tokens": usage.input_tokens,
                    "output_tokens": usage.output_tokens,
                    "cost": usage.cost,
                },
            },
            what,
        )
        # A copy has the shape of what was copied; the event that is recorded is checked whole.
        answer = cast("_Answer", taken)
        return ModelResponse(
            ABSENT if asked else answer["output"],
            tuple(ToolCall(**call) for call in answer["calls"]),
            Usage(**answer["usage"]),
        )
