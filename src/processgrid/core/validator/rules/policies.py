"""The rules of policies in "Further rules of suites and policies": ``PGV114`` to ``PGV117``.

A policy applies to the environments of its own package that it names: two policies apply to one
environment when they are of one package, or of none, and name it both.
"""

from collections.abc import Iterator

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.diagnostics import child
from processgrid.core.validator.context import Context
from processgrid.core.validator.registry import Finding, rule
from processgrid.core.validator.resolve import Manifest

DRIFT = "/spec/gates/drift"
"""Where the drift gate of a policy is."""


def _object(value: JsonValue) -> JsonObject:
    return value if isinstance(value, dict) else {}


def _list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


def _policies(context: Context) -> Iterator[Manifest]:
    return (manifest for manifest in context.manifests if manifest.kind == "Policy")


def _gates(manifest: Manifest) -> JsonObject:
    return _object(_object(manifest.value["spec"]).get("gates"))


@rule("PGV114")
def environment_named_twice(context: Context) -> Iterator[Finding]:
    """Report every name of an environment that more than one policy names."""
    named: dict[tuple[str | None, JsonValue], list[Manifest]] = {}
    for policy in _policies(context):
        for name in _list(_object(policy.value["spec"]).get("environments")):
            named.setdefault((policy.root, name), []).append(policy)
    for policy in _policies(context):
        environments = _list(_object(policy.value["spec"]).get("environments"))
        for index, name in enumerate(environments):
            others = [other.name for other in named[(policy.root, name)] if other is not policy]
            if others:
                yield Finding(
                    source=policy.source,
                    pointer=f"/spec/environments/{index}",
                    message=f"The environment '{name}' is also named by the policy '{others[0]}'.",
                    fix="Name the environment in one policy only.",
                )


@rule("PGV115")
def drift_metric_unknown(context: Context) -> Iterator[Finding]:
    """Report a metric of a ``drift`` gate that its suite does not have."""
    for policy in _policies(context):
        suite = context.target(policy, child(DRIFT, "suite"))
        if suite is None:
            continue
        metrics = sorted(_object(_object(suite.value["spec"]).get("metrics")))
        drift = _object(_gates(policy).get("drift"))
        for index, metric in enumerate(_list(drift.get("metrics"))):
            if metric not in metrics:
                yield Finding(
                    source=policy.source,
                    pointer=child(child(DRIFT, "metrics"), index),
                    message=f"The suite '{suite.name}' has no metric '{metric}'.",
                    fix=f"Name a metric of '{suite.name}': {', '.join(metrics)}.",
                )


@rule("PGV116")
def performance_without_threshold(context: Context) -> Iterator[Finding]:
    """Report a ``performance`` gate with neither ``latency`` nor ``maxErrorRate``."""
    for policy in _policies(context):
        gates = _gates(policy)
        if "performance" not in gates:
            continue
        performance = _object(gates["performance"])
        if "latency" not in performance and "maxErrorRate" not in performance:
            yield Finding(
                source=policy.source,
                pointer="/spec/gates/performance",
                message="The performance gate has no threshold.",
                fix="Add latency or maxErrorRate.",
            )


@rule("PGV117")
def drift_without_evaluation(context: Context) -> Iterator[Finding]:
    """Report a ``drift`` gate whose suite no ``evaluation`` gate of the policy lists."""
    for policy in _policies(context):
        gates = _gates(policy)
        if "drift" not in gates:
            continue
        suite = _object(gates["drift"]).get("suite")
        if suite not in _list(_object(gates.get("evaluation")).get("suites")):
            yield Finding(
                source=policy.source,
                pointer=DRIFT,
                message=f"The drift gate's suite '{suite}' is not in an evaluation gate.",
                fix=f"List '{suite}' in the evaluation gate.",
            )
