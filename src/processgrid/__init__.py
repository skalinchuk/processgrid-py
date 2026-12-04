"""A sample engine: a pure core and the adapters that connect it to the outside world.

The public API is what this module exports; the API check compares it with the last release.
"""

from processgrid.adapters.files import checksum_file
from processgrid.core.checksum import checksum

__all__ = ["checksum", "checksum_file"]
