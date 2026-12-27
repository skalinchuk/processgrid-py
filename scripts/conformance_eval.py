"""The host side of an eval case: what the engine makes of the run of a suite the case describes.

An eval case gives the manifests, the dataset, what each run of the candidate observed and what
each call of a metric's skill answered; nothing runs a target, a skill or a model. This module
plays the host around the engine's evaluation (``processgrid.core.evaluation``): it resolves the
suite, its target, the skills of its metrics, the environment and the policy among the manifests of
the case, reads every answer against the output type of its skill, and hands the core the values
it decides on. Its output has the shape of the case's ``expect``: ``passed``, and with a score
record its ``metrics`` and ``record``; with ``gate`` the stored result and whether it passes; with
``timeline`` the events ``drift.breached``; with ``histories`` the observations derived from them;
with ``canary`` the verdict and, for a history, the windows.

A metric whose skill names the adapter ``std/metric`` is computed natively by the engine, the way a
host that offers the standard library answers it, and its answer is compared with the one the case
records: a case whose answer differs is an error, since the engine would not give it. A call the
case records as failed fails alike.
A canary is analysed by ``processgrid.core.rollouts``.

``EvalError`` is a case the format accepts and that does not hold together for this host.
"""

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from fractions import Fraction

from processgrid.core import rollouts
from processgrid.core._json import JsonObject, JsonValue, json_equal
from processgrid.core.documents import Parsed, read_document
from processgrid.core.evaluation import answers, budgets, drift, gates, metrics, observations
from processgrid.core.evaluation.answers import Answer, CallFailed, CaseScore, Returned
from processgrid.core.evaluation.exact import count, exact, read_score, score_text
from processgrid.core.evaluation.suites import (
    Baseline,
    Failed,
    Metric,
    Run,
    ScoreRecord,
    Suite,
    reevaluation_scores,
    run_suite,
)
from processgrid.core.schema.validation import SchemaSet
from processgrid.core.validator.instants import instant
from processgrid.core.validator.versions import Version, parse_range

STD_ADAPTER = "std/metric"
"""The adapter of the deterministic metrics of the standard library."""

_BASE = "https://conformance.invalid/"
"""The base of the URI of every manifest and file of a case: a type resolves among them."""

_MILLISECONDS = 1000


class EvalError(Exception):
    """The case cannot be run by this host: the message says why."""


def _object(value: JsonValue, what: str) -> JsonObject:
    if not isinstance(value, dict):
        raise EvalError(f"{what} is not an object")
    return value


def _objects(value: JsonValue, what: str) -> list[JsonObject]:
    if not isinstance(value, list):
        raise EvalError(f"{what} is not a list")
    return [_object(item, what) for item in value]


def _text(value: JsonValue, what: str) -> str:
    if not isinstance(value, str):
        raise EvalError(f"{what} is not a string")
    return value


def _count(value: JsonValue, what: str) -> int:
    """Return a count of the data, an integral decimal such as ``5.0`` included."""
    found = count(value)
    if found is None:
        raise EvalError(f"{what} is not a whole number")
    return found


def _money(value: JsonValue, what: str) -> budgets.Money:
    money = _object(value, what)
    return budgets.Money(_count(money.get("amount"), what), _text(money.get("currency"), what))


def written_instant(seconds: Fraction) -> str:
    """Return an instant in seconds since 1970 as an RFC 3339 text in UTC, its fraction exact."""
    whole = seconds.numerator // seconds.denominator
    text = datetime.fromtimestamp(whole, UTC).strftime("%Y-%m-%dT%H:%M:%S")
    rest = seconds - whole
    if rest:
        digits = score_text(rest)
        if "/" in digits:
            raise EvalError(f"the instant {seconds} has no finite decimal fraction")
        text += digits[1:]
    return f"{text}Z"


