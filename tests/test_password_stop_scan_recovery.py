"""Stop cleanup and scan admission share device-bound verification recovery."""
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from modules.capture_services.backends.openwrt_backend import OpenWrtCaptureBackend
from modules.capture_services.openwrt.command_runner import OpenWrtCommandRunner
from modules.capture_services.openwrt.management_link import ManagementLink
from modules.capture_services.openwrt.operation_diagnostics import sanitized_operation_evidence
from modules.capture_services.openwrt.password_verification import OpenWrtPasswordVerifier
from modules.capture_services.openwrt.wifi_scanner import WifiScanResult
from modules.capture_services.scan_management_service import ScanManagementService
from modules.log_history import HistoryMasker
from tests import test_password_recovery as fixtures
from tests.test_command_channel_retry import closed


class StopScanRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.fixture = fixtures.RecoveryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.store = self.fixture.store
        self.client = NS(connected=True, host_fingerprint=fixtures.FP,
                         connection_generation=1, _client=object())
        self.runner = OpenWrtCommandRunner(self.client)
        self.answers = self.fixture.runner().run
        self.refusals = 0

        def execute(name, command, timeout, cancel, **options):
            if name == 'password_recovery_changes' and self.refusals:
                self.refusals -= 1
                raise closed(text='Channel closed.')
            return self.answers(name, command, timeout=timeout, cancel_event=cancel, **options)

        self.runner._run = Mock(side_effect=execute)
        self.verifier = OpenWrtPasswordVerifier(self.runner)
        self.verifier.recovery_journal = self.fixture.journal
        self.verifier._configuration_touched = True
        self.backend = OpenWrtCaptureBackend(ssh_client=self.client)
        self.backend.command_runner = self.runner
        self.backend.password_recovery_store = self.store
        self.backend._find_scan_radio = Mock(side_effect=self.find_radio)
        self.backend._check_remote_tmp = Mock(return_value=50)
        self.backend.workspace_manager.create = Mock()
        self.backend.radio_session.create = Mock(return_value=NS(interface='owned-monitor'))
        self.backend._finish_capture_task = Mock()

    def find_radio(self, *args, **options):
        self.assertEqual(self.store.records(fixtures.FP), [])
        self.assertIn('password_restore_network_check',
                      [call.args[0] for call in self.runner._run.call_args_list])
        return 'phy1'

    def stop(self):
        cancel = Event()
        cancel.set()
        return self.verifier._restore(self.fixture.journal.sta, self.fixture.journal.net,
                                      '/tmp/owned-backup', cancel)

    def preflight(self, event=None):
        with patch('modules.capture_services.scan_management_service.read_management_link',
                   return_value=ManagementLink('wired', 'eth0')), \
             patch('modules.capture_services.openwrt.scan_channel_policy.scan_takeover_needed',
                   return_value=False):
            return ScanManagementService._probe(NS(owner=NS(openwrt_backend=self.backend)),
                                                {'band': '5G'}, event or Event())

    def scan(self, settings=None):
        with patch('modules.capture_services.openwrt.management_link.require_management_link'), \
             patch('modules.capture_services.openwrt.scan_channel_policy.scan_takeover_needed',
                   return_value=False), \
             patch('modules.capture_services.password_scan_history.scan_with_password_history',
                   return_value=WifiScanResult((), 'scanned')):
            return self.backend.scan_wifi('b' * 32, settings or {'band': '5G'})

    def test_stop_readonly_probe_uses_existing_bounded_retry_and_ignores_task_cancel(self):
        self.refusals = 2
        self.assertEqual(self.stop(), '')
        self.assertEqual(self.store.records(fixtures.FP), [])
        calls = self.runner._run.call_args_list
        self.assertEqual(sum(call.args[0] == 'password_recovery_changes' for call in calls), 3)
        self.assertTrue(all(call.args[3] is None for call in calls))
        evidence = sanitized_operation_evidence(self.runner.operation_diagnostics.snapshot(), HistoryMasker())
        failure = evidence['command_failures'][0]
        self.assertEqual(failure['operation'], 'password_recovery_changes')

    def test_each_readonly_recovery_check_is_replay_safe_but_apply_is_not_extended(self):
        for name in ('password_recovery_changes', 'password_restore_config_check',
                     'password_restore_wireless_check', 'password_restore_network_check'):
            with self.subTest(operation=name):
                runner = OpenWrtCommandRunner(self.client)
                result = self.fixture.runner().run(name, 'read')
                runner._run = Mock(side_effect=[closed(), closed(), result])
                self.assertIs(runner.run(name, 'read', 10), result)
                self.assertEqual(runner._run.call_count, 3)
        runner = OpenWrtCommandRunner(self.client)
        runner._run = Mock(side_effect=closed())
        with self.assertRaises(Exception) as caught:
            runner.run('password_recovery_apply', 'mutation', 10)
        self.assertEqual(type(caught.exception).__name__, 'SSHException')
        self.assertEqual(runner._run.call_count, 1)

    def test_exhausted_stop_recovers_before_scan_preflight_reads_busy_radio(self):
        self.refusals = 3
        self.assertTrue(self.stop())
        self.assertEqual(len(self.store.records(fixtures.FP)), 1)
        self.assertEqual(self.preflight().phy, 'phy1')
        self.assertEqual(self.client.connection_generation, 1)
        self.assertTrue(self.client.connected)
        self.backend.workspace_manager.create.assert_not_called()

    def test_direct_scan_also_recovers_before_workspace_or_monitor_creation(self):
        self.assertEqual(self.scan().csv_path, 'scanned')
        self.backend.workspace_manager.create.assert_called_once()
        self.backend.radio_session.create.assert_called_once()

    def test_failed_recovery_blocks_both_scan_entries_before_new_resources(self):
        self.answers.side_effect = RuntimeError('private-router-output')
        for entry in (self.preflight, self.scan):
            with self.subTest(entry=entry.__name__), self.assertRaises(RuntimeError) as caught:
                entry()
            self.assertNotIn('private-router-output', str(caught.exception))
            self.assertEqual(len(self.store.records(fixtures.FP)), 1)
        self.backend._find_scan_radio.assert_not_called()
        self.backend.workspace_manager.create.assert_not_called()
        self.backend.radio_session.create.assert_not_called()

    def test_cancelled_preflight_preserves_record_without_router_requests(self):
        cancel = Event()
        cancel.set()
        with self.assertRaises(InterruptedError):
            self.preflight(cancel)
        self.runner._run.assert_not_called()
        self.assertEqual(len(self.store.records(fixtures.FP)), 1)

    def test_other_router_never_consumes_original_recovery_record(self):
        self.client.host_fingerprint = fixtures.OTHER
        with patch.object(self.backend, '_find_scan_radio', return_value='phy1'):
            self.assertEqual(self.preflight().fingerprint, fixtures.OTHER)
        self.runner._run.assert_not_called()
        self.assertEqual(len(self.store.records(fixtures.FP)), 1)

    def test_stale_scan_confirmation_cannot_start_password_recovery(self):
        with self.assertRaises(RuntimeError):
            self.scan({'band': '5G', 'management_scan_fingerprint': fixtures.OTHER})
        self.runner._run.assert_not_called()
        self.assertEqual(len(self.store.records(fixtures.FP)), 1)

    def test_other_task_cleanup_blocks_password_restore_before_scan(self):
        self.backend.reconnect_cleanup.pending = NS(device_fingerprint=fixtures.FP)
        for entry in (self.preflight, self.scan):
            with self.subTest(entry=entry.__name__), self.assertRaises(RuntimeError):
                entry()
            self.runner._run.assert_not_called()
            self.assertEqual(len(self.store.records(fixtures.FP)), 1)
        self.backend._find_scan_radio.assert_not_called()

    def test_unconfirmed_radio_takeover_blocks_password_restore_before_scan(self):
        from modules.capture_services.openwrt.radio_takeover import RadioTakeoverRecord
        self.backend.radio_takeover.pending_record = RadioTakeoverRecord('previous', 'radio1', 'phy1')
        for entry in (self.preflight, self.scan):
            with self.subTest(entry=entry.__name__), self.assertRaises(RuntimeError):
                entry()
            self.runner._run.assert_not_called()
            self.assertEqual(len(self.store.records(fixtures.FP)), 1)

    def test_connection_replaced_during_read_stops_before_any_recovery_mutation(self):
        for field, value in (('connection_generation', 2), ('host_fingerprint', fixtures.OTHER),
                             ('_client', object()), ('connected', False)):
            with self.subTest(field=field):
                original = getattr(self.client, field)
                def replace(*args, **options):
                    setattr(self.client, field, value)
                    return self.fixture.runner().run(*args, **options)
                self.answers.side_effect = replace
                self.runner._run.reset_mock()
                self.assertTrue(self.stop())
                self.assertEqual(self.runner._run.call_count, 1)
                self.assertEqual(len(self.store.records(fixtures.FP)), 1)
                setattr(self.client, field, original)


if __name__ == '__main__':
    unittest.main()
