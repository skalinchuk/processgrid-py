import re
import zlib
from pathlib import Path

import pytest

from processgrid.adapters.files import checksum_file


def test_checksum_of_a_file_matches_the_reference(tmp_path: Path) -> None:
    path = tmp_path / "data.bin"
    data = bytes(range(256)) * 1000
    path.write_bytes(data)
    assert checksum_file(path) == zlib.adler32(data)
    assert checksum_file(path, chunk_size=7) == zlib.adler32(data)


def test_checksum_of_an_empty_file_is_one(tmp_path: Path) -> None:
    path = tmp_path / "empty.bin"
    path.write_bytes(b"")
    assert checksum_file(path) == 1


def test_rejects_a_chunk_size_that_is_not_positive(tmp_path: Path) -> None:
    path = tmp_path / "data.bin"
    path.write_bytes(b"x")
    with pytest.raises(ValueError, match=f"^{re.escape('chunk_size must be positive, got 0')}$"):
        checksum_file(path, chunk_size=0)
