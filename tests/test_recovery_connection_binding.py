"""Actual SSH submission stays bound to the connection admitted for recovery."""
import unittest
from concurrent.futures import ThreadPoolExecutor
from unittest.mock import patch

from modules.capture_services.openwrt.password_recovery import _RecoveryRunner
from tests import test_ssh_channel_isolation as ssh_fixture


class RecoveryConnectionBindingTests(unittest.TestCase):
    setUp = ssh_fixture.ChannelIsolationTests.setUp

    def test_replaced_connection_while_command_queued_never_receives_mutation(self):
        recovery = _RecoveryRunner(self.runner)
        wait_slot = self.runner._wait_command_slot

        def replace_after_queue(*args):
            result = wait_slot(*args)
            self.client._generation += 1
            return result

        with patch.object(self.runner, '_wait_command_slot', side_effect=replace_after_queue):
            with self.assertRaises(RuntimeError):
                recovery.run('password_recovery_apply', 'accept', timeout=2)
        self.assertEqual(self.server.commands, [])
        with ThreadPoolExecutor(max_workers=1) as pool:
            result = pool.submit(self.runner.run, 'fixture', 'accept', 2).result(timeout=3)
        self.assertEqual(result.exit_code, 0)

    def test_replaced_connection_at_transport_entry_never_receives_mutation(self):
        recovery = _RecoveryRunner(self.runner)
        execute = self.client.exec_command

        def replace_before_send(*args, **kwargs):
            self.client._generation += 1
            return execute(*args, **kwargs)

        with patch.object(self.client, 'exec_command', side_effect=replace_before_send):
            with self.assertRaises(RuntimeError):
                recovery.run('password_recovery_apply', 'accept', timeout=2)
        self.assertEqual(self.server.commands, [])

    def test_matching_connection_accepts_recovery_command(self):
        result = _RecoveryRunner(self.runner).run('password_recovery_changes', 'accept', timeout=2)
        self.assertEqual((result.exit_code, result.stdout), (0, 'ok\n'))
        self.assertEqual(self.server.commands, ['accept'])

    def test_connection_replaced_after_retry_decision_prevents_next_submission(self):
        recovery = _RecoveryRunner(self.runner)
        journal = self.runner.operation_diagnostics
        record = journal.record

        def replace_after_refusal(event, **data):
            result = record(event, **data)
            if data.get('reason') == 'channel_closed':
                self.client._generation += 1
            return result

        with patch.object(journal, 'record', side_effect=replace_after_refusal):
            with self.assertRaises(RuntimeError):
                recovery.run('password_recovery_changes', 'reject', timeout=2)
        self.assertEqual(self.server.commands, ['reject'])


if __name__ == '__main__':
    unittest.main()
