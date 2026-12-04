"""Tests of ``conformance/check.sh``.

Run: ``python3 -m unittest discover -s conformance``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent


class Repository(unittest.TestCase):
    """A scratch repository with the conformance directory."""

    def setUp(self) -> None:
        """Make a repository with the conformance directory and no verifier yet."""
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(
            HERE,
            self.root / "conformance",
            ignore=shutil.ignore_patterns("__pycache__", "test_*"),
        )
        (self.root / "scripts").mkdir()
        self.output = self.root / "github-output"

    def engine(self, body: str) -> None:
        """Write a stand-in ``scripts/verify.sh`` with ``body``."""
        verify = self.root / "scripts" / "verify.sh"
        verify.write_text(f"#!/usr/bin/env bash\n{body}\n", encoding="utf-8")
        verify.chmod(0o755)

    def run_check(self, *args: str) -> tuple[int, str]:
        """Run ``conformance/check.sh`` and return its status and output."""
        env = {**os.environ, "GITHUB_OUTPUT": str(self.output)}
        env.pop("GITHUB_ACTIONS", None)
        done = subprocess.run(
            [str(self.root / "conformance" / "check.sh"), *args],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr

    def outputs(self) -> str:
        """Return what the run wrote for the workflow."""
        return self.output.read_text() if self.output.exists() else ""


class Slots(Repository):
    """Only a successful listing of the engine's checks decides which slots run."""

    def test_a_missing_verifier_fails(self) -> None:
        for command in ("slots", "conformance", "evals", "authoring-evals"):
            status, out = self.run_check(command)
            self.assertEqual(status, 1, out)
            self.assertIn("missing", out)
        self.assertNotIn("=false", self.outputs())

    def test_a_failing_listing_fails(self) -> None:
        self.engine('echo "broken" >&2; exit 3')
        status, out = self.run_check("slots")
        self.assertEqual(status, 1, out)
        self.assertIn("exited with 3", out)
        self.assertNotIn("=false", self.outputs())

    def test_an_empty_listing_fails(self) -> None:
        self.engine("exit 0")
        status, out = self.run_check("slots")
        self.assertEqual(status, 1, out)
        self.assertIn("named no check", out)

    def test_an_engine_without_slots_skips_them(self) -> None:
        self.engine('[ "$1" = --list ] && printf "format\\ntests\\n"')
        status, out = self.run_check("slots")
        self.assertEqual(status, 0, out)
        self.assertEqual(
            self.outputs(),
            "conformance=false\nevals=false\nauthoring-evals=false\n",
        )
        status, out = self.run_check("evals")
        self.assertEqual(status, 0, out)
        self.assertIn("evals skipped", out)

    def test_a_listed_slot_is_active_and_runs(self) -> None:
        self.engine(
            'if [ "$1" = --list ]; then printf "tests\\nevals\\n"; exit 0; fi\n'
            'echo "ran $1"; exit 4'
        )
        status, out = self.run_check("slots")
        self.assertEqual(status, 0, out)
        self.assertIn("evals=true", self.outputs())
        self.assertIn("conformance=false", self.outputs())
        status, out = self.run_check("evals")
        self.assertEqual(status, 4, out)
        self.assertIn("ran evals", out)


def release_archive(
    root: Path,
    top: str = "processgrid-spec-0.1.0",
    *,
    result_schema: bool = True,
    stray: str | None = None,
) -> Path:
    """Write a specification archive laid out as a release."""
    spec = root / "spec-src" / top
    case = spec / "conformance" / "cases" / "flow" / "empty-flow.yaml"
    case.parent.mkdir(parents=True)
    case.write_text("id: empty-flow\n", encoding="utf-8")
    if result_schema:
        shutil.copy(HERE / "testdata" / "result.schema.json", spec / "conformance")
    archive = root / "spec.tar.gz"
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(spec, arcname=top)
        if stray is not None:
            extra = root / "spec-src" / stray
            extra.write_text("stray\n", encoding="utf-8")
            tar.add(extra, arcname=stray)
    return archive


