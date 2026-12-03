"""Tests for 5-day crash and error diagnostic log export and settings UI."""
import json
import os
from pathlib import Path
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import zipfile

from modules.crash_diagnostics_export import export_crash_diagnostics
from modules.error_logs import ErrorLogStore
from modules.log_services import build_export_filename


class CrashDiagnosticsExportTests(unittest.TestCase):
    def test_build_export_filename_uses_standard_format(self):
        name = build_export_filename("crash-diagnostics")
        self.assertIn("_LuXiaoGuan_\u8bca\u65ad\u65e5\u5fd7_", name)
        self.assertTrue(name.endswith(".zip"))

    def test_exports_recent_five_days_only_and_redacts_sensitive_fields(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            log_dir = root / "error-logs"
            store = ErrorLogStore(directory=log_dir, version="1.2.1_alpha", clock=lambda: now)

            recent_error = log_dir / "error-20261202T100000-100-abcdef123456.log"
            recent_crash = log_dir / "crash-20261202T100500-100-abcdef123456.log"
            empty_crash = log_dir / "crash-20261203T100500-101-abcdef123456.log"
            old_error = log_dir / "error-20261126T100000-099-abcdef123456.log"

            recent_error.write_text("2026-12-02 ERROR sample error\n", encoding="utf-8")
            recent_crash.write_text(
                f"Fatal Python error: Segmentation fault\nFile {Path.home() / 'app.py'}\npassword=hunter2\n",
                encoding="utf-8",
            )
            empty_crash.write_bytes(b"")
            old_error.write_text("old error should not be included\n", encoding="utf-8")

            os.utime(recent_error, (now - 2 * 86400, now - 2 * 86400))
            os.utime(recent_crash, (now - 1 * 86400, now - 1 * 86400))
            os.utime(empty_crash, (now - 60, now - 60))
            os.utime(old_error, (now - 6 * 86400, now - 6 * 86400))

            dest = root / "diag.zip"
            result = export_crash_diagnostics(dest, app_version="1.2.1_alpha", days=5, store=store)
            self.assertEqual(result["files_included"], 2)
            self.assertEqual(result["crash_files_included"], 1)
            self.assertEqual(result["error_files_included"], 1)

            with zipfile.ZipFile(dest, "r") as zf:
                names = set(zf.namelist())
                self.assertIn("information.txt", names)
                self.assertIn("diagnostic-index.json", names)
                self.assertIn("README.txt", names)
                self.assertIn(f"error-logs/{recent_error.name}", names)
                self.assertIn(f"error-logs/{recent_crash.name}", names)
                self.assertNotIn(f"error-logs/{empty_crash.name}", names)
                self.assertNotIn(f"error-logs/{old_error.name}", names)

                crash_text = zf.read(f"error-logs/{recent_crash.name}").decode("utf-8")
                self.assertNotIn("hunter2", crash_text)
                self.assertIn("{USER_HOME}", crash_text)

                index = json.loads(zf.read("diagnostic-index.json").decode("utf-8"))
                self.assertEqual(index["days"], 5)
                self.assertEqual(index["crash_files_included"], 1)

    def test_empty_window_still_produces_valid_zip(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = ErrorLogStore(directory=root / "error-logs", version="1.2.1_alpha", clock=lambda: now)
            dest = root / "empty_diag.zip"
            result = export_crash_diagnostics(dest, app_version="1.2.1_alpha", days=5, store=store)
            self.assertEqual(result["files_included"], 0)
            with zipfile.ZipFile(dest, "r") as zf:
                self.assertIn("information.txt", zf.namelist())
                self.assertIn("diagnostic-index.json", zf.namelist())

    def test_cancel_leaves_no_part_file_or_overwrite(self):
        now = time.time()
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = ErrorLogStore(directory=root / "error-logs", version="1.2.1_alpha", clock=lambda: now)
            dest = root / "existing.zip"
            dest.write_bytes(b"keep-me")
            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(InterruptedError):
                export_crash_diagnostics(dest, app_version="1.2.1_alpha", store=store, cancel=cancel)
            self.assertEqual(dest.read_bytes(), b"keep-me")
            self.assertFalse(list(root.glob(".luxiaoguan-log-*.part")))


class DiagnosticLogSectionUiTests(unittest.TestCase):
    def test_section_triggers_export_and_updates_status(self):
        from PySide6.QtCore import QObject, Signal
        from PySide6.QtWidgets import QApplication
        from modules.settings_pages.diagnostic_log_section import DiagnosticLogSection

        app = QApplication.instance() or QApplication([])

        class FakeService(QObject):
            completed = Signal(object)
            failed = Signal(str)
            activityChanged = Signal()

            def __init__(self):
                super().__init__()
                self.active = False
                self.started_kwargs = None

            def start(self, **kwargs):
                self.started_kwargs = kwargs
                self.active = True
                self.activityChanged.emit()
                return True

        service = FakeService()
        runtime = SimpleNamespace(
            _exiting=False,
            log_export_service=service,
            app_updates=SimpleNamespace(checker=SimpleNamespace(current_version="1.2.1_alpha")),
        )
        section = DiagnosticLogSection(runtime)
        self.addCleanup(section.deleteLater)

        with patch("modules.log_export_paths.choose_log_export_path", return_value="D:/tmp/diag.zip"):
            section.button.click()
            app.processEvents()

        self.assertIsNotNone(service.started_kwargs)
        self.assertEqual(service.started_kwargs["days"], 5)
        self.assertEqual(service.started_kwargs["destination"], "D:/tmp/diag.zip")
        self.assertFalse(section.button.isEnabled())

        service.completed.emit({"files_included": 2, "zip_path": "D:/tmp/diag.zip"})
        service.active = False
        service.activityChanged.emit()
        app.processEvents()

        self.assertTrue(section.button.isEnabled())
        self.assertIn("2", section.status_hint.text())


if __name__ == "__main__":
    unittest.main()