class Host:
    """The manifests and files of a case, as a host that runs its suites holds them."""

    def __init__(self, given: JsonObject, schemas: SchemaSet) -> None:
        """Hold the manifests and the files of ``given``."""
        self.given = given
        self.schemas = schemas
        self.manifests = _object(given.get("manifests"), "the manifests")
        self.documents: dict[str, JsonValue] = {}
        for name, text in _object(given.get("files", {}), "the files").items():
            data = _text(text, f"the file {name}").encode()
            read = read_document(data, "json" if name.endswith(".json") else "yaml", source=name)
            if isinstance(read, Parsed) and isinstance(read.value, dict | bool):
                self.documents[_BASE + name] = read.value
        self.environment = self.named("Environment", _text(given.get("environment"), "environment"))

    def of_kind(self, kind: str) -> list[tuple[str, JsonObject]]:
        """Return every manifest of ``kind``, with its name among the manifests of the case."""
        return [
            (name, manifest)
            for name, manifest in self.manifests.items()
            if isinstance(manifest, dict) and manifest.get("kind") == kind
        ]

    def named(self, kind: str, name: str) -> JsonObject:
        """Return the one manifest of ``kind`` whose ``metadata.name`` is ``name``."""
        found = [m for _, m in self.of_kind(kind) if _metadata(m).get("name") == name]
        if len(found) != 1:
            raise EvalError(f"{len(found)} manifest(s) of the kind {kind} named {name}")
        return found[0]

    def resolve(self, kind: str, uses: str, version: str | None = None) -> tuple[str, JsonObject]:
        """Return the manifest of ``kind`` a reference ``name@range`` leads to, with its name.

        With ``version``, the manifest of that version, which the range must admit; otherwise
        the highest version the range admits.
        """
        name, _, written = uses.partition("@")
        name = name.rpartition("/")[2]
        admitted = parse_range(written) if written else None
        candidates: list[tuple[Version, str, JsonObject]] = []
        for source, manifest in self.of_kind(kind):
            metadata = _metadata(manifest)
            found = Version.parse(str(metadata.get("version")))
            if metadata.get("name") != name or found is None:
                continue
            if (admitted is None or admitted.admits(found)) and (
                version is None or str(found) == version
            ):
                candidates.append((found, source, manifest))
        if not candidates:
            raise EvalError(f"no manifest of the kind {kind} for {uses}")
        _, source, manifest = max(candidates, key=lambda item: item[0].key())
        return source, manifest

    def policies(self) -> list[JsonObject]:
        """Return every policy that applies to the environment."""
        name = _metadata(self.environment).get("name")
        return [
            _spec_of(policy)
            for _, policy in self.of_kind("Policy")
            if name in _list(_spec_of(policy).get("environments"))
        ]

    def gate(self, gate: str) -> JsonObject:
        """Return the gate ``gate`` of the one policy of the environment that requires it."""
        found = [
            _object(_object(policy.get("gates"), "gates")[gate], gate)
            for policy in self.policies()
            if gate in _object(policy.get("gates", {}), "gates")
        ]
        if len(found) != 1:
            raise EvalError(f"{len(found)} policies of the environment require the gate {gate}")
        return found[0]

    def valid_output(self, source: str, skill: JsonObject) -> Callable[[JsonValue], bool]:
        """Return whether a value is valid against the output type of the skill ``source``."""
        uri = _BASE + source
        documents = {**self.documents, uri: _spec_of(skill).get("output", {})}

        def valid(value: JsonValue) -> bool:
            found = self.schemas.validate_value(value, documents, uri)
            if found is None:
                raise EvalError(f"the output type of {source} cannot be decided")
            return not found

        return valid


def _metadata(manifest: JsonObject) -> JsonObject:
    return _object(manifest.get("metadata"), "the metadata of a manifest")


def _spec_of(manifest: JsonObject) -> JsonObject:
    return _object(manifest.get("spec"), "the spec of a manifest")


def _list(value: JsonValue) -> list[JsonValue]:
    return value if isinstance(value, list) else []


