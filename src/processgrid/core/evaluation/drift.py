"""Drift of a watched version and the events ``drift.breached`` (``H-DRIFT-2`` to ``H-DRIFT-15``).

A watch is measured in windows of the drift gate's ``window`` from its start; a window is analysed
when it ends, and the runs of a window are the live runs that ended at or after its start and
before its end. Each window has a verdict for each source of the gate, ``insufficient``, ``held``
or ``breached``:

- ``sampling``: the sampled live runs scored by every drift metric and aggregated, compared with
  the release baseline; insufficient with fewer than ``minRuns`` sampled runs or no baseline;
- ``evaluation``: the scores of the scheduled re-evaluation of the window, compared so;
  insufficient with no baseline or a re-evaluation without scores;
- ``distribution``: the live runs of the window compared, by each named measure, with those of the
  baseline window, the first with at least ``minRuns`` live runs; insufficient with fewer.

A metric breaches when it fell below its baseline by more than ``maxDrift``; a measure when its
distance is greater than its threshold. An event is recorded for a source that breaches when the
latest earlier window that was not insufficient for it held, or there is none: a gap neither
starts nor ends a breach. Every value is exact.

Instants are exact numbers of seconds; a window is a length in seconds.
"""

import hashlib
from collections import Counter
from collections.abc import Hashable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from fractions import Fraction

from processgrid.core._json import JsonObject, JsonValue
from processgrid.core.evaluation.aggregates import aggregate, fall
from processgrid.core.evaluation.exact import exact, is_number, json_key, score_text

BUCKETS = 10_000
"""The buckets of a run: a whole number from 0 to 9999."""

SOURCES = ("evaluation", "sampling", "distribution")
"""The sources of a drift gate, in the order the events of one window are recorded."""

MEASURES = ("branches", "toolCalls", "tokens", "overrides")
"""The distribution measures of a run as a whole, in the order an event names them."""

_SAMPLING_BYTES = 8
"""The bytes of the hash before the sampling bucket, read from its ninth (``H-DRIFT-12``)."""

_BUCKET_BYTES = 8
"""The bytes of the hash a bucket is read from."""


def bucket_of(run: str, skipped: int) -> int:
    """Return the bucket of ``run``: eight bytes of its hash after the first ``skipped``.

    The hash is the SHA-256 of the run's identifier in UTF-8; the bytes are read unsigned and
    big-endian, modulo 10 000.
    """
    digest = hashlib.sha256(run.encode()).digest()
    chosen = digest[skipped : skipped + _BUCKET_BYTES]
    number = int.from_bytes(chosen, "big")  # pragma: no mutate - big is the default order
    return number % BUCKETS


def sampling_bucket(run: str) -> int:
    """Return the sampling bucket of the run ``run``: the ninth to sixteenth bytes of its hash."""
    return bucket_of(run, _SAMPLING_BYTES)


def is_sampled(run: str, sample: Fraction) -> bool:
    """Whether a live run is sampled: its sampling bucket is less than ``sample`` times 10 000."""
    return sampling_bucket(run) < sample * BUCKETS


@dataclass(frozen=True, slots=True)
class Distribution:
    """The thresholds of the distribution measures a drift gate names; ``None`` for the others."""

    branches: Fraction | None = None
    tool_calls: Fraction | None = None
    tokens: Fraction | None = None
    overrides: Fraction | None = None
    inputs: Mapping[str, Fraction] = field(default_factory=dict[str, Fraction])

    def named(self) -> dict[str, Fraction]:
        """Return the threshold of every measure of a run as a whole that the gate names."""
        given = (self.branches, self.tool_calls, self.tokens, self.overrides)
        return {
            name: limit
            # ``given`` has a threshold for each measure: ``strict`` changes nothing.
            for name, limit in zip(MEASURES, given, strict=True)  # pragma: no mutate
            if limit is not None
        }

    def __bool__(self) -> bool:
        """Whether the gate names at least one measure."""
        return bool(self.named() or self.inputs)


@dataclass(frozen=True, slots=True)
class DriftGate:
    """A drift gate: its metrics with their aggregates, its window in seconds and its limits."""

    metrics: Mapping[str, str]
    window: Fraction
    max_drift: Fraction
    min_runs: int = 1
    sample: Fraction = Fraction(1)
    reevaluate: bool = False
    distribution: Distribution = field(default_factory=Distribution)


