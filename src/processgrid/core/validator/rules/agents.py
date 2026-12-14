"""The rules of agents in "Further rules of skills and agents": ``PGV094`` and ``PGV095``.

``PGV095`` needs the context **N**: the currencies that the engine accounts cost in are those of
``Engine.currencies`` (``processgrid.core.validator.world``). The core states none of its own: the
cost of a model call is accounted from what its provider reports, through the adapter that the
runtime embedding the core is given, so that runtime says which currencies it accounts in, and
without **N** the rule is not checked.
"""

from collections.abc import Iterator

from processgrid.core.validator.context import Context
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.values import member, spec_of, text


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


@rule("PGV095", needs=["engine"])
def currency_unsupported(context: Context) -> Iterator[Finding]:
    """Report the currency of the cost budget of an agent that the engine cannot account in.

    Only the schema of an agent has a ``policy`` with a ``budget``, so every manifest is looked at.
    """
    engine = context.engine
    if engine is None:
        return
    accounted = engine.currencies
    for manifest in context.manifests:
        cost = member(member(member(spec_of(manifest), "policy"), "budget"), "cost")
        currency = text(cost, "currency")
        if currency is not None and currency not in accounted:
            yield Finding(
                source=manifest.source,
                pointer="/spec/policy/budget/cost/currency",
                message=f"This engine cannot account cost in {currency}.",
                fix="Give the budget in a currency the engine accounts in:"
                f" {', '.join(sorted(accounted)) or 'none'}.",
            )
