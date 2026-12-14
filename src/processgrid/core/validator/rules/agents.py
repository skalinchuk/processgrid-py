"""The rules of agents in "Further rules of skills and agents": ``PGV094``, but ``PGV095``.

``PGV095`` needs the context **N**, the currencies this engine can account cost in, and is not
checked: the cost of a model call is accounted from what its provider reports, through the adapter
that the runtime embedding the core is given, so the core cannot tell which currencies it can
account in.
"""

from collections.abc import Iterator

from processgrid.core.validator.context import Context
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.values import spec_of


@rule("PGV094")
def skill_listed_twice(context: Context) -> Iterator[Finding]:
    """Report an entry of the ``skills`` of an agent whose name an earlier entry lists."""
    for manifest in context.manifests:
        skills = spec_of(manifest).get("skills")
        if manifest.kind != "Agent" or not isinstance(skills, list):
            continue
        seen: set[str] = set()
        for index, entry in enumerate(skills):
            name = str(entry).split("@", 1)[0]
            if name in seen:
                yield Finding(
                    source=manifest.source,
                    pointer=f"/spec/skills/{index}",
                    message=f"'{name}' is listed more than once.",
                    fix=f"Keep one entry for '{name}'.",
                )
            seen.add(name)
