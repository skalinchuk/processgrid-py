"""Tests of the forbidden-terms check.

Run: ``python3 -m unittest discover -s security``. The term is a made-up word; the
tests also check that, in CI, it never reaches the output.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
# Made up, and assembled here so that the word itself is never in the repository: a
# repository whose list of terms happens to hold it still passes its own check.
TERM = "plum-vortex-kestrel".replace("-", "")
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}


class Repository(unittest.TestCase):
    """A scratch repository holding the security checks."""

    def setUp(self) -> None:
        """Create the repository with one commit."""
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        self.repo = self.root / "repo"
        shutil.copytree(
            HERE,
            self.repo / "security",
            ignore=shutil.ignore_patterns("__pycache__", "test_*"),
        )
        self.git("init", "-q", "-b", "main")
        self.commit("chore: initial")

    def git(self, *args: str, cwd: Path | None = None) -> str:
        """Run git in the repository."""
        done = subprocess.run(
            ["git", *args],
            cwd=cwd or self.repo,
            env={**os.environ, **GIT_ENV},
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout

    def commit(self, message: str) -> None:
        """Commit everything."""
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def write(self, name: str, text: str) -> None:
        """Write a file of the working tree."""
        path = self.repo / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def check(
        self, *args: str, terms: str = TERM, ci: bool = False, cwd: Path | None = None
    ) -> tuple[int, str]:
        """Run ``security/check.sh`` and return its status and all of its output."""
        env = {**os.environ, **GIT_ENV, "FORBIDDEN_TERMS": terms}
        env.pop("CI", None)
        if ci:
            env["CI"] = "true"
        done = subprocess.run(
            [str(self.repo / "security" / "check.sh"), "forbidden-terms", *args],
            cwd=cwd or self.repo,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr


class PathNames(Repository):
    """Every path name, in history and in the working tree, is searched."""

    def test_a_clean_repository_passes(self) -> None:
        status, out = self.check()
        self.assertEqual(status, 0, out)

    def test_a_name_whose_contents_exist_under_another_name_is_found(self) -> None:
        self.write("plain.txt", "same contents\n")
        self.write(f"{TERM}.txt", "same contents\n")
        self.write(f"docs/{TERM}/a.txt", "same contents\n")
        self.commit("docs: add notes")
        self.git("rm", "-q", "-r", f"{TERM}.txt", "docs")
        self.commit("docs: remove notes")
        status, out = self.check()
        self.assertEqual(status, 1, out)
        self.assertIn(f"path name {TERM}.txt in history", out)
        self.assertIn(f"path name docs/{TERM}/a.txt in history", out)

    def test_a_name_only_a_merge_adds_is_found(self) -> None:
        self.git("checkout", "-q", "-b", "side")
        self.write("side.txt", "side\n")
        self.commit("docs: side")
        self.git("checkout", "-q", "main")
        self.git("merge", "-q", "--no-commit", "--no-ff", "side")
        self.write(f"{TERM}.md", "side\n")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "chore: merge")
        self.git("rm", "-q", f"{TERM}.md")
        self.commit("chore: remove")
        self.git("branch", "-q", "-D", "side")
        status, out = self.check()
        self.assertEqual(status, 1, out)
        self.assertIn(f"path name {TERM}.md in history", out)

    def test_a_working_tree_name_is_found(self) -> None:
        self.write(f"{TERM}-notes.txt", "nothing to see\n")
        status, out = self.check()
        self.assertEqual(status, 1, out)
        self.assertIn(f"working tree path name {TERM}-notes.txt", out)


class TrustedScanner(Repository):
    """The scanner of one checkout searches another as data, and runs none of it."""

    def setUp(self) -> None:
        """Make a candidate clone whose own security scripts are hostile."""
        super().setUp()
        self.candidate = self.root / "candidate"
        self.git("clone", "-q", str(self.repo), str(self.candidate), cwd=self.root)
        hostile = "#!/usr/bin/env bash\necho CANDIDATE CODE RAN\nexit 0\n"
        for name in ("check.sh", "findings.py"):
            (self.candidate / "security" / name).write_text(hostile, encoding="utf-8")
        (self.candidate / f"{TERM}.txt").write_text("x\n", encoding="utf-8")

    def test_the_candidate_is_searched_by_the_trusted_scanner(self) -> None:
        status, out = self.check(str(self.candidate))
        self.assertEqual(status, 1, out)
        self.assertNotIn("CANDIDATE CODE RAN", out)
        self.assertIn("working tree path name", out)

    def test_the_candidate_acceptances_are_read_as_data(self) -> None:
        status, out = self.check(str(self.candidate))
        finding = next(
            line.split("finding id: ")[1]
            for line in out.splitlines()
            if "finding id" in line
        )
        accepted = self.candidate / "security" / "accepted-findings.txt"
        line = f"forbidden-terms {finding} 2999-12-31 A test acceptance.\n"
        accepted.write_text(line, encoding="utf-8")
        status, out = self.check(str(self.candidate))
        self.assertEqual(status, 0, out)

    def test_a_directory_that_is_not_a_clone_fails(self) -> None:
        status, out = self.check(str(self.root))
        self.assertEqual(status, 1, out)


class NothingNamedInCi(Repository):
    """In CI no output names a ref, path or pattern that a term may match."""

    def setUp(self) -> None:
        """Give the origin a branch, a tag and a file named with the term."""
        super().setUp()
        self.write(f"{TERM}/notes.txt", "notes\n")
        self.commit("docs: notes")
        self.git("branch", f"feature/{TERM}")
        self.git("tag", f"v0-{TERM}")
        self.git("rm", "-q", "-r", TERM)
        self.commit("docs: remove notes")
        self.clone = self.root / "clone"
        url = f"file://{self.repo}"
        self.git("clone", "-q", "--depth", "1", url, str(self.clone), cwd=self.root)

    def run_all(self, *args: str, ci: bool = True) -> tuple[int, str]:
        """Run ``security/check.sh`` with any control."""
        env = {**os.environ, **GIT_ENV, "FORBIDDEN_TERMS": TERM}
        env.pop("CI", None)
        if ci:
            env["CI"] = "true"
        done = subprocess.run(
            [str(self.repo / "security" / "check.sh"), *args],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr

    def test_fetching_and_searching_never_print_a_name(self) -> None:
        status, fetched = self.run_all("fetch-refs", str(self.clone))
        self.assertEqual(status, 0, fetched)
        refs = self.git("for-each-ref", "--format=%(refname)", cwd=self.clone)
        self.assertIn(f"refs/remotes/origin/feature/{TERM}", refs)
        self.assertIn(f"refs/tags/v0-{TERM}", refs)
        self.assertNotIn(TERM, fetched)
        status, out = self.run_all("forbidden-terms", str(self.clone))
        self.assertEqual(status, 1, out)
        self.assertIn("ref name #", out)
        self.assertIn("path name #", out)
        self.assertNotIn(TERM, out)

    def test_the_full_history_of_a_shallow_clone_is_fetched(self) -> None:
        self.run_all("fetch-refs", str(self.clone))
        shallow = self.git("rev-parse", "--is-shallow-repository", cwd=self.clone)
        self.assertEqual(shallow.strip(), "false")

    def test_a_failed_fetch_does_not_print_its_output(self) -> None:
        missing = self.root / f"gone-{TERM}"
        self.git("remote", "set-url", "origin", f"file://{missing}", cwd=self.clone)
        status, out = self.run_all("fetch-refs", str(self.clone))
        self.assertEqual(status, 1, out)
        self.assertIn("fetch-refs: FAIL", out)
        self.assertNotIn(TERM, out)

    def test_a_git_failure_does_not_print_its_output(self) -> None:
        broken = self.repo / ".git" / "refs" / "heads" / f"broken-{TERM}"
        broken.write_text("1234567890" * 4 + "\n", encoding="utf-8")
        status, out = self.check(ci=True)
        self.assertEqual(status, 1, out)
        self.assertIn("withheld", out)
        self.assertNotIn(TERM, out)
        status, out = self.check(ci=False)
        self.assertIn(TERM, out)

    def test_an_invalid_pattern_is_not_quoted(self) -> None:
        # Python's own messages quote fragments: "bad character range z-a",
        # "bad escape \\q", "unknown extension ?<w".
        for terms, fragment in (
            (f"{TERM}(", TERM),
            (f"{TERM}[z-a]", "z-a"),
            (f"{TERM}\\q", "\\q"),
            (f"{TERM}(?<w)", "?<w"),
        ):
            with self.subTest(terms=terms):
                status, out = self.check(terms=terms, ci=True)
                self.assertEqual(status, 1, out)
                self.assertIn("line 1 of FORBIDDEN_TERMS", out)
                self.assertNotIn(TERM, out)
                self.assertNotIn(fragment, out)


if __name__ == "__main__":
    unittest.main()
