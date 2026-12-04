"""Tests of the security report readers.

Run: ``python3 -m unittest discover -s security``. The report fixtures have the shapes
the pinned versions of Semgrep, OSV-Scanner and Gitleaks write.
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

import findings

HERE = Path(__file__).resolve().parent

SEMGREP_CLEAN = {"version": "1.187.0", "results": [], "errors": [], "paths": {}}
SEMGREP_FINDING = {
    **SEMGREP_CLEAN,
    "results": [
        {
            "check_id": "python.lang.security.audit.subprocess-shell-true",
            "path": "src/app.py",
            "start": {"line": 3, "col": 1},
            "end": {"line": 3, "col": 30},
            "extra": {"severity": "ERROR", "message": "shell=True"},
        }
    ],
}
OSV_CLEAN = {"results": [], "experimental_config": {"licenses": {"summary": False}}}
OSV_FINDING = {
    "results": [
        {
            "source": {"path": "uv.lock", "type": "lockfile"},
            "packages": [
                {
                    "package": {
                        "name": "urllib3",
                        "version": "1.26.4",
                        "ecosystem": "PyPI",
                    },
                    "groups": [
                        {
                            "ids": ["PYSEC-2021-108", "GHSA-q2q7-5pp4-w6pg"],
                            "aliases": ["CVE-2021-33503"],
                            "max_severity": "8.7",
                        }
                    ],
                    "vulnerabilities": [{"id": "PYSEC-2021-108"}],
                }
            ],
        }
    ]
}
GITLEAKS_FINDING = [
    {
        "RuleID": "github-pat",
        "File": "settings.txt",
        "StartLine": 1,
        "Commit": "0123456789abcdef0123456789abcdef01234567",
        "Secret": "REDACTED",
        "Fingerprint": "0123456789ab:settings.txt:github-pat:1",
    }
]


class Reports(unittest.TestCase):
    """A verdict needs a complete report in the tool's format."""

    def judge(self, control: str, report: object, *, raw: str | None = None) -> int:
        """Run one control on a report and return its exit code."""
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.json"
            path.write_text(raw if raw is not None else json.dumps(report), "utf-8")
            accepted = Path(tmp) / "accepted.txt"
            with contextlib.redirect_stdout(io.StringIO()):
                return findings.main([control, str(accepted), str(path)])

    def test_clean_reports_pass(self) -> None:
        self.assertEqual(self.judge("sast", SEMGREP_CLEAN), 0)
        self.assertEqual(self.judge("deps", OSV_CLEAN), 0)
        self.assertEqual(self.judge("secrets", []), 0)

    def test_findings_fail(self) -> None:
        self.assertEqual(self.judge("sast", SEMGREP_FINDING), 1)
        self.assertEqual(self.judge("deps", OSV_FINDING), 1)
        self.assertEqual(self.judge("secrets", GITLEAKS_FINDING), 1)

    def test_an_empty_object_is_no_report(self) -> None:
        for control in ("sast", "deps", "secrets"):
            with self.subTest(control=control):
                self.assertEqual(self.judge(control, {}), 1)

    def test_a_truncated_report_fails(self) -> None:
        for control, report in (
            ("sast", SEMGREP_FINDING),
            ("deps", OSV_FINDING),
            ("secrets", GITLEAKS_FINDING),
        ):
            text = json.dumps(report)
            with self.subTest(control=control):
                self.assertEqual(
                    self.judge(control, None, raw=text[: len(text) // 2]), 1
                )

    def test_wrong_shapes_fail(self) -> None:
        sast_result = SEMGREP_FINDING["results"][0]  # type: ignore[index]
        no_severity = {**sast_result, "extra": {}}
        osv_package = OSV_FINDING["results"][0]["packages"][0]  # type: ignore[index]
        cases = (
            ("sast", {**SEMGREP_CLEAN, "results": {}}),
            ("sast", {k: v for k, v in SEMGREP_CLEAN.items() if k != "errors"}),
            ("sast", {**SEMGREP_CLEAN, "results": [no_severity]}),
            ("sast", {**SEMGREP_CLEAN, "results": ["finding"]}),
            ("deps", {"results": {}}),
            ("deps", {"results": [{"packages": [{"groups": []}]}]}),
            (
                "deps",
                {"results": [{"packages": [{**osv_package, "groups": []}]}]},
            ),
            ("secrets", {"findings": []}),
            ("secrets", [{"RuleID": "github-pat"}]),
            ("secrets", [{**GITLEAKS_FINDING[0], "StartLine": "1"}]),
        )
        for control, report in cases:
            with self.subTest(control=control, report=report):
                self.assertEqual(self.judge(control, report), 1)


class ScannerStatus(unittest.TestCase):
    """A scanner that exits with an error fails the control, whatever it wrote."""

    def setUp(self) -> None:
        """Make a Python repository and a stand-in ``uvx`` that runs Semgrep."""
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)
        shutil.copytree(
            HERE,
            self.root / "security",
            ignore=shutil.ignore_patterns("__pycache__", "test_*"),
        )
        (self.root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        (self.root / "uv.lock").write_text("version = 1\n", encoding="utf-8")
        self.bin = self.root / "bin"
        self.bin.mkdir()

    def semgrep(self, status: int) -> tuple[int, str]:
        """Run the sast control with a Semgrep that writes a clean report and exits."""
        uvx = self.bin / "uvx"
        report = json.dumps(SEMGREP_CLEAN)
        uvx.write_text(
            "#!/usr/bin/env bash\n"
            'while [ "$1" != --output ]; do shift; done\n'
            f"printf '%s' '{report}' > \"$2\"\nexit {status}\n",
            encoding="utf-8",
        )
        uvx.chmod(0o755)
        env = {**os.environ, "PATH": f"{self.bin}{os.pathsep}{os.environ['PATH']}"}
        done = subprocess.run(
            [str(self.root / "security" / "check.sh"), "sast"],
            cwd=self.root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        return done.returncode, done.stdout + done.stderr

    def test_a_completed_scan_is_judged(self) -> None:
        status, out = self.semgrep(0)
        self.assertEqual(status, 0, out)

    def test_a_failed_scan_fails(self) -> None:
        status, out = self.semgrep(2)
        self.assertEqual(status, 1, out)
        self.assertIn("exited with 2", out)


if __name__ == "__main__":
    unittest.main()
