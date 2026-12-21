"""The runtime: what executes runs around the interpreter, which only decides.

``deployment`` loads and validates a package; ``executor`` applies the commands of the interpreter
and records what happens; ``skills`` runs skills and calls models; ``redaction`` and ``capture``
keep secrets and payloads out of what leaves the engine. The runtime is asynchronous and reaches
the world only through the ports (``processgrid.ports``).

Internal: a program uses the runtime through ``processgrid.Engine``.
"""
