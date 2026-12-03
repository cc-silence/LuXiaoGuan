"""Regression and stress tests for CaptureTaskCompletion and QThread worker lifecycle."""
import gc
import threading
import time
import unittest
from unittest.mock import Mock

from PySide6.QtCore import QObject, QThread
from PySide6.QtWidgets import QApplication

from modules.capture_services.task_completion import CaptureTaskCompletion, start_capture_task


class _FakeOwner(QObject):
    def __init__(self):
        super().__init__()
        self._openwrt_workers = {}

    def _cleanup_openwrt_worker(self, session_id):
        self._openwrt_workers.pop(str(session_id), None)


class TaskCompletionLifecycleTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def _pump_until(self, predicate, timeout=10.0):
        deadline = time.monotonic() + timeout
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(0.002)
        self.assertTrue(predicate(), "Timed out waiting for background task completion")

    def test_repeated_worker_cycles_with_signals_and_gc_do_not_crash(self):
        owner = _FakeOwner()
        self.addCleanup(owner.deleteLater)
        results = []
        errors = []
        callback_threads = set()
        main_thread = self.app.thread()

        def on_progress(_value):
            callback_threads.add(QThread.currentThread() is main_thread)

        def on_message(_text, _level):
            callback_threads.add(QThread.currentThread() is main_thread)

        def on_success(value):
            callback_threads.add(QThread.currentThread() is main_thread)
            results.append(value)

        def on_failure(summary, _detail):
            callback_threads.add(QThread.currentThread() is main_thread)
            errors.append(summary)

        for index in range(200):
            def operation(cancel_event, progress, message, idx=index):
                progress({"step": idx})
                message("working", "info")
                if idx % 10 == 9:
                    raise RuntimeError(f"boom-{idx}")
                return idx

            start_capture_task(
                owner,
                f"session-{index}",
                operation,
                threading.Event(),
                on_success,
                on_failure,
                on_progress,
                on_message,
            )
            self._pump_until(lambda: not owner._openwrt_workers)
            if index % 20 == 0:
                gc.collect()

        self.assertEqual(len(results), 180)
        self.assertEqual(len(errors), 20)
        self.assertEqual(callback_threads, {True})
        self.assertFalse(owner._openwrt_workers)

    def test_startup_failure_cleans_worker_registry(self):
        owner = _FakeOwner()
        self.addCleanup(owner.deleteLater)
        with self.assertRaisesRegex(RuntimeError, "start-failed"):
            with unittest.mock.patch(
                "modules.capture_services.task_completion._CaptureTaskThread.start",
                side_effect=RuntimeError("start-failed"),
            ):
                start_capture_task(
                    owner,
                    "fail-start",
                    lambda _c: None,
                    threading.Event(),
                    lambda _r: None,
                    lambda _s, _d: None,
                )
        self.assertFalse(owner._openwrt_workers)
        self.app.processEvents()

    def test_publish_supports_mock_thread_without_wait(self):
        owner = _FakeOwner()
        self.addCleanup(owner.deleteLater)
        mock_thread = Mock(spec=["deleteLater"])
        completion = CaptureTaskCompletion(owner, "mock-session", Mock(), Mock(), mock_thread)
        completion.succeeded("ok")
        completion.publish()
        mock_thread.deleteLater.assert_called_once_with()
        self.assertFalse(owner._openwrt_workers)


if __name__ == "__main__":
    unittest.main()
