"""The command line ``pg``: ``pg validate`` and ``pg version``.

The command line is the only layer that reads files. ``pg validate`` reads package directories and
manifest files (``processgrid.cli.reading``), hands them to static validation as a ``World`` and
writes the diagnostics for a reader or as JSON (``processgrid.cli.report``); ``pg version`` names
the engine and the specification it implements. The entry point is ``processgrid.cli.main.main``.
"""
