"""The rules of "Effects": ``PGV050`` to ``PGV057``.

An effect is a core effect or one that a package available to the manifest declares
(``processgrid.core.validator.extensions``). The effects of an agent or a process as a skill are
derived from what it calls (``processgrid.core.validator.calls``); a reference that does not resolve
contributes no effect, and a rule that would need the effects it adds is not checked. What the
environment permits needs the context **E** and is checked for the channels of the environment it
names.
"""

from collections.abc import Iterator

from processgrid.core._json import JsonValue
from processgrid.core.diagnostics import Fix, Replacement, child
from processgrid.core.validator.calls import calls, declared_effects, effects_of, reachable_skills
from processgrid.core.validator.context import Context
from processgrid.core.validator.deployment import checked, pointers
from processgrid.core.validator.extensions import (
    CORE_EFFECTS,
    MODEL_INVOKE,
    READ_ONLY_EFFECTS,
    available,
    closest,
)
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest
from processgrid.core.validator.values import member, spec_of, text


def _strings(value: JsonValue) -> list[str]:
    return [str(item) for item in value] if isinstance(value, list) else []


def _named(manifest: Manifest) -> Iterator[tuple[str, str]]:
    """Yield every effect that ``manifest`` names, with its pointer."""
    spec = spec_of(manifest)
    if manifest.kind == "Skill":
        for index, effect in enumerate(declared_effects(manifest)):
            yield f"/spec/effects/{index}", effect
    elif manifest.kind == "Agent":
        approvals = member(spec, "policy").get("approvals")
        for index, approval in enumerate(approvals if isinstance(approvals, list) else []):
            yield f"/spec/policy/approvals/{index}/effect", str(text(approval, "effect"))
    elif manifest.kind == "Environment":
        effects = member(spec, "effects")
        for name in ("allow", "deny"):
            for index, effect in enumerate(_strings(effects.get(name))):
                yield f"/spec/effects/{name}/{index}", effect


@rule("PGV050")
def effect_undeclared(context: Context) -> Iterator[Finding]:
    """Report an effect that is neither a core effect nor declared by an available package."""
    for manifest in context.manifests:
        declared = available(context, manifest, "effects")
        if declared is None:
            continue
        known = [*CORE_EFFECTS, *sorted(declared)]
        for pointer, effect in _named(manifest):
            if effect in known:
                continue
            nearest = closest(effect, known)
            description = f"Use a declared effect: {', '.join(known)}."
            yield Finding(
                source=manifest.source,
                pointer=pointer,
                message=f"'{effect}' is neither a core effect nor declared by an available"
                " package.",
                fix=Fix(description, None if nearest is None else Replacement(pointer, nearest)),
            )


def _add(manifest: Manifest, missing: list[str], description: str) -> Fix:
    """Return the fix that adds ``missing`` to the effects of the skill ``manifest``."""
    value: list[object] = [*declared_effects(manifest), *missing]
    return Fix(description, Replacement("/spec/effects", [str(e) for e in value]))


@rule("PGV051")
def prompt_without_model_invoke(context: Context) -> Iterator[Finding]:
    """Report a prompt skill that does not declare ``model.invoke``."""
    for manifest in context.manifests:
        implementation = member(spec_of(manifest), "implementation")
        if manifest.kind != "Skill" or implementation.get("kind") != "prompt":
            continue
        if MODEL_INVOKE not in declared_effects(manifest):
            yield Finding(
                source=manifest.source,
                pointer="/spec/effects",
                message=f"A prompt skill calls a model but does not declare '{MODEL_INVOKE}'.",
                fix=_add(manifest, [MODEL_INVOKE], f"Add '{MODEL_INVOKE}' to effects."),
            )


@rule("PGV052")
def composite_effects_undeclared(context: Context) -> Iterator[Finding]:
    """Report the effects of the elements of a composite skill that it does not declare."""
    for manifest in context.manifests:
        implementation = member(spec_of(manifest), "implementation")
        if manifest.kind != "Skill" or implementation.get("kind") != "composite":
            continue
        declared = declared_effects(manifest)
        found: set[str] = set()
        for callee in calls(context, manifest):
            if callee is not None:
                found |= effects_of(context, callee).effects
        missing = sorted(found - set(declared))
        if missing:
            listed = ", ".join(f"'{effect}'" for effect in missing)
            yield Finding(
                source=manifest.source,
                pointer="/spec/effects",
                message=f"The effects {listed} of the elements are not declared.",
                fix=_add(manifest, missing, f"Add {listed} to effects."),
            )