class SuiteRunner:
    """One suite of a case as the host runs it: its manifest, metrics and their skills."""

    def __init__(self, host: Host, name: str) -> None:
        """Resolve the suite ``name``, its target and the skill of each metric."""
        self.host = host
        self.name = name
        self.spec = _spec_of(host.named("EvalSuite", name))
        target = _object(self.spec.get("target"), "the target of the suite")
        self.process = target.get("kind") == "process"
        self.target_uses = _text(target.get("uses"), "the target")
        self.target_name = self.target_uses.partition("@")[0].rpartition("/")[2]
        metric_list: list[Metric] = []
        self.skills: dict[str, tuple[str | None, Callable[[JsonValue], bool]]] = {}
        for metric_name, declared in _object(self.spec.get("metrics"), "the metrics").items():
            metric = _object(declared, f"the metric {metric_name}")
            threshold = metric.get("threshold")
            metric_list.append(
                Metric(metric_name, exact(threshold), str(metric.get("aggregate", "mean")))
            )
            source, skill = host.resolve("Skill", _text(metric.get("uses"), "uses"))
            implementation = _object(_spec_of(skill).get("implementation", {}), "implementation")
            native = None
            if implementation.get("adapter") == STD_ADAPTER:
                configuration = _object(implementation.get("configuration", {}), "configuration")
                native = _text(configuration.get("metric"), "the metric of std/metric")
            self.skills[metric_name] = (native, host.valid_output(source, skill))
        declared_budgets = _object(self.spec.get("budgets", {}), "the budgets")
        latency = declared_budgets.get("latency")
        baseline = _object(self.spec.get("baseline", {}), "the baseline")
        self.suite = Suite(
            tuple(metric_list),
            None if latency is None else _limits(latency),
            None
            if "costPerCase" not in declared_budgets
            else _money(declared_budgets["costPerCase"], "costPerCase"),
            exact(baseline.get("maxRegression", 0)),
        )
        self.baseline_channel = baseline.get("channel")

    def score(self, metric: str, answer: Answer, metric_input: JsonObject) -> CaseScore:
        """Return the score of a record for ``metric`` from the answer the case records."""
        native, valid = self.skills[metric]
        if native is not None and isinstance(answer, Returned):
            computed = metrics.answer(native, metric_input)
            if not json_equal(computed, answer.output):
                raise EvalError(
                    f"the metric {metric} answers {computed!r}, the case records {answer.output!r}"
                )
        return answers.read_answer(answer, valid)

    def run(
        self,
        records: Sequence[JsonObject],
        observed: Mapping[str, JsonObject],
        given_answers: Sequence[JsonObject],
        interrupted: Mapping[str, str],
        baseline: Baseline | Failed | None = None,
    ) -> ScoreRecord | Failed:
        """Return the run of the suite on ``records`` with what the case says of each."""
        ids, runs, scores = self._inputs(records, observed, given_answers, None)
        try:
            return run_suite(
                self.suite, ids, runs, scores, interrupted=interrupted, baseline=baseline
            )
        except ValueError as problem:
            raise EvalError(str(problem)) from problem

    def reevaluate(
        self,
        records: Sequence[JsonObject],
        observed: Mapping[str, JsonObject],
        given_answers: Sequence[JsonObject],
        interrupted: Mapping[str, str],
        selected: Sequence[str],
    ) -> dict[str, Fraction] | None:
        """Return the scores of the metrics ``selected`` in a scheduled re-evaluation.

        Only those metrics are asked for (H-DRIFT-13): an answer of another metric is not read.
        """
        ids, runs, scores = self._inputs(records, observed, given_answers, selected)
        try:
            return reevaluation_scores(
                self.suite, selected, ids, runs, scores, interrupted=interrupted
            )
        except ValueError as problem:
            raise EvalError(str(problem)) from problem

    def _inputs(
        self,
        records: Sequence[JsonObject],
        observed: Mapping[str, JsonObject],
        given_answers: Sequence[JsonObject],
        selected: Sequence[str] | None,
    ) -> tuple[list[str], dict[str, Run], dict[tuple[str, str], CaseScore]]:
        """Return the records' identifiers, their runs and the answers of the metrics asked."""
        ids = [_text(record.get("id"), "the id of a record") for record in records]
        by_id = dict(zip(ids, records, strict=True))
        runs: dict[str, Run] = {}
        for record, observation in observed.items():
            runs[record] = Run(
                "error" in observation,
                _count(observation.get("latency"), "a latency"),
                _money(observation.get("cost"), "a cost"),
            )
        scores: dict[tuple[str, str], CaseScore] = {}
        for given in given_answers:
            metric = _text(given.get("metric"), "the metric of an answer")
            record = _text(given.get("record"), "the record of an answer")
            if selected is not None and metric not in selected:
                continue
            if record not in observed or record not in by_id:
                raise EvalError(f"an answer for the record {record}, which has no observation")
            metric_input: JsonObject = {"case": by_id[record], "observation": observed[record]}
            scores[metric, record] = self.score(metric, read_call(given), metric_input)
        return ids, runs, scores