@dataclass(frozen=True, slots=True)
class LiveRun:
    """A live run of the watched version.

    ``at`` is the time of its final event; ``observation`` what the measures read of it, when given;
    ``scores`` the score of every drift metric for it, which a sampled run has.
    """

    id: str
    at: Fraction
    input: JsonValue = None
    observation: JsonObject | None = None
    overridden: bool = False
    scores: Mapping[str, Fraction] | None = None


@dataclass(frozen=True, slots=True)
class Reevaluation:
    """The scheduled re-evaluation of a window: its number of records, and its scores if any."""

    runs: int
    scores: Mapping[str, Fraction] | None


@dataclass(frozen=True, slots=True)
class MetricDrift:
    """A drift metric over a window: its score, its baseline, its drift and whether it breached."""

    score: Fraction
    baseline: Fraction
    drift: Fraction
    breached: bool

    def to_json(self) -> JsonObject:
        """Return the metric as the event writes it."""
        return {
            "score": score_text(self.score),
            "baseline": score_text(self.baseline),
            "drift": score_text(self.drift),
            "breached": self.breached,
        }


@dataclass(frozen=True, slots=True)
class Measure:
    """A distribution measure over a window: its distance, its threshold and whether it breached."""

    distance: Fraction
    max_shift: Fraction

    @property
    def breached(self) -> bool:
        """A measure breaches when its distance is greater than its threshold."""
        return self.distance > self.max_shift

    def to_json(self) -> JsonObject:
        """Return the measure as the event writes it."""
        return {
            "distance": score_text(self.distance),
            "maxShift": score_text(self.max_shift),
            "breached": self.breached,
        }


@dataclass(frozen=True, slots=True)
class Breach:
    """An event ``drift.breached``: its source, its window and what the source compared.

    ``metrics`` for ``evaluation`` and ``sampling``; ``baseline`` (the start, end and runs of the
    baseline window), ``measures`` and ``inputs`` for ``distribution``.
    """

    source: str
    start: Fraction
    end: Fraction
    runs: int
    metrics: Mapping[str, MetricDrift] = field(default_factory=dict[str, MetricDrift])
    baseline: tuple[Fraction, Fraction, int] | None = None
    measures: Mapping[str, Measure] = field(default_factory=dict[str, Measure])
    inputs: Mapping[str, Measure] = field(default_factory=dict[str, Measure])


@dataclass(frozen=True, slots=True)
class _Verdict:
    """The verdict of one source for one window, ``None`` for insufficient, and its breach."""

    breached: bool | None
    breach: Breach | None = None


_INSUFFICIENT = _Verdict(None)


def _drifts(
    gate: DriftGate, scores: Mapping[str, Fraction], baseline: Mapping[str, Fraction]
) -> dict[str, MetricDrift]:
    found: dict[str, MetricDrift] = {}
    for name in gate.metrics:
        if name not in scores or name not in baseline:
            raise ValueError(f"the drift metric {name} has no score or no baseline")
        drift = fall(scores[name], baseline[name])
        found[name] = MetricDrift(scores[name], baseline[name], drift, drift > gate.max_drift)
    return found


def _metric_verdict(
    source: str, window: tuple[Fraction, Fraction], runs: int, drifts: dict[str, MetricDrift]
) -> _Verdict:
    breached = any(drift.breached for drift in drifts.values())
    return _Verdict(breached, Breach(source, *window, runs, drifts) if breached else None)


def _observation(run: LiveRun) -> JsonObject:
    if run.observation is None:
        raise ValueError(f"the live run {run.id} has no observation to measure")
    return run.observation


def _steps(run: LiveRun) -> set[str]:
    path = _observation(run).get("path")
    return {str(step) for step in path} if isinstance(path, list) else set()


def _skills(run: LiveRun) -> set[str]:
    calls = _observation(run).get("toolCalls")
    if not isinstance(calls, list):
        return set()
    return {str(call.get("skill")) for call in calls if isinstance(call, dict)}


