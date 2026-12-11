"""Automatic capture must finish local cleanup before shared transport release."""

import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from PySide6.QtCore import QObject, Signal, QCoreApplication, QEventLoop, QTimer

from modules.capture_services.auto_capture_lifecycle import AutoCaptureLifecycle
from modules.capture_services.shutdown_cleanup import finish_backends
from router_app.runtime import RouterRuntime


class Analysis(QObject):
    activityChanged = Signal()

    def __init__(self, parent):
        super().__init__(parent)
        self.active = False
        self.cancel = Mock()


class Automatic(QObject):
    activityChanged = Signal()

    def __init__(self):
        super().__init__()
        self.owner = NS(activityChanged=self.activityChanged, shutdown=Mock())
        self.offline_analysis = Analysis(self)
        self.stop_all = Mock()
        self.boot_manager = NS(stop=Mock())
        self.lifecycle = AutoCaptureLifecycle(self)


class AutoCaptureShutdownTests(unittest.TestCase):
    def test_completion_observer_failure_does_not_start_side_effect_worker(self):
        automatic = Automatic()
        worker = Mock()
        observer = Mock()
        observer.start.side_effect = RuntimeError('observer unavailable')
        with patch('modules.capture_services.auto_capture_lifecycle.threading.Thread', return_value=observer):
            with self.assertRaisesRegex(RuntimeError, 'observer unavailable'):
                automatic.lifecycle.start_thread(worker)
        worker.start.assert_not_called()
        self.assertFalse(automatic.lifecycle.active)

    @classmethod
    def setUpClass(cls):
        cls.app = QCoreApplication.instance() or QCoreApplication([])

    def make_service(self):
        automatic = Automatic()
        return NS(auto_capture=automatic, _openwrt_workers={}, _probe_thread=None,
                  windows_backend=NS(stop=Mock()), openwrt_backend=NS(stop=Mock()),
                  _shutdown_complete=False)

    def test_thread_cleanup_restore_and_result_sync_precede_ssh_close(self):
        service = self.make_service()
        release = threading.Event()
        idle = threading.Event()
        order = []

        def capture():
            order.append('idle-state')
            idle.set()
            release.wait(2)
            order.extend(['stop-owned-process', 'restore', 'sync-results'])

        worker = threading.Thread(target=capture, name='capture')
        service.auto_capture.lifecycle.start_thread(worker)
        self.assertTrue(idle.wait(1))
        self.assertTrue(service.auto_capture.lifecycle.active)
        service.auto_capture.lifecycle.request_stop()
        service.openwrt_backend.stop.side_effect = lambda: order.append('ssh-close')
        release.set()
        finish_backends(service, threading.Event())
        self.assertFalse(worker.is_alive())
        self.assertFalse(service.auto_capture.lifecycle.active)
        self.assertEqual(order[-4:], ['stop-owned-process', 'restore', 'sync-results', 'ssh-close'])
        self.assertTrue(service._shutdown_complete)
        service.auto_capture.boot_manager.stop.assert_not_called()
        service.auto_capture.offline_analysis.cancel.assert_called_once()

    def test_timeout_retains_transport_until_actual_thread_exit(self):
        service = self.make_service()
        release = threading.Event()
        worker = threading.Thread(target=lambda: release.wait(2), name='blocked-cleanup')
        service.auto_capture.lifecycle.start_thread(worker)
        service.auto_capture.lifecycle.request_stop()
        try:
            with self.assertRaises(TimeoutError):
                service.auto_capture.lifecycle.wait(threading.Event(), timeout=0.01)
            self.assertTrue(service.auto_capture.lifecycle.active)
            self.assertFalse(service._shutdown_complete)
            service.openwrt_backend.stop.assert_not_called()
        finally:
            release.set()
            worker.join(1)
        finish_backends(service, threading.Event())
        self.assertTrue(service._shutdown_complete)

    def test_cancelled_wait_never_closes_ssh(self):
        service = self.make_service()
        service.auto_capture.lifecycle.request_stop()
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            finish_backends(service, cancel)
        service.openwrt_backend.stop.assert_not_called()
        self.assertFalse(service._shutdown_complete)

    def test_shutdown_rejects_new_threads(self):
        service = self.make_service()
        service.auto_capture.lifecycle.request_stop()
        run = Mock()
        with self.assertRaises(RuntimeError):
            service.auto_capture.lifecycle.start_thread(threading.Thread(target=run))
        run.assert_not_called()

    def test_worker_start_failure_does_not_leave_busy_slot(self):
        automatic = Automatic()
        thread = Mock()
        thread.start.side_effect = RuntimeError('start failed')
        with self.assertRaises(RuntimeError):
            automatic.lifecycle.start_thread(thread)
        self.assertFalse(automatic.lifecycle.active)

    def test_actual_exit_notifies_owner_without_polling(self):
        automatic = Automatic()
        release = threading.Event()
        worker = threading.Thread(target=lambda: release.wait(2))
        automatic.lifecycle.start_thread(worker)
        self.app.processEvents()
        loop = QEventLoop()
        ended = []

        def notified():
            if not automatic.lifecycle.active:
                ended.append(not worker.is_alive())
                loop.quit()

        automatic.activityChanged.connect(notified)
        timer = QTimer()
        timer.setSingleShot(True)
        timer.timeout.connect(loop.quit)
        timer.start(1500)
        release.set()
        loop.exec()
        timer.stop()
        worker.join(1)
        self.assertEqual(ended, [True])

    def test_offline_analysis_must_clear_queued_active_before_backend_close(self):
        service = self.make_service()
        service.auto_capture.offline_analysis.active = True
        service.auto_capture.lifecycle.request_stop()
        with self.assertRaises(RuntimeError):
            finish_backends(service, threading.Event())
        service.openwrt_backend.stop.assert_not_called()
        service.auto_capture.offline_analysis.active = False
        service.auto_capture.offline_analysis.activityChanged.emit()
        service.auto_capture.owner.shutdown.assert_called_once()
        finish_backends(service, threading.Event())
        self.assertTrue(service._shutdown_complete)

    def test_deployment_lock_keeps_ssh_open_until_side_effect_worker_finishes(self):
        service = self.make_service()
        service.auto_capture._boot_operation_lock = threading.Lock()
        service.auto_capture._boot_operation_lock.acquire()
        service.auto_capture.lifecycle.request_stop()
        finished = threading.Event()
        errors = []

        def finish_shutdown():
            try:
                service.auto_capture.lifecycle.wait(threading.Event(), timeout=2)
                finished.set()
            except Exception as exc:
                errors.append(exc)

        waiter = threading.Thread(target=finish_shutdown)
        waiter.start()
        try:
            self.assertFalse(finished.wait(0.05))
            self.assertTrue(service.auto_capture._boot_operation_lock.locked())
        finally:
            service.auto_capture._boot_operation_lock.release()
        waiter.join(1)
        self.assertFalse(waiter.is_alive())
        self.assertEqual(errors, [])
        self.assertTrue(finished.is_set())

    def test_backend_failure_does_not_publish_success(self):
        service = self.make_service()
        service.auto_capture.lifecycle.request_stop()
        service.openwrt_backend.stop.side_effect = OSError('transport close failed')
        with self.assertRaises(OSError):
            finish_backends(service, threading.Event())
        self.assertFalse(service._shutdown_complete)

    def test_runtime_keeps_window_and_allows_retry_after_cleanup_failure(self):
        runtime = NS(_exiting=True, _ready_to_close=False,
                     capture_service=NS(_shutdown_failed=True), main_window=Mock())
        RouterRuntime._maybe_finish_exit(runtime)
        self.assertFalse(runtime._exiting)
        runtime.main_window.setEnabled.assert_called_once_with(True)
        runtime.main_window.close.assert_not_called()

    def test_runtime_requires_backend_success_not_merely_shutdown_started(self):
        runtime = NS(_exiting=True, _ready_to_close=False,
                     capture_service=NS(_shutdown_failed=False, _shutdown_complete=False,
                                        _shutdown_started=True),
                     idle_blockers=lambda: [], app_updates=NS(active=False),
                     cracker_updates=NS(active=False), main_window=Mock())
        RouterRuntime._maybe_finish_exit(runtime)
        runtime.main_window.close.assert_not_called()


if __name__ == '__main__':
    unittest.main()
