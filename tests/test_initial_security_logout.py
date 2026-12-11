"""Initial security completion shares the original-session logout on both OSes."""
import unittest
from unittest.mock import Mock, patch

from PySide6.QtTest import QSignalSpy
from modules.capture_services.lan_login_handoff import disconnect_after_configuration
from modules.capture_services.router_management_service import RouterManagementService
from tests import test_lan_login_handoff as lan_fixtures
from tests.test_router_policy_worker import Owner, wait_for


class InitialSecurityLogoutTests(unittest.TestCase):
    def fixture(self, kind="initial"):
        service, task, _result = lan_fixtures.LanLoginHandoffTests().fixture()
        task = (task[0], "policy_apply", dict(review=dict(kind=kind), backup_path=None), *task[3:])
        result = dict(outcome="applied", applied=True, note="Verified security setup")
        return service, task, result

    def test_verified_initial_setup_logs_out_even_without_ip_change(self):
        for platform in ("windows", "linux"):
            with self.subTest(platform=platform), patch("modules.platform_services.runtime.current_os", return_value=platform):
                service, task, result = self.fixture()
                disconnect_after_configuration(service, task, result)
                service.owner.disconnect_openwrt_async.assert_called_once_with()
                self.assertTrue(result["logout_requested"])

    def test_acknowledged_user_reconnect_setup_logs_out_before_later_verification(self):
        service, task, result = self.fixture()
        result.update(outcome="reconnect", applied=False, saved=True, await_reconnect=True)
        disconnect_after_configuration(service, task, result)
        service.owner.disconnect_openwrt_async.assert_called_once_with()
        self.assertTrue(result["await_reconnect"])

    def test_other_policy_changes_keep_original_login(self):
        for kind in ("ap", "station", "boot", "homepage"):
            with self.subTest(kind=kind):
                service, task, result = self.fixture(kind)
                disconnect_after_configuration(service, task, result)
                service.owner.disconnect_openwrt_async.assert_not_called()

    def test_unconfirmed_failed_restored_and_read_results_do_not_log_out(self):
        for changes in (dict(outcome="uncertain"), dict(outcome="restored"), dict(applied=False),
                        dict(outcome="saved"), dict(outcome="reconnect", applied=False, saved=False,
                                                  await_reconnect=True)):
            with self.subTest(changes=changes):
                service, task, result = self.fixture()
                result.update(changes)
                disconnect_after_configuration(service, task, result)
                service.owner.disconnect_openwrt_async.assert_not_called()
        service, task, result = self.fixture()
        task = (task[0], "initial_verify", *task[2:])
        disconnect_after_configuration(service, task, result)
        service.owner.disconnect_openwrt_async.assert_not_called()

    def test_new_login_is_preserved(self):
        service, task, result = self.fixture()
        service.manager.ssh._client = object()
        disconnect_after_configuration(service, task, result)
        service.owner.disconnect_openwrt_async.assert_not_called()

    def test_management_queue_requests_logout_after_releasing_initial_writer(self):
        fixture, task, result = self.fixture()
        owner = Owner(fixture.manager.ssh, Mock())
        self.addCleanup(owner.deleteLater)
        owner.disconnect_openwrt_async = Mock(side_effect=lambda: self.assertFalse(owner.task_controller.busy) or True)
        manager = RouterManagementService(owner)
        done = QSignalSpy(manager.completed)
        with patch("modules.capture_services.openwrt.router_policy.RouterPolicyManager") as policy:
            policy.return_value.apply.return_value = result
            key = manager.submit("policy_apply", **task[2])
            wait_for(done, 1)
        self.assertEqual(done.count(), 1)
        self.assertEqual(done.at(0)[0], key)
        self.assertTrue(done.at(0)[1]["logout_requested"])
        owner.disconnect_openwrt_async.assert_called_once_with()
        self.assertFalse(owner._openwrt_workers)