def greatest_shift(baseline: Sequence[set[str]], window: Sequence[set[str]]) -> Fraction:
    """Return the greatest shift, over the names runs hold, of the share of runs holding one.

    Each run counts once for a name however often it holds it; 0 when no run holds a name.
    """
    every = set[str]().union(*baseline, *window)
    return max(
        (
            abs(
                Fraction(sum(1 for held in baseline if name in held), len(baseline))
                - Fraction(sum(1 for held in window if name in held), len(window))
            )
            for name in every
        ),
        default=Fraction(0),
    )


def _tokens(run: LiveRun) -> Fraction:
    used = _observation(run).get("tokens")
    counts = [used.get(n) for n in ("input", "output")] if isinstance(used, dict) else []
    # The start of the sum only types it: no count and 0 are the same.
    return sum((exact(n) for n in counts if is_number(n)), Fraction(0))  # pragma: no mutate


def _mean(values: Sequence[Fraction]) -> Fraction:
    total = sum(values, Fraction(0))  # pragma: no mutate - the start of the sum only types it
    return total / len(values)


def tokens_change(baseline: Sequence[LiveRun], window: Sequence[LiveRun]) -> Fraction:
    """Return the change of the mean token usage relative to the greater mean; 0 for none."""
    b = _mean([_tokens(run) for run in baseline])
    w = _mean([_tokens(run) for run in window])
    greater = max(b, w)
    return abs(b - w) / greater if greater else Fraction(0)


def _overridden(runs: Sequence[LiveRun]) -> Fraction:
    return Fraction(sum(1 for run in runs if run.overridden), len(runs))


_ABSENT = ("absent",)


def _value_key(run: LiveRun, member: str) -> Hashable:
    """Return the value of the member ``member`` of the input of ``run``, as JSON data."""
    found = run.input if isinstance(run.input, dict) else {}
    if member not in found:
        return _ABSENT
    # Equal as JSON data, so that a value without canonical JSON (a number beyond its range) is
    # told apart all the same.
    return json_key(found[member])


def total_variation(baseline: Sequence[Hashable], window: Sequence[Hashable]) -> Fraction:
    """Return the total variation distance of two distributions: half the sum of the shifts."""
    in_b, in_w = Counter(baseline), Counter(window)
    shifts = (
        abs(Fraction(in_b[v], len(baseline)) - Fraction(in_w[v], len(window)))
        for v in set(in_b) | set(in_w)
    )
    total = sum(shifts, Fraction(0))  # pragma: no mutate - the start of the sum only types it
    return total / 2


def distances(
    distribution: Distribution, baseline: Sequence[LiveRun], window: Sequence[LiveRun]
) -> tuple[dict[str, Measure], dict[str, Measure]]:
    """Return every named measure of ``window`` against ``baseline``, and those of ``inputs``."""
    computed = {
        "branches": lambda: greatest_shift(list(map(_steps, baseline)), list(map(_steps, window))),
        "toolCalls": lambda: greatest_shift(
            list(map(_skills, baseline)), list(map(_skills, window))
        ),
        "tokens": lambda: tokens_change(baseline, window),
        "overrides": lambda: abs(_overridden(baseline) - _overridden(window)),
    }
    measures = {
        name: Measure(computed[name](), limit) for name, limit in distribution.named().items()
    }
    inputs = {
        member: Measure(
            total_variation(
                [_value_key(run, member) for run in baseline],
                [_value_key(run, member) for run in window],
            ),
            limit,
        )
        for member, limit in distribution.inputs.items()
    }
    return measures, inputs