def read_call(given: JsonObject) -> Answer:
    """Return the answer of a call as the case records it: its ``output`` or its ``error``."""
    if "error" in given:
        return CallFailed(_object(given["error"], "the error of a call"))
    if "output" not in given:
        raise EvalError("an answer has neither output nor error")
    return Returned(given["output"])


def _limits(value: JsonValue) -> dict[str, int]:
    try:
        return {
            name: budgets.milliseconds(_text(limit, name))
            for name, limit in _object(value, "the latency").items()
        }
    except ValueError as problem:
        raise EvalError(str(problem)) from problem


def _interrupted(value: JsonValue) -> dict[str, str]:
    return {
        record: _text(how, "how a run did not end")
        for record, how in _object(value or {}, "interrupted").items()
    }


def _observations(given: JsonObject, process: bool) -> tuple[dict[str, JsonObject], JsonObject]:
    """Return the observation of each record, and those derived from the histories."""
    found = {
        record: _object(observation, f"the observation of {record}")
        for record, observation in _object(given.get("observations", {}), "observations").items()
    }
    derived: JsonObject = {}
    for record, history in _object(given.get("histories", {}), "the histories").items():
        if record not in found:
            raise EvalError(f"the history of {record} has no observation to take its cost from")
        cost = _money(found[record].get("cost"), "a cost")
        try:
            observation = observations.observe(
                _objects(history, "a history"), process=process, cost=cost
            )
        except ValueError as problem:
            raise EvalError(str(problem)) from problem
        derived[record] = observation
        found[record] = observation
    return found, derived


def run_case(given: JsonObject, schemas: SchemaSet) -> JsonObject:
    """Return what the host makes of the eval case ``given``, in the shape of its ``expect``."""
    host = Host(given, schemas)
    runner = SuiteRunner(host, _text(given.get("suite"), "suite"))
    target = _text(given.get("target"), "target")
    # The candidate is a manifest of the case that the target of the suite admits.
    host.resolve("Process" if runner.process else "Agent", runner.target_uses, target)
    observed, derived = _observations(given, runner.process)
    records = _objects(given.get("dataset"), "the dataset")
    answers_given = _objects(given.get("answers", []), "the answers")
    if "canary" in given:
        canary = _object(given["canary"], "the canary")
        actual = _canary(host, runner, canary, target, (records, observed, answers_given))
        return _with_derived(actual, derived)
    record = runner.run(
        records,
        observed,
        answers_given,
        _interrupted(given.get("interrupted")),
        _baseline(host, runner, target),
    )
    actual = _with_derived(_record_json(host, runner, record), derived)
    if "gate" in given:
        actual["gate"] = _gate(host, _object(given["gate"], "the gate"), runner.name, record)
    if "timeline" in given:
        actual["breaches"] = _breaches(host, runner, given, record)
    return actual


def _with_derived(actual: JsonObject, derived: JsonObject) -> JsonObject:
    """Return ``actual`` with the observations derived from histories, when there are any."""
    return {**actual, "observations": derived} if derived else actual


