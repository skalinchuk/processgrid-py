"""Tests of ``release.py``: ``python3 -m unittest discover -s conformance``."""

from __future__ import annotations

import contextlib
import hashlib
import io
import shutil
import tempfile
import unittest
from pathlib import Path

import release

CHANGELOG = "# Changelog\n\n## [Unreleased]\n\n## [0.3.0] - 2026-01-01\n\n## [0.2.0]\n"


class Release(unittest.TestCase):
    """``release.py`` checks the files and the version of an unpacked release."""

    def setUp(self) -> None:
        """Unpack a release of two files with its CHANGELOG.md and SHA256SUMS."""
        self.spec = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.spec)
        (self.spec / "cases").mkdir()
        (self.spec / "cases" / "a b.yaml").write_text("a\n", encoding="utf-8")
        (self.spec / "CHANGELOG.md").write_text(CHANGELOG, encoding="utf-8")
        self.sums = [
            f"{self.digest(name)}  {name}"
            for name in ("CHANGELOG.md", "cases/a b.yaml")
        ]
        self.write_sums(self.sums)

    def digest(self, name: str) -> str:
        """Return the SHA-256 of the file ``name`` of the release."""
        return hashlib.sha256((self.spec / name).read_bytes()).hexdigest()

    def write_sums(self, lines: list[str]) -> None:
        """Write ``lines`` as the release's SHA256SUMS."""
        text = "".join(f"{line}\n" for line in lines)
        (self.spec / "SHA256SUMS").write_text(text, encoding="utf-8")

    def check(self, version: str = "0.3.0") -> tuple[int, str]:
        """Run the check and return its status and output."""
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            status = release.main([str(self.spec), version])
        return status, out.getvalue()

    def test_a_whole_release_passes(self) -> None:
        status, out = self.check()
        self.assertEqual(status, 0, out)
        self.assertIn("release: OK (2 files listed in SHA256SUMS", out)
        self.assertIn("CHANGELOG.md gives the version 0.3.0", out)

    def test_a_binary_marker_is_read(self) -> None:
        self.write_sums([line.replace("  ", " *", 1) for line in self.sums])
        status, out = self.check()
        self.assertEqual(status, 0, out)

    def test_a_malformed_or_repeated_line_fails(self) -> None:
        self.write_sums([*self.sums, "not a sum", self.sums[0]])
        status, out = self.check()
        self.assertEqual(status, 1, out)
        self.assertIn("SHA256SUMS line 3 is not '<sha256>  <path>'", out)
        self.assertIn("SHA256SUMS lists CHANGELOG.md more than once", out)
        self.assertIn("release: FAIL (2 problem(s); 2 files listed", out)

    def test_an_unreadable_list_fails(self) -> None:
        (self.spec / "SHA256SUMS").write_bytes(b"\xff\n")
        status, out = self.check()
        self.assertEqual(status, 1, out)
        self.assertIn("cannot read SHA256SUMS", out)

    def test_a_link_fails(self) -> None:
        (self.spec / "link").symlink_to(self.spec / "CHANGELOG.md")
        status, out = self.check()
        self.assertEqual(status, 1, out)
        self.assertIn("link is a link, not a file", out)

    def test_the_version_is_the_first_heading_of_a_version(self) -> None:
        status, out = self.check("0.2.0")
        self.assertEqual(status, 1, out)
        self.assertIn("CHANGELOG.md gives the version 0.3.0, not 0.2.0", out)

    def test_a_changelog_without_a_version_fails(self) -> None:
        for text in ("# Changelog\n\n## [Unreleased]\n", None):
            path = self.spec / "CHANGELOG.md"
            if text is None:
                path.unlink()
            else:
                path.write_text(text, encoding="utf-8")
            status, out = self.check()
            self.assertEqual(status, 1, out)
            self.assertIn("CHANGELOG.md has no heading of a version", out)

    def test_many_problems_are_cut_short(self) -> None:
        for number in range(release.SHOWN + 1):
            (self.spec / "cases" / f"{number}.yaml").write_text("x\n", encoding="utf-8")
        status, out = self.check()
        self.assertEqual(status, 1, out)
        self.assertIn("... and 1 more", out)

    def test_a_wrong_number_of_arguments_is_a_usage_error(self) -> None:
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(release.main([str(self.spec)]), 2)


if __name__ == "__main__":
    unittest.main()
