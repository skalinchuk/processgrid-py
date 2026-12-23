"""Tests of the release checks: ``python3 -m unittest discover -s release``.

Standard library only, like the checks. The schema cases name a witness document: one
the old schema accepts and the new one rejects, for every change judged breaking.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import releasing

HERE = Path(__file__).resolve().parent
GIT_ENV = {
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
    "GIT_AUTHOR_NAME": "test",
    "GIT_AUTHOR_EMAIL": "test@example.invalid",
    "GIT_COMMITTER_NAME": "test",
    "GIT_COMMITTER_EMAIL": "test@example.invalid",
}

OPEN = {"type": "object", "properties": {"name": {"type": "string"}}}
CLOSED = {**OPEN, "additionalProperties": False}


def with_label(schema: dict[str, object], label: object) -> dict[str, object]:
    """Return ``schema`` with a ``label`` property of the given schema."""
    properties = dict(releasing.as_dict(schema["properties"]) or {})
    properties["label"] = label
    return {**schema, "properties": properties}


def level(old: object, new: object) -> str:
    """Return the change level between two schemas."""
    changes = releasing.Changes([])
    releasing.compare(old, new, "s", changes)
    return changes.level


class SchemaLevels(unittest.TestCase):
    """The level of a schema change follows which documents stay valid."""

    def test_property_added_to_an_open_object_breaks(self) -> None:
        # Witness: {"label": 7}, valid before (any value), invalid after (not a string).
        new = with_label(OPEN, {"type": "string"})
        self.assertEqual(level(OPEN, new), "major")

    def test_property_added_to_a_closed_object_adds(self) -> None:
        # Before, any "label" was rejected; now some are accepted.
        new = with_label(CLOSED, {"type": "string"})
        self.assertEqual(level(CLOSED, new), "minor")

    def test_property_added_that_accepts_anything_adds(self) -> None:
        self.assertEqual(level(OPEN, with_label(OPEN, {})), "minor")

    def test_property_added_is_judged_against_additional_properties(self) -> None:
        old = {**OPEN, "additionalProperties": {"type": "string"}}
        # Witness: {"label": "x"}, valid before, invalid after.
        self.assertEqual(level(old, with_label(old, {"type": "integer"})), "major")
        widened = with_label(old, {"type": ["string", "integer"]})
        self.assertEqual(level(old, widened), "minor")

    def test_property_added_under_a_pattern_is_breaking(self) -> None:
        old = {**OPEN, "patternProperties": {"^la": {"type": "string"}}}
        self.assertEqual(level(old, with_label(old, {"type": "string"})), "major")

    def test_property_removed_from_an_open_object_adds(self) -> None:
        old = with_label(OPEN, {"type": "string"})
        self.assertEqual(level(old, OPEN), "minor")

    def test_property_removed_from_a_closed_object_breaks(self) -> None:
        # Witness: {"label": "x"}, valid before, rejected as an extra property after.
        old = with_label(CLOSED, {"type": "string"})
        self.assertEqual(level(old, CLOSED), "major")

    def test_an_unknown_keyword_is_breaking(self) -> None:
        # Unknown to the comparison, so it cannot tell what the keyword accepts.
        self.assertEqual(level(OPEN, {**OPEN, "x-check": True}), "major")

    def test_conditional_and_dependent_keywords_are_breaking(self) -> None:
        # Witness: {"name": "x"}, valid before, missing "label" after.
        dependent = {**OPEN, "dependentRequired": {"name": ["label"]}}
        self.assertEqual(level(OPEN, dependent), "major")
        conditional = {
            **OPEN,
            "if": {"required": ["name"]},
            "then": {"minProperties": 2},
        }
        self.assertEqual(level(OPEN, conditional), "major")
        self.assertEqual(level(dependent, OPEN), "minor")

    def test_identity_keywords_are_breaking(self) -> None:
        self.assertEqual(level(OPEN, {**OPEN, "$id": "https://example.org/a"}), "major")

    def test_annotations_are_a_patch(self) -> None:
        described = {**OPEN, "description": "A thing.", "examples": [{}]}
        self.assertEqual(level(OPEN, described), "patch")

    def test_false_to_a_schema_adds(self) -> None:
        self.assertEqual(level(False, {"type": "string"}), "minor")
        self.assertEqual(level({"type": "string"}, False), "major")


class Repository(unittest.TestCase):
    """A scratch repository holding the release checks and a package version."""

    def setUp(self) -> None:
        """Create the repository with an initial commit."""
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(
            HERE,
            self.root / "release",
            # The accepted subjects name commits of this repository alone.
            ignore=shutil.ignore_patterns(
                "__pycache__", "test_*", "accepted-subjects.txt"
            ),
        )
        self.git("init", "-q", "-b", "main")
        self.set_version("0.1.0")
        self.commit("feat: initial")

    def git(self, *args: str) -> str:
        """Run git in the repository."""
        done = subprocess.run(
            ["git", *args],
            cwd=self.root,
            env={**os.environ, **GIT_ENV},
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout

    def set_version(self, version: str) -> None:
        """Write the package metadata with ``version``."""
        text = f'[project]\nname = "sample"\nversion = "{version}"\n'
        (self.root / "pyproject.toml").write_text(text, encoding="utf-8")

    def write_schema(self, schema: object) -> None:
        """Publish ``schema`` as ``schemas/thing.schema.json``."""
        path = self.root / "schemas" / "thing.schema.json"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(schema), encoding="utf-8")

    def commit(self, message: str) -> None:
        """Commit everything."""
        self.git("add", "-A")
        self.git("commit", "-q", "--allow-empty", "-m", message)

    def check(self, *args: str) -> tuple[int, str]:
        """Run ``release/check.sh`` and return its exit status and output."""
        done = subprocess.run(
            [str(self.root / "release" / "check.sh"), *args],
            cwd=self.root,
            env={**os.environ, **GIT_ENV},
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr


LONG = "fix: " + "a subject longer than the limit of the conventional commit rule " * 2
"""A conventional subject of more than 72 characters."""


class CommitsCommand(Repository):
    """``release/check.sh commits`` and the subjects accepted over the length limit."""

    def head(self) -> str:
        """Return the hash of the last commit."""
        return self.git("rev-parse", "HEAD").strip()

    def accept(self, *lines: str) -> None:
        """Write ``release/accepted-subjects.txt`` with a header and ``lines``."""
        text = "# Subjects made before the limit was checked.\n\n" + "".join(
            f"{line}\n" for line in lines
        )
        path = self.root / "release" / "accepted-subjects.txt"
        path.write_text(text, encoding="utf-8")

    def test_a_listed_long_subject_is_accepted_and_counted(self) -> None:
        self.commit(LONG)
        self.accept(self.head())
        self.commit("fix: a short subject")
        status, out = self.check("commits")
        self.assertEqual(status, 0, out)
        self.assertIn("commits: 1 subject(s) over 72 characters accepted", out)
        self.assertIn("(1 listed)", out)
        self.assertIn("commits: OK (3 conventional commits in HEAD)", out)

    def test_a_long_subject_that_is_not_listed_fails(self) -> None:
        self.commit(LONG)
        listed = self.head()
        self.commit(LONG + " again")
        self.accept(listed)
        status, out = self.check("commits")
        self.assertEqual(status, 1, out)
        self.assertIn("characters, more than 72", out)
        self.assertIn("commits: FAIL (1 of 3 not conventional in HEAD)", out)

    def test_a_long_subject_fails_without_the_file(self) -> None:
        self.commit(LONG)
        status, out = self.check("commits")
        self.assertEqual(status, 1, out)
        self.assertNotIn("accepted", out)

    def test_every_other_rule_applies_to_a_listed_subject(self) -> None:
        for subject in (LONG + ".", "feature: " + LONG[5:], LONG[5:]):
            with self.subTest(subject=subject):
                self.commit(subject)
                self.accept(self.head())
                status, out = self.check("commits", "HEAD~1..HEAD")
                self.assertEqual(status, 1, out)
                self.assertIn("commits: FAIL (1 of 1 not conventional", out)

    def test_a_listed_subject_within_the_limit_is_stale(self) -> None:
        self.commit(LONG)
        long = self.head()
        self.commit("fix: a short subject")
        self.accept(long, self.head())
        status, out = self.check("commits")
        self.assertEqual(status, 1, out)
        self.assertIn(f"{self.head()}: its subject is 20 characters, within 72", out)
        self.assertIn("commits: FAIL (1 of the 2 commits listed", out)

    def test_a_listed_commit_outside_the_history_is_stale(self) -> None:
        self.commit(LONG)
        listed = self.head()
        self.git("checkout", "-q", "-b", "other", "HEAD~1")
        self.commit("fix: on another line")
        self.accept(listed)
        status, out = self.check("commits")
        self.assertEqual(status, 1, out)
        self.assertIn(f"{listed}: not a commit in the history of HEAD", out)
        self.accept("0" * 40)
        status, out = self.check("commits")
        self.assertEqual(status, 1, out)
        self.assertIn("not a commit in the history of HEAD", out)

    def test_a_listed_commit_before_the_range_is_in_its_history(self) -> None:
        self.commit(LONG)
        self.accept(self.head())
        self.git("tag", "v0.1.0")
        self.commit("fix: after the release")
        status, out = self.check("commits")
        self.assertEqual(status, 0, out)
        self.assertIn("commits: 0 subject(s) over 72 characters accepted", out)
        self.assertIn("commits: OK (1 conventional commits in v0.1.0..HEAD)", out)

    def test_an_empty_or_malformed_file_fails(self) -> None:
        self.commit(LONG)
        sha = self.head()
        cases = {
            "lists no commit": (),
            "is not a full commit hash": (sha[:12],),
            "is listed twice": (sha, sha),
        }
        for message, lines in cases.items():
            with self.subTest(message=message):
                self.accept(*lines)
                status, out = self.check("commits")
                self.assertEqual(status, 1, out)
                self.assertIn("commits: FAIL (accepted-subjects.txt", out)
                self.assertIn(message, out)
        self.accept(f"{sha} trailing words")
        status, out = self.check("commits")
        self.assertEqual(status, 1, out)
        self.assertIn("is not a full commit hash", out)

    def test_the_tip_of_a_range(self) -> None:
        cases = {
            "HEAD": "HEAD",
            "v1..HEAD": "HEAD",
            "v1..": "HEAD",
            "v1...main": "main",
            "abc": "abc",
        }
        for revision_range, tip in cases.items():
            with self.subTest(revision_range=revision_range):
                self.assertEqual(releasing.range_tip(revision_range), tip)


class Precedence(unittest.TestCase):
    """The order of version tags, as PEP 440 orders their versions."""

    def test_versions_are_in_pep_440_order(self) -> None:
        ordered = [
            "v0.9.9",
            "v1.0.0-alpha.1",
            "v1.0.0-alpha.2",
            "v1.0.0-alpha.10",
            "v1.0.0-beta.1",
            "v1.0.0-rc.1",
            "v1.0.0",
            "v1.0.1-alpha.1",
            "v1.0.1",
            "v1.1.0",
            "v2.0.0",
        ]
        keys = [releasing.precedence(tag) for tag in ordered]
        self.assertEqual(keys, sorted(keys))
        self.assertEqual(len(set(keys)), len(keys))

    def test_a_tag_is_equal_only_to_itself(self) -> None:
        self.assertEqual(
            releasing.precedence("v1.0.0-rc.1"), releasing.precedence("v1.0.0-rc.1")
        )
        self.assertNotEqual(
            releasing.precedence("v1.0.0-rc.1"), releasing.precedence("v1.0.0-beta.1")
        )

    def test_a_label_without_a_pep_440_form_has_no_place(self) -> None:
        with self.assertRaisesRegex(releasing.ReleaseError, "'dev.1' of v1.0.0-dev.1"):
            releasing.precedence("v1.0.0-dev.1")


class VersionCommand(Repository):
    """``release/check.sh version`` against schema changes and release history."""

    def release(self, version: str, message: str) -> None:
        """Set the version, commit and tag it."""
        self.set_version(version)
        self.commit(message)
        self.git("tag", f"v{version}")

    def test_a_breaking_schema_change_needs_a_major_step(self) -> None:
        self.write_schema(OPEN)
        self.release("1.0.0", "feat: publish the schema")
        self.write_schema(with_label(OPEN, {"type": "string"}))
        self.release("1.1.0", "feat: add a label")
        status, out = self.check("version", "v1.1.0")
        self.assertEqual(status, 1, out)
        self.assertIn("major needed", out)
        self.release("2.0.0", "chore: release 2.0.0")
        status, out = self.check("version", "v2.0.0")
        self.assertEqual(status, 0, out)

    def test_a_widening_schema_change_needs_a_minor_step(self) -> None:
        self.write_schema(CLOSED)
        self.release("1.0.0", "feat: publish the schema")
        self.write_schema(with_label(CLOSED, {"type": "string"}))
        self.release("1.0.1", "fix: allow a label")
        status, out = self.check("version", "v1.0.1")
        self.assertEqual(status, 1, out)
        self.assertIn("minor needed", out)
        self.release("1.1.0", "chore: release 1.1.0")
        self.assertEqual(self.check("version", "v1.1.0")[0], 0)

    def test_a_lower_version_after_later_releases_fails(self) -> None:
        self.release("1.0.0", "feat: one")
        self.release("1.1.0", "feat: two")
        self.release("0.9.9", "fix: three")
        status, out = self.check("version", "v0.9.9")
        self.assertEqual(status, 1, out)
        self.assertIn("not above v1.1.0", out)
        self.assertNotIn("first release", out)

    def test_the_first_release_has_no_previous(self) -> None:
        self.git("tag", "v0.1.0")
        status, out = self.check("version", "v0.1.0")
        self.assertEqual(status, 0, out)
        self.assertIn("first release", out)

    def pre_release(self, version: str, tag: str) -> tuple[int, str]:
        """Set the version, commit, tag the commit with ``tag`` and check the tag."""
        self.set_version(version)
        self.commit(f"chore: release {version}")
        self.git("tag", tag)
        return self.check("version", tag)

    def test_an_alpha_tag_matches_its_pep_440_version(self) -> None:
        status, out = self.pre_release("0.1.0a1", "v0.1.0-alpha.1")
        self.assertEqual(status, 0, out)
        self.assertIn("v0.1.0-alpha.1 is version 0.1.0a1 of pyproject.toml", out)
        self.assertIn("first release", out)

    def test_beta_and_rc_tags_match_their_pep_440_versions(self) -> None:
        self.assertEqual(self.pre_release("0.1.0b2", "v0.1.0-beta.2")[0], 0)
        self.assertEqual(self.pre_release("0.1.0rc10", "v0.1.0-rc.10")[0], 0)

    def test_an_alpha_tag_with_another_number_fails(self) -> None:
        status, out = self.pre_release("0.1.0a2", "v0.1.0-alpha.1")
        self.assertEqual(status, 1, out)
        self.assertIn(
            "tag v0.1.0-alpha.1 is version 0.1.0a1 but pyproject.toml says 0.1.0a2",
            out,
        )

    def test_a_beta_tag_on_an_alpha_version_fails(self) -> None:
        status, out = self.pre_release("0.1.0a1", "v0.1.0-beta.1")
        self.assertEqual(status, 1, out)
        self.assertIn("is version 0.1.0b1 but pyproject.toml says 0.1.0a1", out)

    def test_a_pre_release_tag_on_a_final_version_fails(self) -> None:
        status, out = self.pre_release("0.1.0", "v0.1.0-rc.1")
        self.assertEqual(status, 1, out)
        self.assertIn("is version 0.1.0rc1 but pyproject.toml says 0.1.0", out)

    def test_a_label_without_a_pep_440_form_fails(self) -> None:
        for label in ("dev.1", "pre.1", "alpha", "alpha.01", "alpha.1.2", "Alpha.1"):
            with self.subTest(label=label):
                tag = f"v0.1.0-{label}"
                status, out = self.pre_release("0.1.0a1", tag)
                self.assertEqual(status, 1, out)
                self.assertIn(f"the pre-release label '{label}' of {tag}", out)
                self.assertIn("use alpha.N, beta.N or rc.N", out)

    def test_a_pre_release_below_an_earlier_pre_release_fails(self) -> None:
        self.assertEqual(self.pre_release("0.1.0a1", "v0.1.0-alpha.1")[0], 0)
        status, out = self.pre_release("0.0.9a1", "v0.0.9-alpha.1")
        self.assertEqual(status, 1, out)
        self.assertIn("v0.0.9-alpha.1 is not above v0.1.0-alpha.1", out)
        self.assertNotIn("first release", out)

    def test_an_alpha_after_a_release_candidate_of_the_same_release_fails(self) -> None:
        self.assertEqual(self.pre_release("0.2.0rc1", "v0.2.0-rc.1")[0], 0)
        status, out = self.pre_release("0.2.0a2", "v0.2.0-alpha.2")
        self.assertEqual(status, 1, out)
        self.assertIn("v0.2.0-alpha.2 is not above v0.2.0-rc.1", out)

    def test_a_beta_after_an_alpha_and_a_release_after_its_candidate_pass(self) -> None:
        self.assertEqual(self.pre_release("0.2.0a1", "v0.2.0-alpha.1")[0], 0)
        self.assertEqual(self.pre_release("0.2.0a2", "v0.2.0-alpha.2")[0], 0)
        self.assertEqual(self.pre_release("0.2.0b1", "v0.2.0-beta.1")[0], 0)
        self.assertEqual(self.pre_release("0.2.0rc2", "v0.2.0-rc.2")[0], 0)
        self.assertEqual(self.pre_release("0.2.0rc10", "v0.2.0-rc.10")[0], 0)
        status, out = self.pre_release("0.2.0", "v0.2.0")
        self.assertEqual(status, 0, out)

    def test_a_second_alpha_below_the_first_fails(self) -> None:
        self.assertEqual(self.pre_release("0.2.0a2", "v0.2.0-alpha.2")[0], 0)
        status, out = self.pre_release("0.2.0a1", "v0.2.0-alpha.1")
        self.assertEqual(status, 1, out)
        self.assertIn("v0.2.0-alpha.1 is not above v0.2.0-alpha.2", out)

    def test_a_pre_release_of_a_release_already_made_fails(self) -> None:
        self.release("0.2.0", "feat: one")
        status, out = self.pre_release("0.2.0rc1", "v0.2.0-rc.1")
        self.assertEqual(status, 1, out)
        self.assertIn("v0.2.0-rc.1 is not above v0.2.0", out)

    def test_an_earlier_tag_without_a_pep_440_form_fails(self) -> None:
        self.git("tag", "v0.1.0-dev.1")
        status, out = self.pre_release("0.2.0a1", "v0.2.0-alpha.1")
        self.assertEqual(status, 1, out)
        self.assertIn("the pre-release label 'dev.1' of v0.1.0-dev.1", out)

    def test_a_metadata_version_not_in_normal_form_fails(self) -> None:
        status, out = self.pre_release("0.1.0-alpha.1", "v0.1.0-alpha.1")
        self.assertEqual(status, 1, out)
        self.assertIn("is version 0.1.0a1 but pyproject.toml says 0.1.0-alpha.1", out)

    def test_a_package_json_version_is_compared_as_written(self) -> None:
        (self.root / "pyproject.toml").unlink()
        package = self.root / "package.json"
        package.write_text('{"version": "0.1.0-alpha.1"}', encoding="utf-8")
        self.commit("chore: release 0.1.0-alpha.1")
        self.git("tag", "v0.1.0-alpha.1")
        status, out = self.check("version", "v0.1.0-alpha.1")
        self.assertEqual(status, 0, out)
        package.write_text('{"version": "0.1.0a1"}', encoding="utf-8")
        status, out = self.check("version", "v0.1.0-alpha.1")
        self.assertEqual(status, 1, out)
        self.assertIn("but package.json says 0.1.0a1", out)

    def test_a_pre_release_is_compared_with_the_release_before_it(self) -> None:
        self.release("0.1.0", "feat: one")
        self.set_version("0.1.1a1")
        self.commit("feat: two")
        self.git("tag", "v0.1.1-alpha.1")
        status, out = self.check("version", "v0.1.1-alpha.1")
        self.assertEqual(status, 1, out)
        self.assertIn("v0.1.0 -> v0.1.1-alpha.1 is a patch step; minor needed", out)
        status, out = self.pre_release("0.2.0a1", "v0.2.0-alpha.1")
        self.assertEqual(status, 0, out)


class Pep440Version(unittest.TestCase):
    """The PEP 440 form of a release tag."""

    def test_the_forms_of_the_three_labels(self) -> None:
        cases = {
            "v1.2.3": "1.2.3",
            "v0.1.0-alpha.1": "0.1.0a1",
            "v0.1.0-alpha.0": "0.1.0a0",
            "v2.0.0-beta.3": "2.0.0b3",
            "v1.0.0-rc.12": "1.0.0rc12",
        }
        for tag, version in cases.items():
            with self.subTest(tag=tag):
                self.assertEqual(releasing.pep440_version(tag), version)

    def test_other_labels_and_malformed_tags_are_refused(self) -> None:
        for tag in ("v0.1.0-a1", "v0.1.0-alpha-1", "v0.1.0-rc", "0.1.0", "v0.1"):
            with self.subTest(tag=tag), self.assertRaises(releasing.ReleaseError):
                releasing.pep440_version(tag)


class ApiCommand(Repository):
    """``release/check.sh api`` passes the version before the tag to the engine.

    That version may be a pre-release: the engine reports the changes since it and holds
    the tree to the API of the final release in its history.
    """

    def setUp(self) -> None:
        """Add a stand-in engine verifier that records its arguments."""
        super().setUp()
        scripts = self.root / "scripts"
        scripts.mkdir()
        verify = scripts / "verify.sh"
        verify.write_text(
            '#!/usr/bin/env bash\necho "engine: $*"\n[ "$3" != v9.9.9 ]\n',
            encoding="utf-8",
        )
        verify.chmod(0o755)
        self.commit("build: verifier")

    def test_the_tag_on_the_current_commit_is_not_its_own_baseline(self) -> None:
        self.git("tag", "v0.1.0")
        self.set_version("0.1.1")
        self.commit("fix: a change")
        self.git("tag", "v0.1.1")
        status, out = self.check("api", "v0.1.1")
        self.assertEqual(status, 0, out)
        self.assertIn("engine: api --against v0.1.0", out)

    def test_another_tag_on_the_same_commit_is_a_distinct_release(self) -> None:
        self.git("tag", "v0.1.0")
        self.git("tag", "v0.2.0")
        status, out = self.check("api", "v0.2.0")
        self.assertEqual(status, 0, out)
        self.assertIn("engine: api --against v0.1.0", out)

    def test_a_pre_release_after_a_final_release_is_the_baseline(self) -> None:
        self.git("tag", "v1.0.0")
        self.set_version("1.0.1rc1")
        self.commit("fix: a change")
        self.git("tag", "v1.0.1-rc.1")
        self.set_version("1.0.1")
        self.commit("fix: another change")
        self.git("tag", "v1.0.1")
        status, out = self.check("api", "v1.0.1")
        self.assertEqual(status, 0, out)
        self.assertIn("engine: api --against v1.0.1-rc.1", out)
        self.assertEqual(self.check("latest", "v1.0.1"), (0, "v1.0.1-rc.1\n"))
        self.assertEqual(self.check("previous", "v1.0.1"), (0, "v1.0.0\n"))

    def test_only_pre_releases_are_still_compared(self) -> None:
        self.git("tag", "v0.1.0-alpha.1")
        self.set_version("0.1.0a2")
        self.commit("fix: a change")
        self.git("tag", "v0.1.0-alpha.2")
        status, out = self.check("api", "v0.1.0-alpha.2")
        self.assertEqual(status, 0, out)
        self.assertIn("engine: api --against v0.1.0-alpha.1", out)

    def test_the_first_pre_release_runs_no_comparison(self) -> None:
        self.git("tag", "v0.1.0-alpha.1")
        status, out = self.check("api", "v0.1.0-alpha.1")
        self.assertEqual(status, 0, out)
        self.assertIn("is the first release", out)
        self.assertNotIn("engine:", out)
        self.assertEqual(self.check("latest", "v0.1.0-alpha.1"), (0, ""))

    def test_the_first_release_runs_no_comparison(self) -> None:
        self.git("tag", "v0.1.0")
        status, out = self.check("api", "v0.1.0")
        self.assertEqual(status, 0, out)
        self.assertNotIn("engine:", out)

    def test_a_failing_engine_check_fails(self) -> None:
        self.git("tag", "v9.9.9")
        self.commit("feat: more")
        self.git("tag", "v10.0.0")
        status, out = self.check("api", "v10.0.0")
        self.assertEqual(status, 1, out)

    def test_a_tag_below_an_earlier_release_fails(self) -> None:
        self.git("tag", "v1.0.0")
        self.commit("fix: more")
        self.git("tag", "v0.9.0")
        status, out = self.check("api", "v0.9.0")
        self.assertEqual(status, 1, out)
        self.assertNotIn("engine:", out)


PROTECTED = {
    "name": "release",
    "protection_rules": [
        {"type": "wait_timer", "wait_timer": 0},
        {
            "type": "required_reviewers",
            "prevent_self_review": True,
            "reviewers": [{"type": "Team", "reviewer": {"slug": "maintainers"}}],
        },
    ],
    "deployment_branch_policy": {
        "protected_branches": False,
        "custom_branch_policies": True,
    },
}
# The API's listing of the deployment rules of an environment: the one tag rule v*.
TAG_RULE = {"id": 1, "node_id": "x", "name": "v*", "type": "tag"}
TAG_POLICIES = {"total_count": 1, "branch_policies": [TAG_RULE]}


def policies(*rules: dict[str, object]) -> dict[str, object]:
    """Return the API's listing of the deployment rules ``rules``."""
    return {"total_count": len(rules), "branch_policies": list(rules)}


