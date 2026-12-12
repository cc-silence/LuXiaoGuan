"""Repository checks accept valid Python UTF-8 BOMs and bounded OS skips."""
import contextlib
import io
import json
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

from scripts import ci_repository_check as checker


class SourceValidationTests(unittest.TestCase):
    def setUp(self):
        self.directory = tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        self.root = Path(self.directory.name)
        workflow = self.root / ".github/workflows/ci.yml"
        workflow.parent.mkdir(parents=True)
        workflow.write_text("permissions:\n  contents: read\njobs: {}\n", encoding="utf-8")
        (self.root / ".github/CODEOWNERS").write_text("* @cc-silence\n", encoding="utf-8")

    def check_python(self, source):
        (self.root / "example.py").write_bytes(source)
        with patch.object(checker, "ROOT", self.root), \
                patch.object(checker, "tracked_paths", return_value=["example.py"]), \
                contextlib.redirect_stdout(io.StringIO()):
            checker.check_source()

    def test_python_accepts_utf8_with_and_without_bom(self):
        for prefix in (b"", b"\xef\xbb\xbf"):
            with self.subTest(prefix=prefix):
                self.check_python(prefix + b"value = 1\n")

    def test_bom_does_not_hide_invalid_python(self):
        with self.assertRaises(SyntaxError):
            self.check_python(b"\xef\xbb\xbfvalue = (\n")

    def test_bom_does_not_hide_invalid_utf8(self):
        with self.assertRaises(UnicodeDecodeError):
            self.check_python(b"\xef\xbb\xbf# \xff\n")

    def test_windows_allows_only_two_linux_mask_skips(self):
        with patch("sys.platform", "win32"):
            policy = runpy.run_path(str(Path(checker.__file__)))
        self.assertEqual(policy["ALLOWED_SKIPS"]["tests.test_password_mask_spacing"], 2)
        (self.root / "tests").mkdir()
        (self.root / "tests/test_password_mask_spacing.py").touch()
        report = self.root / "summary.json"
        for skipped, accepted in ((2, True), (3, False)):
            report.write_text(json.dumps({"modules": [{
                "module": "tests.test_password_mask_spacing", "status": "passed",
                "tests": 5, "skipped": skipped}]}), encoding="utf-8")
            with patch.object(checker, "ROOT", self.root), \
                    patch.object(checker, "ALLOWED_SKIPS", policy["ALLOWED_SKIPS"]), \
                    contextlib.redirect_stdout(io.StringIO()):
                if accepted:
                    checker.check_audit(report)
                else:
                    with self.assertRaises(ValueError):
                        checker.check_audit(report)

    def test_update_tls_skips_are_bounded_and_windows_only(self):
        (self.root / "tests").mkdir()
        (self.root / "tests/test_update_tls.py").touch()
        report = self.root / "summary.json"
        for platform, skipped, accepted in (("win32", 3, True), ("win32", 4, False), ("linux", 3, False)):
            with self.subTest(platform=platform, skipped=skipped):
                with patch("sys.platform", platform):
                    policy = runpy.run_path(str(Path(checker.__file__)))
                report.write_text(json.dumps({"modules": [{
                    "module": "tests.test_update_tls", "status": "passed",
                    "tests": 4, "skipped": skipped}]}), encoding="utf-8")
                with patch.object(checker, "ROOT", self.root), \
                     patch.object(checker, "ALLOWED_SKIPS", policy["ALLOWED_SKIPS"]), \
                     contextlib.redirect_stdout(io.StringIO()):
                    if accepted:
                        checker.check_audit(report)
                    else:
                        with self.assertRaises(ValueError):
                            checker.check_audit(report)
