"""The rules of environments of "Further rules of triggers and environments".

They are ``PGV106`` and ``PGV122``.

Both need the context **E** and are checked for the environment it names, against the policies
and processes of its package (``processgrid.core.validator.deployment``). An assignee written as an
expression is resolved when its task is created, not here.
"""

from collections.abc import Iterator

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import child
from processgrid.core.validator.context import Context
from processgrid.core.validator.deployment import checked, of_package, policies, principals
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.values import items, member, spec_of, text

LITERAL = ("user:", "group:")
"""The prefixes of an assignee written literally."""


@rule("PGV106", needs=["environment"])
def drift_without_full_payloads(context: Context) -> Iterator[Finding]:
    """Report an environment whose policy has a drift gate and that keeps payloads not in full."""
    for environment in checked(context):
        capture = member(spec_of(environment), "payloadCapture")
        full = all(capture.get(name, "full") == "full" for name in ("inputs", "outputs"))
        for policy in policies(context, environment) if not full else ():
            if "drift" in member(spec_of(policy), "gates"):
                yield Finding(
                    source=environment.source,
                    pointer="/spec/payloadCapture",
                    message=f"The drift gate of '{policy.name}' needs inputs and outputs kept in"
                    " full.",
                    fix="Set payloadCapture to full for inputs and outputs.",
                )


def assignees(graph: JsonValue, at: str) -> Iterator[tuple[str, str]]:
    """Yield every assignee of the human steps of a graph and of their escalations, with pointers.

    The steps of the bodies of ``map`` steps and of the branches of ``parallel`` steps are
    included.
    """
    steps = member(graph, "steps")
    for identifier, step in steps.items():
        here = child(child(at, "steps"), identifier)
        if text(step, "kind") == "human":
            for index, assignee in enumerate(items(step, "assignees")):
                yield f"{here}/assignees/{index}", str(assignee)
            for index, assignee in enumerate(items(member(step, "onTimeout"), "assignees")):
                yield f"{here}/onTimeout/assignees/{index}", str(assignee)
        yield from assignees(member(step, "body"), child(here, "body"))
        for name, branch in member(step, "branches").items():
            yield from assignees(branch, child(child(here, "branches"), name))


@rule("PGV122", needs=["environment"])
def assignee_unknown(context: Context) -> Iterator[Finding]:
    """Report an assignee written literally that does not exist in the environment."""
    for environment in checked(context):
        existing = principals(context, environment)
        candidates = ", ".join(sorted(existing)) or "none"
        for process in of_package(context, environment, "Process"):
            for pointer, assignee in assignees(spec_of(process), "/spec"):
                if assignee.startswith(LITERAL) and assignee not in existing:
                    yield Finding(
                        source=process.source,
                        pointer=pointer,
                        message=f"{assignee} does not exist in the environment"
                        f" '{environment.name}'.",
                        fix=f"Name an existing user or group: {candidates}.",
                    )