class Approval(unittest.TestCase):
    """``releasing.py approval`` accepts only an environment that waits for a person."""

    def judge(
        self,
        data: object,
        environment: str = "release",
        rules: object = TAG_POLICIES,
    ) -> int:
        """Run the command on ``data`` and ``rules`` as the API's answers."""
        status, _ = self.judged(data, environment, rules)
        return status

    def judged(
        self,
        data: object,
        environment: str = "release",
        rules: object = TAG_POLICIES,
    ) -> tuple[int, str]:
        """Run the command; return its exit code and its output."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "environment.json"
            path.write_text(json.dumps(data), encoding="utf-8")
            listing = Path(tmp) / "policies.json"
            listing.write_text(json.dumps(rules), encoding="utf-8")
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                status = releasing.main(
                    ["approval", environment, str(path), str(listing)]
                )
            return status, out.getvalue()

    def test_only_the_tag_rule_v_star_passes(self) -> None:
        status, out = self.judged(PROTECTED)
        self.assertEqual(status, 0, out)
        self.assertIn("1 deployment rule(s): tag v*", out)
        twice = policies(TAG_RULE, {**TAG_RULE, "id": 2})
        self.assertEqual(self.judge(PROTECTED, rules=twice), 0)

    def test_protected_branches_only_fails(self) -> None:
        protected_branches = {
            **PROTECTED,
            "deployment_branch_policy": {
                "protected_branches": True,
                "custom_branch_policies": False,
            },
        }
        status, out = self.judged(protected_branches)
        self.assertEqual(status, 1)
        self.assertIn("protected branches", out)

    def test_custom_policies_without_a_rule_fail(self) -> None:
        status, out = self.judged(PROTECTED, rules=policies())
        self.assertEqual(status, 1)
        self.assertIn("no deployment rule", out)

    def test_an_extra_branch_rule_fails(self) -> None:
        branch = {"id": 2, "node_id": "y", "name": "main", "type": "branch"}
        status, out = self.judged(PROTECTED, rules=policies(TAG_RULE, branch))
        self.assertEqual(status, 1)
        self.assertIn("branch rule 'main'", out)
        untyped = {"id": 3, "node_id": "z", "name": "v*"}
        self.assertEqual(self.judge(PROTECTED, rules=policies(TAG_RULE, untyped)), 1)

    def test_a_tag_rule_with_another_pattern_fails(self) -> None:
        other = {**TAG_RULE, "name": "*"}
        status, out = self.judged(PROTECTED, rules=policies(TAG_RULE, other))
        self.assertEqual(status, 1)
        self.assertIn("tag rule '*'", out)
        self.assertEqual(
            self.judge(PROTECTED, rules=policies({**TAG_RULE, "name": "v1.*"})), 1
        )

    def test_an_unreadable_or_partial_rule_listing_fails(self) -> None:
        self.assertEqual(self.judge(PROTECTED, rules=None), 1)
        self.assertEqual(self.judge(PROTECTED, rules=[TAG_RULE]), 1)
        partial = {"total_count": 2, "branch_policies": [TAG_RULE]}
        status, out = self.judged(PROTECTED, rules=partial)
        self.assertEqual(status, 1)
        self.assertIn("1 of 2", out)

    def test_required_reviewers_and_a_tag_policy_pass(self) -> None:
        self.assertEqual(self.judge(PROTECTED), 0)

    def test_no_reviewers_fails(self) -> None:
        unprotected = {**PROTECTED, "protection_rules": [{"type": "wait_timer"}]}
        self.assertEqual(self.judge(unprotected), 1)
        empty = {**PROTECTED, "protection_rules": []}
        self.assertEqual(self.judge(empty), 1)
        nobody = {
            **PROTECTED,
            "protection_rules": [{"type": "required_reviewers", "reviewers": []}],
        }
        self.assertEqual(self.judge(nobody), 1)

    def test_any_ref_may_deploy_fails(self) -> None:
        self.assertEqual(self.judge({**PROTECTED, "deployment_branch_policy": None}), 1)

    def test_another_environment_or_a_malformed_answer_fails(self) -> None:
        self.assertEqual(self.judge(PROTECTED, "staging"), 1)
        self.assertEqual(self.judge({}), 1)
        self.assertEqual(self.judge([PROTECTED]), 1)


if __name__ == "__main__":
    unittest.main()