def pin_archive(
    root: Path, archive: Path, version: str, digest: str | None = None
) -> None:
    """Pin ``archive`` as ``version`` in ``conformance/spec-release.txt``."""
    digest = digest or hashlib.sha256(archive.read_bytes()).hexdigest()
    pin = f"version={version}\nurl=file://{archive}\nsha256={digest}\n"
    (root / "conformance" / "spec-release.txt").write_text(pin, "utf-8")


class Fetch(Repository):
    """``fetch`` accepts only the pinned bytes, laid out as the pinned release."""

    def fetch(self) -> tuple[int, str]:
        """Fetch the pinned archive into ``spec`` and return the status and output."""
        return self.run_check("fetch", str(self.root / "spec"))

    def test_the_pinned_release_is_unpacked(self) -> None:
        pin_archive(self.root, release_archive(self.root), "0.1.0")
        status, out = self.fetch()
        self.assertEqual(status, 0, out)
        self.assertIn("fetch: OK (specification 0.1.0", out)
        self.assertTrue(
            (self.root / "spec" / "conformance" / "result.schema.json").is_file()
        )

    def test_a_wrong_digest_fails_before_anything_is_unpacked(self) -> None:
        pin_archive(self.root, release_archive(self.root), "0.1.0", "0" * 64)
        status, out = self.fetch()
        self.assertEqual(status, 1, out)
        self.assertIn("digest mismatch", out)
        self.assertFalse((self.root / "spec").exists())

    def test_the_archive_of_another_version_fails(self) -> None:
        pin_archive(self.root, release_archive(self.root), "9.9.9")
        status, out = self.fetch()
        self.assertEqual(status, 1, out)
        self.assertIn("not the pinned version 9.9.9", out)
        self.assertNotIn("fetch: OK", out)
        self.assertFalse((self.root / "spec").exists())

    def test_an_archive_without_the_release_directory_fails(self) -> None:
        pin_archive(self.root, release_archive(self.root, "spec"), "0.1.0")
        status, out = self.fetch()
        self.assertEqual(status, 1, out)
        self.assertIn("not the pinned version 0.1.0", out)

    def test_a_second_top_level_entry_fails(self) -> None:
        pin_archive(self.root, release_archive(self.root, stray="NOTES"), "0.1.0")
        status, out = self.fetch()
        self.assertEqual(status, 1, out)
        self.assertIn("not the pinned version 0.1.0", out)

    def test_an_archive_without_the_result_schema_fails(self) -> None:
        pin_archive(self.root, release_archive(self.root, result_schema=False), "0.1.0")
        status, out = self.fetch()
        self.assertEqual(status, 1, out)
        self.assertIn("no conformance/result.schema.json", out)
        self.assertNotIn("fetch: OK", out)


class ConformanceSlot(Repository):
    """The active slot, end to end: fetch, run the engine, judge its result."""

    def setUp(self) -> None:
        """Pin a local specification archive and add an engine that writes $RESULT."""
        super().setUp()
        pin_archive(self.root, release_archive(self.root), "0.1.0")
        self.engine(
            'if [ "$1" = --list ]; then echo conformance; exit 0; fi\n'
            'printf "%s" "$RESULT" > "$3"'
        )

    def conformance(self, data: object) -> tuple[int, str]:
        """Run the slot with the engine writing ``data`` as its result."""
        os.environ["RESULT"] = json.dumps(data)
        self.addCleanup(os.environ.pop, "RESULT", None)
        return self.run_check("conformance", str(self.root / "result.json"))

    def result(self, version: object) -> dict[str, object]:
        """Return a complete passing result with ``engine.version`` set."""
        return {
            "formatVersion": 1,
            "engine": {"name": "processgrid", "version": version},
            "specVersion": "0.1.0",
            "cases": [{"id": "empty-flow", "outcome": "pass"}],
            "totals": {"cases": 1, "pass": 1, "fail": 0, "skip": 0, "error": 0},
        }

    def test_a_valid_result_passes(self) -> None:
        status, out = self.conformance(self.result("0.1.0"))
        self.assertEqual(status, 0, out)
        self.assertIn("conformance: OK (1/1 passed", out)

    def test_a_result_the_schema_rejects_fails(self) -> None:
        status, out = self.conformance(self.result(17))
        self.assertEqual(status, 1, out)
        self.assertIn("schema: $.engine.version", out)


if __name__ == "__main__":
    unittest.main()
