"""Tests of ``conformance/check.sh``.

Run: ``python3 -m unittest discover -s conformance``.
"""

from __future__ import annotations

import functools
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import tarfile
import tempfile
import threading
import unittest
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from collections.abc import Callable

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

    def run_check(
        self, *args: str, local_archive: str | None = None
    ) -> tuple[int, str]:
        """Run ``conformance/check.sh`` and return its status and output.

        ``local_archive`` is the value of ``PROCESSGRID_SPEC_ARCHIVE``, unset by
        default.
        """
        env = {**os.environ, "GITHUB_OUTPUT": str(self.output)}
        env.pop("GITHUB_ACTIONS", None)
        env.pop("PROCESSGRID_SPEC_ARCHIVE", None)
        if local_archive is not None:
            env["PROCESSGRID_SPEC_ARCHIVE"] = local_archive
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
    member: str | None = None,
) -> Path:
    """Write a specification archive laid out as a release.

    ``member`` is the name of one more file, written as given: ``tarfile`` would
    strip a leading ``/`` from a name it takes from a path.
    """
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
        if member is not None:
            info = tarfile.TarInfo(member)
            info.size = len(b"unsafe\n")
            tar.addfile(info, io.BytesIO(b"unsafe\n"))
    return archive


def seal(spec: Path) -> None:
    """Write the ``CHANGELOG.md`` of 0.2.0 and the ``SHA256SUMS`` of ``spec``."""
    changelog = "# Changelog\n\n## [Unreleased]\n\n## [0.2.0] - 2026-01-01\n"
    (spec / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    lines = [
        f"{hashlib.sha256(path.read_bytes()).hexdigest()}  {path.relative_to(spec)}"
        for path in sorted(spec.rglob("*"))
        if path.is_file()
    ]
    (spec / "SHA256SUMS").write_text("\n".join(lines) + "\n", encoding="utf-8")


def sealed_archive(root: Path, tamper: Callable[[Path], None] | None = None) -> Path:
    """Write the archive of a release 0.2.0, sealed, then changed by ``tamper``."""
    top = "processgrid-spec-0.2.0"
    archive = release_archive(root, top)
    spec = root / "spec-src" / top
    seal(spec)
    if tamper is not None:
        tamper(spec)
    with tarfile.open(archive, "w:gz") as tar:
        tar.add(spec, arcname=top)
    return archive


def pin_archive(
    root: Path,
    archive: Path,
    version: str,
    digest: str | None = None,
    url: str | None = None,
) -> None:
    """Pin ``archive`` as ``version`` in ``conformance/spec-release.txt``.

    The pinned ``url`` is the archive's own unless ``url`` names another.
    """
    digest = digest or hashlib.sha256(archive.read_bytes()).hexdigest()
    url = url or f"file://{archive}"
    pin = f"version={version}\nurl={url}\nsha256={digest}\n"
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

    def test_an_absolute_member_fails_before_anything_is_unpacked(self) -> None:
        for member in ("/processgrid-spec-0.1.0/evil", "/evil"):
            archive = release_archive(self.root, member=member)
            pin_archive(self.root, archive, "0.1.0")
            status, out = self.fetch()
            self.assertEqual(status, 1, out)
            self.assertIn(f"unsafe member {member} in", out)
            self.assertNotIn("fetch: OK", out)
            self.assertFalse((self.root / "spec").exists())
            shutil.rmtree(self.root / "spec-src")

    def test_a_member_with_a_parent_component_fails(self) -> None:
        for member in (
            "processgrid-spec-0.1.0/../evil",
            "processgrid-spec-0.1.0/conformance/../../evil",
            "../evil",
            "processgrid-spec-0.1.0/..",
        ):
            archive = release_archive(self.root, member=member)
            pin_archive(self.root, archive, "0.1.0")
            status, out = self.fetch()
            self.assertEqual(status, 1, out)
            self.assertIn(f"unsafe member {member} in", out)
            self.assertFalse((self.root / "spec").exists())
            self.assertFalse((self.root / "evil").exists())
            shutil.rmtree(self.root / "spec-src")

    def test_a_name_that_only_contains_two_dots_is_safe(self) -> None:
        archive = release_archive(self.root, member="processgrid-spec-0.1.0/a..b")
        pin_archive(self.root, archive, "0.1.0")
        status, out = self.fetch()
        self.assertEqual(status, 0, out)
        self.assertTrue((self.root / "spec" / "a..b").is_file())

    def test_an_archive_without_the_result_schema_fails(self) -> None:
        pin_archive(self.root, release_archive(self.root, result_schema=False), "0.1.0")
        status, out = self.fetch()
        self.assertEqual(status, 1, out)
        self.assertIn("no conformance/result.schema.json", out)
        self.assertNotIn("fetch: OK", out)
        self.assertFalse((self.root / "spec").exists())

    def test_a_failure_leaves_an_earlier_unpacked_copy_alone(self) -> None:
        (self.root / "spec").mkdir()
        (self.root / "spec" / "earlier").write_text("kept\n", encoding="utf-8")
        pin_archive(self.root, release_archive(self.root), "0.1.0", "0" * 64)
        status, out = self.fetch()
        self.assertEqual(status, 1, out)
        self.assertEqual([p.name for p in (self.root / "spec").iterdir()], ["earlier"])

    def test_an_uncreatable_destination_fails(self) -> None:
        pin_archive(self.root, release_archive(self.root), "0.1.0")
        (self.root / "plain-file").write_text("a file\n", encoding="utf-8")
        status, out = self.run_check("fetch", str(self.root / "plain-file" / "spec"))
        self.assertEqual(status, 1, out)
        self.assertIn("cannot create the directory", out)
        self.assertNotIn("fetch: OK", out)
        self.assertEqual((self.root / "plain-file").read_text(), "a file\n")

    @unittest.skipIf(os.geteuid() == 0, "permissions do not bind the superuser")
    def test_a_failed_replacement_keeps_the_earlier_copy(self) -> None:
        pin_archive(self.root, release_archive(self.root), "0.1.0")
        locked = self.root / "locked"
        (locked / "spec").mkdir(parents=True)
        (locked / "spec" / "earlier").write_text("kept\n", encoding="utf-8")
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        status, out = self.run_check("fetch", str(locked / "spec"))
        self.assertEqual(status, 1, out)
        self.assertIn(f"cannot write in {locked}", out)
        self.assertNotIn("fetch: OK", out)
        self.assertEqual([p.name for p in (locked / "spec").iterdir()], ["earlier"])
        self.assertEqual([p.name for p in locked.iterdir()], ["spec"])

    def test_an_earlier_copy_is_replaced_whole(self) -> None:
        pin_archive(self.root, release_archive(self.root), "0.1.0")
        (self.root / "spec").mkdir()
        (self.root / "spec" / "earlier").write_text("gone\n", encoding="utf-8")
        status, out = self.fetch()
        self.assertEqual(status, 0, out)
        self.assertEqual(
            sorted(p.name for p in (self.root / "spec").iterdir()), ["conformance"]
        )
        self.assertEqual(
            [p.name for p in self.root.iterdir() if p.name.startswith(".")], []
        )

    def test_an_unpublished_release_is_named_as_such(self) -> None:
        empty = self.root / "published"
        empty.mkdir()
        handler = functools.partial(Quiet, directory=str(empty))
        with http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            self.addCleanup(server.shutdown)
            host, port = server.server_address[0], server.server_address[1]
            url = f"http://{host!s}:{port}/processgrid-spec-0.1.0.tar.gz"
            pin_archive(self.root, release_archive(self.root), "0.1.0", url=url)
            status, out = self.fetch()
        self.assertEqual(status, 1, out)
        self.assertIn("specification 0.1.0 not yet published", out)
        self.assertIn("answers 404", out)
        self.assertFalse((self.root / "spec").exists())


class Quiet(http.server.SimpleHTTPRequestHandler):
    """A file server that does not log every request."""

    def log_message(self, *_: object) -> None:
        """Log nothing."""


class LocalArchive(Repository):
    """``PROCESSGRID_SPEC_ARCHIVE`` names a local copy, checked like a download."""

    def setUp(self) -> None:
        """Pin a release whose url cannot be downloaded: only a local copy works."""
        super().setUp()
        self.archive = release_archive(self.root)
        self.nowhere = f"file://{self.root / 'nowhere.tar.gz'}"

    def fetch(self, local_archive: str | None) -> tuple[int, str]:
        """Fetch into ``spec`` with ``local_archive`` as the local copy."""
        return self.run_check(
            "fetch", str(self.root / "spec"), local_archive=local_archive
        )

    def test_the_local_archive_is_used_instead_of_the_url(self) -> None:
        pin_archive(self.root, self.archive, "0.1.0", url=self.nowhere)
        status, out = self.fetch(str(self.archive))
        self.assertEqual(status, 0, out)
        self.assertIn(f"from {self.archive}", out)
        self.assertTrue((self.root / "spec" / "conformance" / "cases").is_dir())

    def test_a_local_archive_with_one_byte_changed_fails(self) -> None:
        pin_archive(self.root, self.archive, "0.1.0", url=self.nowhere)
        data = bytearray(self.archive.read_bytes())
        data[len(data) // 2] ^= 0x01
        changed = self.root / "changed.tar.gz"
        changed.write_bytes(bytes(data))
        status, out = self.fetch(str(changed))
        self.assertEqual(status, 1, out)
        self.assertIn(f"digest mismatch for {changed}", out)
        self.assertFalse((self.root / "spec").exists())

    def test_a_local_archive_of_another_version_fails(self) -> None:
        pin_archive(self.root, self.archive, "9.9.9", url=self.nowhere)
        status, out = self.fetch(str(self.archive))
        self.assertEqual(status, 1, out)
        self.assertIn("not the pinned version 9.9.9", out)
        self.assertFalse((self.root / "spec").exists())

    def test_a_missing_local_archive_fails(self) -> None:
        pin_archive(self.root, self.archive, "0.1.0")
        missing = self.root / "missing.tar.gz"
        status, out = self.fetch(str(missing))
        self.assertEqual(status, 1, out)
        self.assertIn(f"PROCESSGRID_SPEC_ARCHIVE names {missing}, which is not", out)
        self.assertFalse((self.root / "spec").exists())

    def test_archive_writes_the_checked_archive_only(self) -> None:
        pin_archive(self.root, self.archive, "0.1.0", url=self.nowhere)
        out_file = self.root / "out" / "spec.tar.gz"
        status, out = self.run_check(
            "archive", str(out_file), local_archive=str(self.archive)
        )
        self.assertEqual(status, 0, out)
        self.assertIn("archive: OK (specification 0.1.0", out)
        self.assertEqual(out_file.read_bytes(), self.archive.read_bytes())
        out_file.unlink()
        pin_archive(self.root, self.archive, "9.9.9", url=self.nowhere)
        status, out = self.run_check(
            "archive", str(out_file), local_archive=str(self.archive)
        )
        self.assertEqual(status, 1, out)
        self.assertIn("not the pinned version 9.9.9", out)
        self.assertFalse(out_file.exists())

    def test_archive_to_an_uncreatable_destination_fails(self) -> None:
        pin_archive(self.root, self.archive, "0.1.0", url=self.nowhere)
        (self.root / "plain-file").write_text("a file\n", encoding="utf-8")
        status, out = self.run_check(
            "archive",
            str(self.root / "plain-file" / "spec.tar.gz"),
            local_archive=str(self.archive),
        )
        self.assertEqual(status, 1, out)
        self.assertIn("cannot create the directory", out)
        self.assertNotIn("archive: OK", out)

    def test_archive_over_a_directory_fails_and_keeps_it(self) -> None:
        pin_archive(self.root, self.archive, "0.1.0", url=self.nowhere)
        target = self.root / "out" / "spec.tar.gz"
        target.mkdir(parents=True)
        (target / "earlier").write_text("kept\n", encoding="utf-8")
        status, out = self.run_check(
            "archive", str(target), local_archive=str(self.archive)
        )
        self.assertEqual(status, 1, out)
        self.assertIn("is a directory", out)
        self.assertNotIn("archive: OK", out)
        self.assertEqual([p.name for p in target.iterdir()], ["earlier"])

    @unittest.skipIf(os.geteuid() == 0, "permissions do not bind the superuser")
    def test_archive_that_cannot_replace_keeps_the_earlier_file(self) -> None:
        pin_archive(self.root, self.archive, "0.1.0", url=self.nowhere)
        locked = self.root / "locked"
        locked.mkdir()
        target = locked / "spec.tar.gz"
        target.write_text("earlier\n", encoding="utf-8")
        locked.chmod(0o555)
        self.addCleanup(locked.chmod, 0o755)
        status, out = self.run_check(
            "archive", str(target), local_archive=str(self.archive)
        )
        self.assertEqual(status, 1, out)
        self.assertIn(f"cannot write in {locked}", out)
        self.assertNotIn("archive: OK", out)
        self.assertEqual(target.read_text(), "earlier\n")

    def test_archive_replaces_an_earlier_file(self) -> None:
        pin_archive(self.root, self.archive, "0.1.0", url=self.nowhere)
        target = self.root / "out" / "spec.tar.gz"
        target.parent.mkdir()
        target.write_text("earlier\n", encoding="utf-8")
        status, out = self.run_check(
            "archive", str(target), local_archive=str(self.archive)
        )
        self.assertEqual(status, 0, out)
        self.assertEqual(target.read_bytes(), self.archive.read_bytes())
        self.assertEqual([p.name for p in target.parent.iterdir()], ["spec.tar.gz"])

    def test_an_unset_or_empty_variable_downloads_the_url(self) -> None:
        for value in (None, ""):
            pin_archive(self.root, self.archive, "0.1.0", url=self.nowhere)
            status, out = self.fetch(value)
            self.assertEqual(status, 1, out)
            self.assertIn(f"cannot download {self.nowhere}", out)
            self.assertFalse((self.root / "spec").exists())
            pin_archive(self.root, self.archive, "0.1.0")
            status, out = self.fetch(value)
            self.assertEqual(status, 0, out)
            self.assertIn(f"from file://{self.archive}", out)
            shutil.rmtree(self.root / "spec")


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


class Candidate(Repository):
    """``candidate`` runs a later release from a local archive given with its digest."""

    def setUp(self) -> None:
        """Pin 0.1.0, give 0.2.0 as a local archive, and make a place for ``uv``."""
        super().setUp()
        pin_archive(self.root, release_archive(self.root), "0.1.0")
        source = self.root / "later"
        source.mkdir()
        self.archive = sealed_archive(source)
        self.digest = hashlib.sha256(self.archive.read_bytes()).hexdigest()
        self.bin = self.root / "bin"
        self.bin.mkdir()
        self.calls = self.root / "uv-calls"
        self.written = self.root / "stand-in-result.json"
        self.outcome("pass")

    def outcome(self, outcome: str) -> None:
        """Make the stand-in runner write a result whose one case has ``outcome``."""
        entry: dict[str, object] = {"id": "empty-flow", "outcome": outcome}
        if outcome == "skip":
            entry["reason"] = "not yet"
        totals = dict.fromkeys(("pass", "fail", "skip", "error"), 0)
        totals[outcome] = 1
        data = {
            "formatVersion": 1,
            "engine": {"name": "processgrid", "version": "0.1.0"},
            "specVersion": "0.2.0",
            "cases": [entry],
            "totals": {"cases": 1, **totals},
        }
        self.written.write_text(json.dumps(data), encoding="utf-8")

    def uv(self, status: int, *, result: bool = True) -> None:
        """Write a ``uv`` that records its arguments and exits with ``status``.

        With ``result``, it writes the stand-in result where the runner would.
        """
        write = f'cp {self.written} "$7"\n' if result else ""
        uv = self.bin / "uv"
        uv.write_text(
            f'#!/usr/bin/env bash\necho "$@" >> {self.calls}\n{write}exit {status}\n',
            encoding="utf-8",
        )
        uv.chmod(0o755)

    def sealed(self, name: str, tamper: Callable[[Path], None]) -> tuple[Path, str]:
        """Return an archive of 0.2.0 that ``tamper`` changed after it was sealed."""
        other = self.root / name
        other.mkdir()
        archive = sealed_archive(other, tamper)
        return archive, hashlib.sha256(archive.read_bytes()).hexdigest()

    def candidate(self, *args: str) -> tuple[int, str]:
        """Run ``candidate`` with the stand-in ``uv`` first on the path."""
        path = f"{self.bin}{os.pathsep}{os.environ.get('PATH', '')}"
        os.environ["PATH"], previous = path, os.environ.get("PATH", "")
        try:
            return self.run_check("candidate", *args)
        finally:
            os.environ["PATH"] = previous

    def test_the_release_is_checked_unpacked_and_run_as_a_candidate(self) -> None:
        self.uv(0)
        result = str(self.root / "candidate.json")
        status, out = self.candidate(str(self.archive), "0.2.0", self.digest, result)
        self.assertEqual(status, 0, out)
        self.assertIn(f"candidate: specification 0.2.0, sha256 {self.digest}", out)
        self.assertIn("(pinned: 0.1.0)", out)
        self.assertIn("candidate: OK (specification 0.2.0", out)
        self.assertIn("release: OK (3 files listed in SHA256SUMS", out)
        self.assertIn("conformance: OK (1/1 passed, 0 http skipped as an engine", out)
        call = self.calls.read_text(encoding="utf-8")
        self.assertIn("scripts/conformance_runner.py", call)
        self.assertIn(f"{result} --spec-version 0.2.0 --candidate", call)

    def test_a_failing_run_fails(self) -> None:
        self.uv(1)
        status, out = self.candidate(str(self.archive), "0.2.0", self.digest)
        self.assertEqual(status, 1, out)
        self.assertIn("candidate: FAIL (specification 0.2.0", out)
        self.assertIn(
            "reports/conformance-candidate-0.2.0.json", self.calls.read_text()
        )

    def test_a_run_without_a_result_fails(self) -> None:
        self.uv(0, result=False)
        status, out = self.candidate(str(self.archive), "0.2.0", self.digest)
        self.assertEqual(status, 1, out)
        self.assertIn("the runner wrote no result file", out)

    def test_a_result_that_is_not_a_claim_as_an_engine_fails(self) -> None:
        for outcome in ("skip", "fail"):
            self.outcome(outcome)
            self.uv(0)
            status, out = self.candidate(str(self.archive), "0.2.0", self.digest)
            self.assertEqual(status, 1, out)
            self.assertIn(f"case empty-flow: {outcome}", out)
            self.assertIn("is not that of a claim as an engine", out)

    def test_an_archive_that_is_not_whole_fails_before_anything_runs(self) -> None:
        self.uv(0)
        cases_dir = "conformance/cases/flow"
        tampers: list[tuple[str, Callable[[Path], None], str]] = [
            (
                "lost",
                lambda spec: (spec / cases_dir / "empty-flow.yaml").unlink(),
                f"{cases_dir}/empty-flow.yaml, listed in SHA256SUMS, is missing",
            ),
            (
                "changed",
                lambda spec: (spec / cases_dir / "empty-flow.yaml").write_text("x\n"),
                f"{cases_dir}/empty-flow.yaml has the SHA-256",
            ),
            (
                "added",
                lambda spec: (spec / cases_dir / "extra.yaml").write_text("x\n"),
                f"{cases_dir}/extra.yaml is not listed in SHA256SUMS",
            ),
            (
                "unlisted",
                lambda spec: (spec / "SHA256SUMS").write_text(""),
                "SHA256SUMS lists no file",
            ),
            (
                "unsummed",
                lambda spec: (spec / "SHA256SUMS").unlink(),
                "the archive has no SHA256SUMS",
            ),
            (
                "older",
                lambda spec: (spec / "CHANGELOG.md").write_text("## [0.1.0]\n"),
                "CHANGELOG.md gives the version 0.1.0, not 0.2.0",
            ),
        ]
        for name, tamper, message in tampers:
            archive, digest = self.sealed(name, tamper)
            status, out = self.candidate(str(archive), "0.2.0", digest)
            self.assertEqual(status, 1, out)
            self.assertIn(message, out)
            self.assertIn("is not the whole release 0.2.0", out)
        self.assertFalse(self.calls.exists())

    def test_a_wrong_digest_fails_before_anything_runs(self) -> None:
        self.uv(0)
        status, out = self.candidate(str(self.archive), "0.2.0", "0" * 64)
        self.assertEqual(status, 1, out)
        self.assertIn(f"digest mismatch for {self.archive}: candidate {'0' * 64}", out)
        self.assertFalse(self.calls.exists())

    def test_the_archive_of_another_version_fails(self) -> None:
        self.uv(0)
        status, out = self.candidate(str(self.archive), "0.3.0", self.digest)
        self.assertEqual(status, 1, out)
        self.assertIn("not the candidate version 0.3.0", out)
        self.assertFalse(self.calls.exists())

    def test_an_unsafe_member_fails(self) -> None:
        self.uv(0)
        other = self.root / "unsafe"
        other.mkdir()
        unsafe = release_archive(other, "processgrid-spec-0.2.0", member="../evil")
        digest = hashlib.sha256(unsafe.read_bytes()).hexdigest()
        status, out = self.candidate(str(unsafe), "0.2.0", digest)
        self.assertEqual(status, 1, out)
        self.assertIn("unsafe member ../evil", out)
        self.assertFalse(self.calls.exists())

    def test_missing_or_malformed_arguments_fail(self) -> None:
        self.uv(0)
        cases = [
            ((), "usage: conformance/check.sh candidate"),
            ((str(self.archive), "0.2.0"), "usage: conformance/check.sh candidate"),
            ((str(self.archive), "latest", self.digest), "is not a version"),
            ((str(self.archive), "0.2.0", "ABC"), "is not 64 lowercase"),
            ((str(self.root / "none.tar.gz"), "0.2.0", self.digest), "is not a file"),
        ]
        for args, message in cases:
            status, out = self.candidate(*args)
            self.assertEqual(status, 1, out)
            self.assertIn(message, out)
        self.assertFalse(self.calls.exists())

    def test_an_archive_without_cases_fails(self) -> None:
        self.uv(0)
        spec = self.root / "bare" / "processgrid-spec-0.2.0"
        spec.mkdir(parents=True)
        (spec / "README.md").write_text("no cases\n", encoding="utf-8")
        bare = self.root / "bare.tar.gz"
        with tarfile.open(bare, "w:gz") as tar:
            tar.add(spec, arcname="processgrid-spec-0.2.0")
        digest = hashlib.sha256(bare.read_bytes()).hexdigest()
        status, out = self.candidate(str(bare), "0.2.0", digest)
        self.assertEqual(status, 1, out)
        self.assertIn("no conformance/cases directory", out)
        self.assertFalse(self.calls.exists())


if __name__ == "__main__":
    unittest.main()
