"""Regular selection admission runs recovery first; read-only/auto stay separate."""
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from modules.capture_services.backends.openwrt_backend import OpenWrtCaptureBackend
from modules.capture_services.openwrt.command_runner import RemoteCommandResult
from modules.capture_services.openwrt.management_link import ManagementLink
from modules.capture_services.scan_management_service import ScanManagementService
from tests.test_radio_usage import runtime, snapshot
from modules.capture_services.openwrt.radio_usage import parse_radio_usage
from modules.capture_services.openwrt.regular_capture_cleanup import (
    bind_regular_capture_admission, prepare_regular_capture_selection,
)


class RegularSelectionTests(unittest.TestCase):
    def setUp(self):
        self.backend = OpenWrtCaptureBackend()
        self.backend.ssh_client = NS(connected=True, host_fingerprint="same")
        self.backend.reconnect_cleanup = Mock()
        self.backend.command_runner = Mock()
        self.backend._phy_supports_band = Mock(return_value=True)
        self.backend._phy_supports_channel = Mock(return_value=True)
        self.calls = []
        self.remaining = True
        self.inventory = "row|hcxmon0|phy2|26|\ndone\n"
        self.fail_stage = ""
        self.backend.command_runner.run.side_effect = self.run_remote
        self.owner = NS(owner=NS(openwrt_backend=self.backend))

    def run_remote(self, name, *args, **kwargs):
        self.calls.append(name)
        if name == self.fail_stage:
            return RemoteCommandResult(name, 73)
        if name == "regular_capture_inventory":
            return RemoteCommandResult(name, 0, self.inventory)
        if name == "regular_capture_stop":
            return RemoteCommandResult(name, 0, "STOPPED")
        if name == "regular_capture_remove":
            self.remaining = False
            return RemoteCommandResult(name, 0, "REMOVED")
        if name == "regular_capture_verify":
            return RemoteCommandResult(name, 0, "ABSENT")
        raise AssertionError("Unexpected router operation: " + name)

    def probe(self):
        module = "modules.capture_services.backends.openwrt_backend."

        def usages(*args):
            self.calls.append("usage")
            row = "I|phy2|hcxmon0|monitor|0|0\n" if self.remaining else ""
            return parse_radio_usage(snapshot(), runtime(row))

        def inventory(*args):
            self.calls.append("iwdev")
            return {"phy2": ()}, {}, {}

        with patch("modules.capture_services.openwrt.password_recovery_admission.prepare_scan"), \
                patch(module + "read_iwdev_complete", side_effect=inventory), \
                patch(module + "read_radio_usage", side_effect=usages), \
                patch("modules.capture_services.openwrt.radio_usage_evidence.record_usage_conflicts"), \
                patch("modules.capture_services.scan_management_service.read_management_link",
                      return_value=ManagementLink(status="wired")), \
                patch("modules.capture_services.openwrt.scan_channel_policy.scan_takeover_needed", return_value=False):
            return ScanManagementService._probe(self.owner, {"band": "5G"}, Event())

    def test_owned_residual_recovery_finishes_before_selection(self):
        self.assertEqual(self.probe().phy, "phy2")
        self.assertEqual(self.calls, ["regular_capture_inventory", "regular_capture_stop",
                                     "regular_capture_remove", "regular_capture_verify", "iwdev", "usage"])

    def test_unknown_residual_is_not_deleted_and_still_blocks(self):
        self.inventory = "done\n"
        with self.assertRaisesRegex(RuntimeError, "\u5f52\u5c5e\u5c1a\u672a\u786e\u8ba4"):
            self.probe()
        self.assertEqual(self.calls, ["regular_capture_inventory", "iwdev", "usage"])

    def test_each_failed_recovery_stage_prevents_selection(self):
        for stage in ("regular_capture_inventory", "regular_capture_stop",
                      "regular_capture_remove", "regular_capture_verify"):
            with self.subTest(stage=stage):
                self.calls.clear()
                self.fail_stage = stage
                with self.assertRaisesRegex(RuntimeError, "\u5e38\u89c4\u6293\u5305"):
                    self.probe()
                self.assertEqual(self.calls[-1], stage)
                self.assertNotIn("iwdev", self.calls)

    def test_generic_selection_remains_read_only(self):
        module = "modules.capture_services.backends.openwrt_backend."
        with patch(module + "read_iwdev_complete", return_value=({"phy2": ()}, {}, {})), \
                patch(module + "read_radio_usage", return_value=parse_radio_usage(snapshot(), runtime())):
            self.assertEqual(self.backend._find_scan_radio("5G", Event()), "phy2")
        self.backend.command_runner.run.assert_not_called()

    def test_takeover_probe_converts_cleanup_error_to_terminal_result(self):
        self.fail_stage = "regular_capture_inventory"
        target = NS(bssid="02:00:00:00:00:01", ssid="offline", band="5G", channel=36)
        result = self.backend.probe_handshake_takeover((target,), {})
        self.assertEqual(len(result), 1)
        self.assertTrue(result[0].error)
        self.assertEqual(self.calls, ["regular_capture_inventory"])

    def test_execution_cleanup_failure_does_not_create_workspace_or_start_scan(self):
        backend = self.backend
        backend._ensure_remote_tmp = Mock()
        backend._find_scan_radio = Mock()
        backend.workspace_manager.create = Mock()
        backend.wifi_scanner.scan = Mock()
        backend._finish_capture_task = Mock()
        self.fail_stage = "regular_capture_inventory"
        with patch("modules.capture_services.openwrt.password_recovery_admission.prepare_scan"):
            with self.assertRaisesRegex(RuntimeError, "\u5e38\u89c4\u6293\u5305"):
                backend.scan_wifi("regular-cleanup-offline", {"band": "5G"}, Event(),
                                  recover_regular_residuals=True)
        backend._find_scan_radio.assert_not_called()
        backend.workspace_manager.create.assert_not_called()
        backend.wifi_scanner.scan.assert_not_called()
        backend._finish_capture_task.assert_called_once()

    def test_batch_recovery_is_explicit_opt_in_and_stops_before_workspace(self):
        import inspect
        from tempfile import TemporaryDirectory
        from modules.capture_services.openwrt.models import AccessPointInfo
        backend = self.backend
        backend._ensure_remote_tmp = Mock()
        backend.workspace_manager.create = Mock()
        self.fail_stage = "regular_capture_inventory"
        self.assertIs(inspect.signature(OpenWrtCaptureBackend.capture_handshakes_passive)
                      .parameters["recover_regular_residuals"].default, False)
        with TemporaryDirectory() as folder:
            with self.assertRaisesRegex(RuntimeError, "\u5e38\u89c4\u6293\u5305"):
                backend.capture_handshakes_passive("regular-cleanup-offline", {"resolved_output_dir": folder},
                    (AccessPointInfo("02:00:00:00:00:01", band="5G", channel=36),), Event(),
                    recover_regular_residuals=True)
        backend.workspace_manager.create.assert_not_called()

    def test_automatic_scan_keeps_default_path_without_new_recovery(self):
        backend = self.backend
        backend._ensure_remote_tmp = Mock()
        backend._find_scan_radio = Mock(side_effect=RuntimeError("selection reached"))
        backend._finish_capture_task = Mock()
        with patch("modules.capture_services.openwrt.password_recovery_admission.prepare_scan"), \
                patch("modules.capture_services.openwrt.regular_capture_cleanup.prepare_regular_capture_selection") as cleanup:
            with self.assertRaisesRegex(RuntimeError, "selection reached"):
                backend.scan_wifi("regular-cleanup-offline", {"band": "5G"}, Event())
        cleanup.assert_not_called()
        self.backend.command_runner.run.assert_not_called()

    def admission_owner(self, *, busy=True, running=False, lifecycle=False, autostart=False):
        class Owner:
            pass
        owner = Owner()
        owner.task_controller = NS(busy=busy)
        owner.auto_capture = NS(is_any_capture_running=lambda: running, lifecycle=NS(active=lifecycle),
                                boot_status=NS(autostart_enabled=autostart))
        bind_regular_capture_admission(self.backend, owner)
        return owner

    def test_active_automatic_session_or_lifecycle_cannot_be_swept(self):
        for running, lifecycle in ((True, False), (False, True), (True, True)):
            with self.subTest(running=running, lifecycle=lifecycle):
                owner = self.admission_owner(running=running, lifecycle=lifecycle)
                with self.assertRaisesRegex(RuntimeError, "\u81ea\u52a8\u6293\u5305"):
                    prepare_regular_capture_selection(self.backend, Event())
                self.backend.command_runner.run.assert_not_called()
                self.assertTrue(owner.task_controller.busy)

    def test_admission_reservation_is_held_through_cleanup(self):
        owner = self.admission_owner()
        original = self.backend.command_runner.run.side_effect
        def guarded_run(*args, **kwargs):
            self.assertTrue(owner.task_controller.busy)
            return original(*args, **kwargs)
        self.backend.command_runner.run.side_effect = guarded_run
        self.assertEqual(prepare_regular_capture_selection(self.backend, Event()), 1)
        self.assertTrue(owner.task_controller.busy)

    def test_enabled_remote_autostart_is_preserved_even_before_running(self):
        owner = self.admission_owner(autostart=True)
        with self.assertRaisesRegex(RuntimeError, "\u81ea\u52a8\u6293\u5305"):
            prepare_regular_capture_selection(self.backend, Event())
        self.backend.command_runner.run.assert_not_called()
        self.assertTrue(owner.task_controller.busy)

    def test_missing_task_reservation_rejects_before_remote_reads(self):
        owner = self.admission_owner(busy=False)
        with self.assertRaisesRegex(RuntimeError, "admission"):
            prepare_regular_capture_selection(self.backend, Event())
        self.backend.command_runner.run.assert_not_called()
        self.assertFalse(owner.task_controller.busy)


if __name__ == "__main__":
    unittest.main()