def breaches(  # noqa: PLR0913 - the gate, the watch and what it observed, each apart
    gate: DriftGate,
    start: Fraction,
    until: Fraction,
    runs: Sequence[LiveRun],
    *,
    baseline: Mapping[str, Fraction] | None,
    reevaluations: Sequence[Reevaluation] = (),
) -> list[Breach]:
    """Return the events ``drift.breached`` recorded from ``start`` until ``until``.

    ``baseline`` is the release baseline, ``None`` without one; ``reevaluations`` the scheduled
    re-evaluation of every window that ends at or before ``until``, in order, exactly when the gate
    re-evaluates. ``ValueError`` when the data does not hold together.
    """
    if gate.window <= 0 or until <= start:
        raise ValueError("a watch needs a window greater than zero and an end after its start")
    if gate.min_runs < 1:
        raise ValueError("a drift gate needs at least one run in a window")
    ended = (until - start) // gate.window
    if len(reevaluations) != (ended if gate.reevaluate else 0):
        raise ValueError(f"{len(reevaluations)} re-evaluation(s) for {ended} ended window(s)")
    by_window: dict[int, list[LiveRun]] = {}
    for run in sorted(runs, key=lambda r: (r.at, r.id)):
        if not start <= run.at < until:
            raise ValueError(f"the live run {run.id} did not end while the version was watched")
        by_window.setdefault((run.at - start) // gate.window, []).append(run)
    last: dict[str, bool] = {}
    recorded: list[Breach] = []
    base_window: tuple[Fraction, Fraction, list[LiveRun]] | None = None
    # Without re-evaluation, a window without a run is no baseline window and gives no verdict of
    # sampling or distribution, which need at least ``min_runs``, at least 1: it leaves every state
    # as it is, and only the ended windows with runs are analysed, in order (the runs were placed
    # in their windows in the order of their times). With it, every window is.
    analysed: Iterable[int] = (
        range(ended)
        # Analysing every window without re-evaluation too gives the same events, only slowly: a
        # mutant that does so is equivalent but for its time, and the tests time it out.
        if gate.reevaluate  # pragma: no mutate - equivalent but for the time, see above
        else [index for index in by_window if index < ended]
    )
    for index in analysed:
        window = (start + index * gate.window, start + (index + 1) * gate.window)
        live = by_window.get(index, [])
        if base_window is None and len(live) >= gate.min_runs:
            base_window = (*window, live)
        verdicts = {
            "evaluation": (
                _evaluation(gate, window, reevaluations[index], baseline)
                if gate.reevaluate
                else _INSUFFICIENT
            ),
            "sampling": _sampling(gate, window, live, baseline),
            "distribution": (
                _distribution(gate, window, live, base_window)
                # A gate without a measure would find no breach all the same.
                if gate.distribution  # pragma: no mutate
                else _INSUFFICIENT
            ),
        }
        for source in SOURCES:
            verdict = verdicts[source]
            if verdict.breached is None:
                continue
            if verdict.breach is not None and last.get(source) is not True:
                recorded.append(verdict.breach)
            last[source] = verdict.breached
    return recorded


def _evaluation(
    gate: DriftGate,
    window: tuple[Fraction, Fraction],
    reevaluation: Reevaluation,
    baseline: Mapping[str, Fraction] | None,
) -> _Verdict:
    if baseline is None or reevaluation.scores is None:
        return _INSUFFICIENT
    drifts = _drifts(gate, reevaluation.scores, baseline)
    return _metric_verdict("evaluation", window, reevaluation.runs, drifts)


def _sampling(
    gate: DriftGate,
    window: tuple[Fraction, Fraction],
    live: Sequence[LiveRun],
    baseline: Mapping[str, Fraction] | None,
) -> _Verdict:
    sampled = [run for run in live if is_sampled(run.id, gate.sample)]
    if baseline is None or len(sampled) < gate.min_runs:
        return _INSUFFICIENT
    scores: dict[str, Fraction] = {}
    for name, kind in gate.metrics.items():
        found: list[Fraction] = []
        for run in sampled:
            if run.scores is None or name not in run.scores:
                raise ValueError(f"the sampled run {run.id} has no score of {name}")
            found.append(run.scores[name])
        scores[name] = aggregate(kind, found)
    return _metric_verdict("sampling", window, len(sampled), _drifts(gate, scores, baseline))


def _distribution(
    gate: DriftGate,
    window: tuple[Fraction, Fraction],
    live: Sequence[LiveRun],
    base_window: tuple[Fraction, Fraction, list[LiveRun]] | None,
) -> _Verdict:
    if base_window is None or len(live) < gate.min_runs:
        return _INSUFFICIENT
    base_start, base_end, base_runs = base_window
    measures, inputs = distances(gate.distribution, base_runs, live)
    if not any(m.breached for m in (*measures.values(), *inputs.values())):
        return _Verdict(False)
    breach = Breach(
        "distribution",
        *window,
        len(live),
        baseline=(base_start, base_end, len(base_runs)),
        measures=measures,
        inputs=inputs,
    )
    return _Verdict(True, breach)