@rule("PGV053")
def allowed_and_denied(context: Context) -> Iterator[Finding]:
    """Report an effect that is both in the ``allow`` and in the ``deny`` of an environment."""
    for manifest in context.manifests:
        if manifest.kind != "Environment":
            continue
        effects = member(spec_of(manifest), "effects")
        allowed = set(_strings(effects.get("allow")))
        for index, effect in enumerate(_strings(effects.get("deny"))):
            if effect in allowed:
                yield Finding(
                    source=manifest.source,
                    pointer=f"/spec/effects/deny/{index}",
                    message=f"'{effect}' is both allowed and denied.",
                    fix=f"Remove '{effect}' from one of the lists.",
                )


def permitted(environment: Manifest, effect: str) -> bool:
    """Whether ``environment`` permits ``effect``: in its ``allow`` if it has one, not denied."""
    effects = member(spec_of(environment), "effects")
    allowed = effects.get("allow")
    if isinstance(allowed, list) and effect not in allowed:
        return False
    return effect not in _strings(effects.get("deny"))


@rule("PGV054", needs=["environment"])
def effect_not_permitted(context: Context) -> Iterator[Finding]:
    """Report a skill reachable from a channel of the environment with an effect it denies."""
    for environment in checked(context):
        for pointer in pointers(context, environment):
            target = pointer.target
            for skill in reachable_skills(context, target) if target is not None else ():
                for effect in declared_effects(skill):
                    if not permitted(environment, effect):
                        yield Finding(
                            source=environment.source,
                            pointer=pointer.pointer,
                            message=f"'{skill.name}', reachable from '{pointer.name}', has the"
                            f" effect '{effect}', which the environment does not permit.",
                            fix=f"Allow '{effect}' in the environment, or point the channel to a"
                            " version that does not need it.",
                        )


@rule("PGV055", severity="warning")
def approval_never_applies(context: Context) -> Iterator[Finding]:
    """Report an approval of an agent for an effect that none of its skills or guardrails has.

    An agent with a skill or guardrail that does not resolve is not checked: what it names could
    have the effect.
    """
    for manifest in context.manifests:
        if manifest.kind != "Agent":
            continue
        found: set[str] = set()
        complete = True
        for callee in calls(context, manifest):
            effects = effects_of(context, callee) if callee is not None else None
            complete = complete and effects is not None and effects.complete
            found |= effects.effects if effects is not None else set()
        for pointer, effect in _named(manifest) if complete else ():
            if effect not in found:
                yield Finding(
                    source=manifest.source,
                    pointer=pointer,
                    message=f"No skill of the agent has the effect '{effect}'; the approval never"
                    " applies.",
                    fix=f"Remove '{effect}' from approvals, or check the list of skills.",
                )


def _metric_skills(context: Context, suite: Manifest, kind: str) -> Iterator[tuple[str, Manifest]]:
    """Yield the pointer of the ``uses`` of each metric of the class ``kind``, and its skill."""
    metrics = member(spec_of(suite), "metrics")
    for metric in metrics:
        if member(metrics, metric).get("class") == kind:
            at = child(child("/spec/metrics", metric), "uses")
            skill = context.target(suite, at)
            if skill is not None:
                yield at, skill


def _read_only_positions(context: Context, manifest: Manifest) -> Iterator[tuple[str, Manifest]]:
    if manifest.kind == "Trigger":
        skill = context.target(manifest, "/spec/source/uses")
        if skill is not None:
            yield "/spec/source/uses", skill
    elif manifest.kind == "EvalSuite":
        yield from _metric_skills(context, manifest, "model-judged")


@rule("PGV056")
def changing_effect(context: Context) -> Iterator[Finding]:
    """Report a skill that may change nothing outside the engine but declares an effect that may."""
    for manifest in context.manifests:
        for pointer, skill in _read_only_positions(context, manifest):
            for effect in declared_effects(skill):
                if effect not in READ_ONLY_EFFECTS:
                    yield Finding(
                        source=manifest.source,
                        pointer=pointer,
                        message=f"'{skill.name}' has the effect '{effect}', which may change"
                        " something outside the engine.",
                        fix="Use a skill whose effects are read-only.",
                    )


@rule("PGV057")
def deterministic_metric_effects(context: Context) -> Iterator[Finding]:
    """Report the skill of a deterministic metric that declares an effect."""
    for manifest in context.manifests:
        if manifest.kind != "EvalSuite":
            continue
        for pointer, skill in _metric_skills(context, manifest, "deterministic"):
            effects = declared_effects(skill)
            if effects:
                listed = ", ".join(f"'{effect}'" for effect in effects)
                yield Finding(
                    source=manifest.source,
                    pointer=pointer,
                    message=f"The metric skill '{skill.name}' is deterministic but has the effects"
                    f" {listed}.",
                    fix="Use a skill that only computes, or make the metric model-judged.",
                )
