"""The command line ``pg``: ``pg validate``, ``pg run`` and ``pg version``.

``pg validate`` reads package directories and
manifest files (``processgrid.cli.reading``), hands them to static validation as a ``World`` and
writes the diagnostics for a reader or as JSON (``processgrid.cli.report``). ``pg run`` runs a
process in the command with the embedded engine (``processgrid.cli.running``), with what models,
skills of other runtimes and people say read from files (``processgrid.cli.recordings``).
``pg version`` names
the engine and the specification it implements. The entry point is ``processgrid.cli.main.main``.

Internal: the command line is public as the command ``pg``, not as Python modules.
"""