def _record_json(host: Host, runner: SuiteRunner, record: ScoreRecord | Failed) -> JsonObject:
    """Return ``passed`` of a run of the suite and, with a score record, its other members."""
    actual: JsonObject = {"passed": isinstance(record, ScoreRecord) and record.passed}
    if isinstance(record, ScoreRecord):
        written = record.to_json()
        judge = runner.spec.get("judge")
        if judge is not None:
            connection = _object(judge, "the judge").get("connection")
            bound = _object(_spec_of(host.environment).get("connections", {}), "connections")
            written["judge"] = _object(bound.get(str(connection)), "the judge's binding").get(
                "connection"
            )
        actual["metrics"] = written.pop("metrics")
        actual["record"] = written
    return actual


type _Data = tuple[list[JsonObject], dict[str, JsonObject], list[JsonObject]]
"""The records of the dataset, their observations and the answers of the metrics."""


def _pointer(host: Host, runner: SuiteRunner, channel: str) -> JsonValue:
    kinds = "processes" if runner.process else "agents"
    channels = _object(_spec_of(host.environment).get("channels", {}), "channels")
    pointing = _object(_object(channels.get(kinds, {}), kinds).get(runner.target_name, {}), "ch")
    return pointing.get(channel)


def _analysis(declared: JsonValue) -> rollouts.Analysis:
    analysis = _object(declared, "a canary analysis")
    return rollouts.Analysis(
        tuple(_text(name, "a suite") for name in _list(analysis.get("suites"))),
        _seconds(analysis.get("window")),
        exact(analysis.get("maxErrorRate")),
        _count(analysis.get("minRuns", 1), "minRuns"),
    )


def _canary(
    host: Host, runner: SuiteRunner, canary: JsonObject, target: str, data: _Data
) -> JsonObject:
    """Return the verdict of a window of the canary, or the windows of its history."""
    records, observed, given_answers = data
    channel = _text(canary.get("channel"), "the channel of the canary")
    pointer = _object(_pointer(host, runner, channel), f"the channel {channel}")
    set_canary = _object(pointer.get("canary"), f"the canary of the channel {channel}")
    if set_canary.get("version") != target:
        raise EvalError(f"the canary of the channel {channel} is not the version {target}")
    percentage = exact(set_canary.get("percentage"))
    for record in records:
        identifier = _text(record.get("id"), "the id of a record")
        if not rollouts.assigned(identifier, percentage):
            raise EvalError(f"the run {identifier} is not assigned to the canary at {percentage}%")
    baseline = _baseline(host, runner, target)

    def analyse(analysis: rollouts.Analysis, runs: Sequence[str]) -> tuple[str, JsonObject]:
        chosen = [records[[_text(r.get("id"), "id") for r in records].index(run)] for run in runs]
        window_answers = [a for a in given_answers if a.get("record") in runs]
        window_observed = {run: observed[run] for run in runs if run in observed}
        record = runner.run(chosen, window_observed, window_answers, {}, baseline)
        suites = [isinstance(record, ScoreRecord) and record.passed]
        failed = sum(1 for run in runs if "error" in window_observed.get(run, {}))
        if runner.name not in analysis.suites:
            suites = []
        found = rollouts.verdict(analysis, len(runs), failed, suites)
        return found, _record_json(host, runner, record)

    if "history" not in canary:
        declared = [policy["canary"] for policy in host.policies() if "canary" in policy]
        if len(declared) != 1:
            raise EvalError(f"{len(declared)} canary analyses apply to the environment")
        ids = [_text(record.get("id"), "id") for record in records]
        verdict, actual = analyse(_analysis(declared[0]), ids)
        return {**actual, "verdict": verdict}
    return _canary_history(_object(canary["history"], "the history"), analyse)


