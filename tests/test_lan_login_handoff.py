"""LAN success ends only the original verified login, on both desktop platforms."""
import threading
from collections import deque
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from modules.capture_services.lan_login_handoff import disconnect_after_lan_change
from modules.capture_services.router_management_service import RouterManagementService
from tests.test_router_policy_worker import APP, Owner, wait_for
from PySide6.QtTest import QSignalSpy


class LanLoginHandoffTests(unittest.TestCase):
    def fixture(self, *, old="192.168.1.1", new="192.168.12.1", apply=True, config="network"):
        connection = object()
        ssh = SimpleNamespace(_client=connection, connected=True, host_fingerprint="original")
        owner = SimpleNamespace(_shutting_down=False, disconnect_openwrt_async=Mock(return_value=True))
        arguments = dict(review=dict(config=config, values=dict(ipaddr=old)),
                         values=dict(ipaddr=new), apply=apply)
        task = ("save", "common_save", arguments, "original", connection, threading.Event())
        service = SimpleNamespace(owner=owner, manager=SimpleNamespace(ssh=ssh), queue=deque(), cancel=Mock())
        result = dict(saved=True, applied=True, checked_apply=True, target_host=new, note="Verified")
        return service, task, result

    def test_verified_ip_change_uses_shared_disconnect_on_both_platforms(self):
        for platform in ("windows", "linux"):
            with self.subTest(platform=platform), patch("modules.platform_services.runtime.current_os", return_value=platform):
                service, task, result = self.fixture()
                disconnect_after_lan_change(service, task, result)
                service.owner.disconnect_openwrt_async.assert_called_once_with()
                self.assertTrue(result["relogin_required"])
                self.assertTrue(result["logout_requested"])

    def test_save_only_system_changes_and_unchanged_ip_keep_login(self):
        for options in (dict(apply=False), dict(config="system"), dict(new="192.168.1.1/24")):
            with self.subTest(options=options):
                service, task, result = self.fixture(**options)
                disconnect_after_lan_change(service, task, result)
                service.owner.disconnect_openwrt_async.assert_not_called()

    def test_unverified_failed_force_and_restored_outcomes_keep_login(self):
        for changes in (dict(saved=False), dict(applied=False), dict(checked_apply=False),
                        dict(outcome="restored"), dict(outcome="uncertain"),
                        dict(force_apply=True, checked_apply=False, applied=False)):
            with self.subTest(changes=changes):
                service, task, result = self.fixture()
                result.update(changes)
                disconnect_after_lan_change(service, task, result)
                service.owner.disconnect_openwrt_async.assert_not_called()

    def test_new_login_changed_device_and_shutdown_are_never_disconnected(self):
        for state in ("connection", "fingerprint", "shutdown"):
            service, task, result = self.fixture()
            if state == "connection":
                service.manager.ssh._client = object()
            elif state == "fingerprint":
                service.manager.ssh.host_fingerprint = "another-device"
            else:
                service.owner._shutting_down = True
            disconnect_after_lan_change(service, task, result)
            service.owner.disconnect_openwrt_async.assert_not_called()

    def test_old_queued_requests_cancel_before_logout(self):
        service, task, result = self.fixture()
        service.queue.extend((("old-read",), ("old-write",)))
        observed = []
        service.cancel.side_effect = lambda key: observed.append(key)
        service.owner.disconnect_openwrt_async.side_effect = lambda: observed.append("disconnect") or True
        disconnect_after_lan_change(service, task, result)
        self.assertEqual(observed, ["old-read", "old-write", "disconnect"])

    def test_disconnect_start_rejection_is_reported_without_claiming_logout(self):
        service, task, result = self.fixture()
        service.owner.disconnect_openwrt_async.return_value = False
        disconnect_after_lan_change(service, task, result)
        self.assertTrue(result["relogin_required"])
        self.assertFalse(result["logout_requested"])

    def test_login_switch_from_cancel_callback_keeps_new_connection(self):
        service, task, result = self.fixture()
        service.queue.append(("old-read",))
        service.cancel.side_effect = lambda _key: setattr(service.manager.ssh, "_client", object())
        disconnect_after_lan_change(service, task, result)
        service.owner.disconnect_openwrt_async.assert_not_called()

    def test_real_queue_finishes_writer_before_requesting_disconnect(self):
        service_fixture, task, result = self.fixture()
        owner = Owner(service_fixture.manager.ssh, Mock())
        owner.disconnect_openwrt_async = Mock(return_value=True)
        owner.disconnect_openwrt_async.side_effect = lambda: self.assertFalse(owner.task_controller.busy) or True
        self.addCleanup(owner.deleteLater)
        service = RouterManagementService(owner)
        completed = QSignalSpy(service.completed)
        with patch("modules.capture_services.openwrt.checked_apply.apply_common", return_value=result):
            key = service.submit("common_save", **task[2])
            wait_for(completed, 1)
        self.assertEqual(completed.count(), 1)
        self.assertEqual(completed.at(0)[0], key)
        self.assertTrue(completed.at(0)[1]["logout_requested"])
        owner.disconnect_openwrt_async.assert_called_once_with()
        self.assertIsNone(service.current)
        self.assertFalse(owner._openwrt_workers)

    def test_real_disconnect_worker_closes_transport_and_clears_login(self):
        from dataclasses import replace
        from types import MethodType
        from modules.capture_services.capture_service import CaptureService
        from modules.capture_services.openwrt.models import OpenWrtConnectionState, OpenWrtSessionSnapshot
        fixture, task, result = self.fixture()
        owner = Owner(fixture.manager.ssh, Mock())
        self.addCleanup(owner.deleteLater)
        owner._openwrt_password = "memory-only"
        owner.openwrt_backend.snapshot = replace(OpenWrtSessionSnapshot.initial(),
            connection_state=OpenWrtConnectionState.CONNECTED)
        owner.disconnect_openwrt_async = MethodType(CaptureService.disconnect_openwrt_async, owner)
        owner._on_openwrt_disconnect_succeeded = MethodType(CaptureService._on_openwrt_disconnect_succeeded, owner)
        closed = threading.Event()

        def disconnect():
            self.assertIsNot(threading.current_thread(), threading.main_thread())
            owner.openwrt_backend.ssh_client.connected = False
            owner.openwrt_backend.ssh_client._client = None
            owner.openwrt_backend.snapshot = OpenWrtSessionSnapshot.initial()
            closed.set()
            return owner.openwrt_backend.snapshot

        owner.openwrt_backend.disconnect = disconnect
        service = RouterManagementService(owner)
        service._policy_connection = task[4]
        completed = QSignalSpy(service.completed)
        activity = QSignalSpy(owner.activityChanged)
        with patch("modules.capture_services.openwrt.checked_apply.apply_common", return_value=result):
            service.submit("common_save", **task[2])
            wait_for(completed, 1)
            wait_for(activity, 3)
        APP.processEvents()
        self.assertTrue(closed.is_set())
        self.assertFalse(owner.openwrt_backend.ssh_client.connected)
        self.assertEqual(owner._openwrt_password, "")
        self.assertEqual(owner.openwrt_backend.snapshot.connection_state, OpenWrtConnectionState.DISCONNECTED)
        self.assertTrue(completed.at(0)[1]["logout_requested"])
        self.assertFalse(owner.task_controller.busy)
        self.assertFalse(owner._openwrt_workers)


