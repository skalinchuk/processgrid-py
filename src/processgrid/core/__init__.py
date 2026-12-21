"""Pure domain logic of the engine.

The core imports nothing else of the package and nothing that reaches the outside world: no
I/O, clock, randomness, processes, threads or event loop. Checked by
``scripts/verify.sh architecture`` and ``tests/unit/test_core_purity.py``.

Internal: the core may change in any release. ``processgrid.checking`` gives its verdicts to tools.
"""