def _canary_history(
    history: JsonObject,
    analyse: Callable[[rollouts.Analysis, Sequence[str]], tuple[str, JsonObject]],
) -> JsonObject:
    """Return the windows of a canary history and what the last window with runs decided."""
    changes = [
        rollouts.Change(
            instant(_text(change.get("at"), "at")),
            _analysis(change["canary"]) if "canary" in change else None,
        )
        for change in _objects(history.get("analyses", []), "the analyses")
    ]
    runs = [
        (_text(run.get("run"), "a run"), instant(_text(run.get("at"), "at")))
        for run in _objects(history.get("runs", []), "the runs")
    ]
    try:
        found = rollouts.windows(
            instant(_text(history.get("moved"), "moved")),
            changes,
            instant(_text(history.get("until"), "until")),
            runs,
        )
    except ValueError as problem:
        raise EvalError(str(problem)) from problem
    windows: list[JsonValue] = []
    last: JsonObject = {"passed": False}
    for window in found:
        verdict = rollouts.WAIT
        if window.runs:
            verdict, last = analyse(window.analysis, window.runs)
            last = {**last, "verdict": verdict}
        windows.append(
            {
                "window": {
                    "start": written_instant(window.start),
                    "end": written_instant(window.end),
                },
                "runs": list(window.runs),
                "verdict": verdict,
            }
        )
        if verdict != rollouts.WAIT:
            break
    return {**last, "windows": windows}


def _baseline(host: Host, runner: SuiteRunner, target: str) -> Baseline | Failed | None:
    """Return the baseline of the run (``H-EVAL-11``): ``None`` when it has none."""
    if runner.baseline_channel is None:
        return None
    pointer = _pointer(host, runner, str(runner.baseline_channel))
    version = _object(pointer, "a channel").get("version") if isinstance(pointer, dict) else pointer
    if version is None:
        raise EvalError(f"the channel {runner.baseline_channel} points to no version")
    if str(version) == target:
        return None
    given = _object(host.given.get("baseline"), "the baseline")
    if "interrupted" in given:
        return Failed("the baseline cannot be obtained: its run of the suite failed")
    scores = _object(given.get("scores"), "the scores of the baseline")
    try:
        return Baseline({name: read_score(_text(s, name)) for name, s in scores.items()})
    except ValueError as problem:
        raise EvalError(str(problem)) from problem


def _gate(host: Host, given: JsonObject, suite: str, record: ScoreRecord | Failed) -> JsonObject:
    """Return the result of the gate the case runs, and whether it passes the policy."""
    kind = _text(given.get("gate"), "the gate")
    declared = host.gate(kind)
    runs: dict[str, gates.SuiteRun] = {suite: record}
    for other in _objects(given.get("suites", []), "the suites of the gate"):
        name = _text(other.get("suite"), "a suite of the gate")
        runner = SuiteRunner(host, name)
        observed, _ = _observations(other, runner.process)
        runs[name] = runner.run(
            _objects(other.get("dataset"), "a dataset"),
            observed,
            _objects(other.get("answers", []), "the answers"),
            _interrupted(other.get("interrupted")),
        )
    if kind == "evaluation":
        evaluation = gates.evaluation_gate(runs)
        return {"result": evaluation.to_json(), "passes": evaluation.passes()}
    if kind == "performance":
        performance = gates.performance_gate(runs)
        rate = declared.get("maxErrorRate")
        passes = performance.passes(
            _limits(declared.get("latency", {})), None if rate is None else exact(rate)
        )
        return {"result": performance.to_json(), "passes": passes}
    raise EvalError(f"the gate {kind} is not one an eval case runs")


def _seconds(duration: JsonValue) -> Fraction:
    try:
        return Fraction(budgets.milliseconds(_text(duration, "a window")), _MILLISECONDS)
    except ValueError as problem:
        raise EvalError(str(problem)) from problem


def _rate(declared: JsonObject, name: str) -> Fraction | None:
    return None if declared.get(name) is None else exact(declared[name])