class HandoffReentrancyTests(unittest.TestCase):
    def test_cancel_modal_cannot_start_remaining_readonly_request(self):
        fixture, task, result = LanLoginHandoffTests().fixture()
        owner = Owner(fixture.manager.ssh, Mock())
        self.addCleanup(owner.deleteLater)
        owner.disconnect_openwrt_async = Mock(return_value=True)
        service = RouterManagementService(owner)
        service.current = task
        owner.task_controller.begin("router_management", task[0])
        service.queue.extend((
            ("read-one", "common_read", {}, task[3], task[4], threading.Event()),
            ("read-two", "common_read", {}, task[3], task[4], threading.Event())))
        service._diagnostic_tasks.update({key: Mock() for key in ("read-one", "read-two")})
        owner._start_openwrt_worker = Mock()
        # File-browse cancellation displays a modal dialog and processes activity.
        service.failed.connect(lambda *_: service._drain())
        service._success(result)
        owner._start_openwrt_worker.assert_not_called()
        self.assertIsNone(service.current)
        self.assertFalse(service.queue)
        owner.disconnect_openwrt_async.assert_called_once()

    def test_real_connection_task_holds_readonly_queue_until_disconnect_finishes(self):
        from modules.capture_services.capture_service import CaptureService
        owner = CaptureService()
        self.addCleanup(owner.deleteLater)
        ssh = owner.openwrt_backend.ssh_client
        ssh._client = object()
        # The real SSH connected property needs an active transport.
        client = Mock()
        client.get_transport.return_value.is_active.return_value = True
        client.get_transport.return_value.get_remote_server_key.return_value.asbytes.return_value = b"synthetic-key"
        ssh._client = client
        owner._start_openwrt_worker = Mock()
        self.assertTrue(owner.disconnect_openwrt_async())
        try:
            key = owner.router_management.submit("common_read", config="network")
            self.assertIsNone(owner.router_management.current)
            self.assertIn(key, [item[0] for item in owner.router_management.queue])
            self.assertTrue(all(item[1] in owner.router_management.READ_ONLY
                                for item in owner.router_management.queue))
            self.assertEqual(owner._start_openwrt_worker.call_count, 1)
        finally:
            owner.router_management.shutdown()
            owner.task_controller.finish()
            ssh._client = None

    def test_missing_note_does_not_interrupt_result_publication(self):
        service, task, result = LanLoginHandoffTests().fixture()
        result.pop("note")
        disconnect_after_lan_change(service, task, result)
        self.assertTrue(result["logout_requested"])
        self.assertTrue(result["note"])
