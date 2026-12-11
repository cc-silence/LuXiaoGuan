import os
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QEventLoop, QTimer, QThread
from modules.platform_services import desktop_launcher as launcher


class DesktopLauncherTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _thread(self, **kwargs):
        return Mock(start=kwargs["target"])

    def test_nonzero_exit_reports_failure_and_cleans_tracking(self):
        errors = []
        with patch.object(launcher.subprocess, "Popen", return_value=Mock(wait=Mock(return_value=4))), patch.object(launcher.threading, "Thread", side_effect=self._thread):
            self.assertTrue(launcher.launch_desktop_command(["xdg-open", "/folder"], errors.append))
            self.app.processEvents()
        self.assertEqual(len(errors), 1)
        self.assertIn("4", errors[0])
        self.assertFalse(launcher._pending)

    def test_persistent_manager_is_not_killed_on_monitor_timeout(self):
        process = Mock()
        process.wait.side_effect = subprocess.TimeoutExpired("xdg-open", 20)
        errors = []
        with patch.object(launcher.subprocess, "Popen", return_value=process), patch.object(launcher.threading, "Thread", side_effect=self._thread):
            launcher.launch_desktop_command(["xdg-open", "/folder"], errors.append)
            self.app.processEvents()
        process.kill.assert_not_called()
        self.assertEqual(errors, [])
        self.assertFalse(launcher._pending)

    def test_spawn_failure_releases_launch_slot(self):
        for _ in range(6):
            with patch.object(launcher.subprocess, "Popen", side_effect=FileNotFoundError("missing")):
                with self.assertRaises(FileNotFoundError):
                    launcher.launch_desktop_command(["missing"])

    def test_frozen_child_receives_system_library_path(self):
        with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle", "LD_LIBRARY_PATH_ORIG": "/system"}), patch.object(sys, "frozen", True, create=True), patch.object(launcher.subprocess, "Popen", return_value=Mock(wait=Mock(return_value=0))) as spawn, patch.object(launcher.threading, "Thread", side_effect=self._thread):
            launcher.launch_desktop_command(["xdg-open", "/folder"])
            self.app.processEvents()
            self.assertEqual(spawn.call_args.kwargs["env"]["LD_LIBRARY_PATH"], "/system")

    def test_real_child_failure_reaches_application_thread(self):
        errors = []
        callback_threads = []
        loop = QEventLoop()
        def failure(message):
            errors.append(message)
            callback_threads.append(QThread.currentThread())
            loop.quit()
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(5000)
        launcher.launch_desktop_command([sys.executable, "-c", "raise SystemExit(7)"], failure)
        loop.exec()
        timer.stop()
        self.app.processEvents()
        self.assertEqual(len(errors), 1)
        self.assertIn("7", errors[0])
        self.assertEqual(callback_threads, [self.app.thread()])
        self.assertFalse(launcher._pending)