def _drift_gate(host: Host, runner: SuiteRunner) -> drift.DriftGate:
    declared = host.gate("drift")
    aggregates = {metric.name: metric.aggregate for metric in runner.suite.metrics}
    named = [_text(name, "a drift metric") for name in _list(declared.get("metrics"))]
    distribution = _object(declared.get("distribution", {}), "the distribution")
    inputs = _object(distribution.get("inputs", {}), "the inputs")
    return drift.DriftGate(
        {name: aggregates[name] for name in named},
        _seconds(declared.get("window")),
        exact(declared.get("maxDrift")),
        _count(declared.get("minRuns", 1), "minRuns"),
        exact(declared.get("sample", 1)),
        declared.get("reevaluate") is True,
        drift.Distribution(
            _rate(distribution, "branches"),
            _rate(distribution, "toolCalls"),
            _rate(distribution, "tokens"),
            _rate(distribution, "overrides"),
            {member: exact(limit) for member, limit in inputs.items()},
        ),
    )


def _breaches(
    host: Host, runner: SuiteRunner, given: JsonObject, record: ScoreRecord | Failed
) -> list[JsonValue]:
    """Return the events ``drift.breached`` of the timeline of the case."""
    gate = _drift_gate(host, runner)
    timeline = _object(given.get("timeline"), "the timeline")
    baseline = None
    if isinstance(record, ScoreRecord) and record.passed:
        baseline = {name: score for name, score in record.scores().items() if name in gate.metrics}
    live: list[drift.LiveRun] = []
    for run in _objects(timeline.get("runs", []), "the live runs"):
        identifier = _text(run.get("run"), "a live run")
        observation = run.get("observation")
        # A sampled run is scored as a record of the drift suite (H-DRIFT-5): its identifier,
        # its input and no expected. A metric of std/metric is computed natively, as for the
        # run of a suite; with no metadata and no expected, its value does not depend on the
        # observation, which the case gives only when a distribution measure reads it.
        metric_input: JsonObject = {
            "case": {"id": identifier, "input": run.get("input", {})},
            "observation": {} if observation is None else _object(observation, "an observation"),
        }
        scores = None
        if "answers" in run:
            scores = {
                metric: runner.score(
                    metric, read_call(_object(call, "an answer")), metric_input
                ).score
                for metric, call in _object(run["answers"], "the answers").items()
            }
        live.append(
            drift.LiveRun(
                identifier,
                instant(_text(run.get("at"), "at")),
                run.get("input", {}),
                None if observation is None else _object(observation, "an observation"),
                run.get("overridden") is True,
                scores,
            )
        )
    records = _objects(given.get("dataset"), "the dataset")
    reevaluations: list[drift.Reevaluation] = []
    for again in _objects(timeline.get("reevaluations", []), "the re-evaluations"):
        observed, _ = _observations(again, runner.process)
        scores_found = runner.reevaluate(
            records,
            observed,
            _objects(again.get("answers", []), "the answers"),
            _interrupted(again.get("interrupted")),
            tuple(gate.metrics),
        )
        reevaluations.append(drift.Reevaluation(len(records), scores_found))
    try:
        found_breaches = drift.breaches(
            gate,
            instant(_text(timeline.get("from"), "from")),
            instant(_text(timeline.get("until"), "until")),
            live,
            baseline=baseline,
            reevaluations=reevaluations,
        )
    except ValueError as problem:
        raise EvalError(str(problem)) from problem
    return [breach_json(breach) for breach in found_breaches]


def breach_json(breach: drift.Breach) -> JsonObject:
    """Return an event ``drift.breached`` by the members an eval case compares."""
    written: JsonObject = {
        "source": breach.source,
        "window": {"start": written_instant(breach.start), "end": written_instant(breach.end)},
        "runs": breach.runs,
    }
    if breach.source != "distribution":
        written["metrics"] = {name: found.to_json() for name, found in breach.metrics.items()}
        return written
    if breach.baseline is not None:
        start, end, runs = breach.baseline
        written["baseline"] = {
            "start": written_instant(start),
            "end": written_instant(end),
            "runs": runs,
        }
    measures: JsonObject = {name: found.to_json() for name, found in breach.measures.items()}
    if breach.inputs:
        measures["inputs"] = {name: found.to_json() for name, found in breach.inputs.items()}
    written["measures"] = measures
    return written


__all__ = ["EvalError", "breach_json", "run_case", "written_instant"]
