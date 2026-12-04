"""An adapter: the checksum of a file, read in chunks."""

from pathlib import Path

from processgrid.core.checksum import checksum

CHUNK_SIZE = 64 * 1024


def checksum_file(path: Path, chunk_size: int = CHUNK_SIZE) -> int:
    """Return the Adler-32 checksum of the file at ``path``."""
    if chunk_size <= 0:
        raise ValueError(f"chunk_size must be positive, got {chunk_size}")
    value = 1
    with path.open("rb") as stream:
        while chunk := stream.read(chunk_size):
            value = checksum(chunk, value)
    return value
