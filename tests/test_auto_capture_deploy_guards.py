"""Regression coverage for deployment admission and worker creation."""
import unittest
import threading
from types import SimpleNamespace as NS
from unittest.mock import Mock

from PySide6.QtCore import QObject, Signal

from modules.capture_services.openwrt.auto_capture_service import AutoCaptureService


class Owner(QObject):
    openwrtSnapshotChanged = Signal(object)

    def __init__(self):
        super().__init__()
        self.openwrt_backend = NS(command_runner=Mock(), ssh_client=Mock(),
                                 snapshot=NS(device=None))
        self.openwrt_snapshot = NS(host_fingerprint="")
        self.task_controller = NS(busy=False)
        self.settings = {}


class DeploymentGuardTests(unittest.TestCase):
    def test_obsolete_channel_close_does_not_hold_ui_stop_lock(self):
        _owner, service = self.make_service()
        cancel = threading.Event()
        channel = Mock()
        def opened(*args, **kwargs):
            cancel.set()
            return channel
        service.ssh.open_capture_stream.side_effect = opened
        lock_available = []
        def close():
            acquired = service._boot_log_lock.acquire(blocking=False)
            lock_available.append(acquired)
            if acquired:
                service._boot_log_lock.release()
        channel.close.side_effect = close
        try:
            service._run_boot_log_stream(cancel, service.ssh._client)
            channel.close.assert_called_once()
            self.assertEqual(lock_available, [True])
            self.assertIsNone(service._boot_log_channel)
        finally:
            service.deleteLater()

    def test_deployment_workers_execute_and_release_lock(self):
        for method_name in ('install_and_start_boot_script', 'install_or_update_boot_service'):
            with self.subTest(method=method_name):
                _owner, service = self.make_service()
                service.boot_manager = Mock()
                service.boot_manager.start_script.return_value = ''
                service._verify_boot_script_started = Mock(return_value=True)
                service.poll_boot_log = Mock()
                service.refresh_boot_status = Mock()
                service._start_background_thread = Mock()
                getattr(service, method_name)()
                worker = service._start_background_thread.call_args.args[0]
                worker.run()
                service.boot_manager.install_or_update.assert_called_once()
                self.assertFalse(service._boot_operation_lock.locked())
                service.deleteLater()

    def test_stuck_old_log_worker_does_not_open_replacement_stream(self):
        _owner, service = self.make_service()
        old_worker = Mock()
        old_worker.is_alive.return_value = True
        service._start_background_thread = Mock()
        service._restart_boot_log_stream(old_worker, service.ssh._client, 1)
        old_worker.join.assert_called_once_with(timeout=15)
        service._start_background_thread.assert_not_called()
        service.deleteLater()

    def test_closed_service_buttons_reject_work_before_start_or_path_resolution(self):
        """退出已关闭任务入口时，按钮不再启动线程、解析目录或访问路由器。"""
        _owner, service = self.make_service()
        service._disposed = True
        service._start_background_thread = Mock(side_effect=AssertionError("worker admitted"))
        service.get_output_dir = Mock(side_effect=AssertionError("path resolved"))
        service.offline_analysis.start = Mock(side_effect=AssertionError("analysis admitted"))
        try:
            for method, args in (
                ('clear_remote_cap_artifacts_async', ()),
                ('start_radio_capture', (None,)),
                ('start_boot_script', ()),
                ('install_and_start_boot_script', ()),
                ('install_or_update_boot_service', ()),
                ('toggle_autostart', (True,)),
                ('uninstall_boot_service', ()),
                ('stop_and_cleanup_capture', ()),
                ('pull_offline_artifacts_async', ()),
                ('analyze_offline_artifacts_async', ()),
                ('poll_resources', (True,)),
            ):
                with self.subTest(method=method):
                    self.assertIs(getattr(service, method)(*args), False)
            self.assertFalse(service._boot_operation_lock.locked())
        finally:
            service.deleteLater()

    def make_service(self):
        owner = Owner()
        service = AutoCaptureService(owner)
        service.sessions.clear()
        return owner, service

    def test_deployment_entries_create_worker_and_reject_duplicate(self):
        for method_name, args in (
            ("install_and_start_boot_script", ()),
            ("install_or_update_boot_service", ()),
        ):
            with self.subTest(method=method_name):
                _owner, service = self.make_service()
                start = Mock()
                service._start_background_thread = start
                getattr(service, method_name)(*args)
                start.assert_called_once()
                worker = start.call_args.args[0]
                self.assertTrue(worker.name.startswith("Install"))
                self.assertTrue(service._boot_operation_lock.locked())
                getattr(service, method_name)(*args)
                start.assert_called_once()
                self.assertTrue(service._boot_operation_lock.locked())
                service._boot_operation_lock.release()
                service.deleteLater()

    def test_worker_start_failure_releases_deployment_lock(self):
        for method_name in ("install_and_start_boot_script", "install_or_update_boot_service"):
            with self.subTest(method=method_name):
                _owner, service = self.make_service()
                service._start_background_thread = Mock(side_effect=RuntimeError("start failed"))
                with self.assertRaisesRegex(RuntimeError, "start failed"):
                    getattr(service, method_name)()
                self.assertFalse(service._boot_operation_lock.locked())
                service.deleteLater()


if __name__ == "__main__":
    unittest.main()
