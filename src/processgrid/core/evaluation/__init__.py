"""Evaluation: scores, aggregates, budgets, gate verdicts and drift decisions, all exact.

The host runs the records of a dataset and the metrics' skills; what it observed and what the
metrics answered come here as values, and what comes back is the score record of a run of a suite
(``suites``), the result of an evaluation or performance gate (``gates``) and the events
``drift.breached`` of a watched version (``drift``). ``metrics`` computes the deterministic metrics
of the standard library natively; ``observations`` builds the observation of a run from its
history. Every score is a ``Fraction``, written as an exact score (``exact``); nothing is a binary
floating-point number and nothing is rounded.
"""
