"""SSH lifecycle evidence is observational, bounded and safe to export."""
import errno
import json
import threading
import unittest
from types import SimpleNamespace
from unittest.mock import Mock, patch

from modules.capture_services.openwrt.connection_diagnostics import (
    ConnectionDiagnostics, MAX_CONNECTION_EVENTS, sanitized_connection_events,
)
from modules.capture_services.openwrt.ssh_client import OpenWrtSshClient, SshChannelTimeout


class ConnectionDiagnosticsTests(unittest.TestCase):
    def test_shared_instance_and_identity_reset(self):
        owner = OpenWrtSshClient()
        self.assertIs(owner.connection_diagnostics, owner.login_diagnostics.connection_diagnostics)
        owner.configure("private-host", 22, "private-user")
        journal = owner.connection_diagnostics
        journal.established()
        context = journal.context()
        owner.configure("private-host", 22, "private-user")
        self.assertEqual(len(journal.snapshot()), 1)
        owner.configure("another-private-host", 22, "private-user")
        journal.record("transport_ended", **context)
        self.assertEqual(journal.snapshot(), [])

    def test_sanitization_rejects_secrets_and_unknown_class_names(self):
        secret = "password-host-account-command"
        error = type(secret, (OSError,), {})(errno.ECONNRESET, secret)
        transport = SimpleNamespace(active=False, saved_exception=error,
                                    get_exception=Mock(side_effect=AssertionError("must not consume")))
        journal = ConnectionDiagnostics()
        with patch("modules.capture_services.openwrt.connection_diagnostics.LOGGER") as logger:
            journal.record("transport_ended", transport=transport, error=error,
                           reason=secret, hostname=secret, stage=secret)
        result = journal.snapshot()[0]
        self.assertEqual(result["transport_exception_type"], "Exception")
        self.assertEqual(result["errno"], errno.ECONNRESET)
        self.assertEqual(result["transport_errno"], errno.ECONNRESET)
        self.assertNotIn(secret, json.dumps(result))
        self.assertNotIn(secret, str(logger.mock_calls))
        self.assertIs(transport.saved_exception, error)
        transport.get_exception.assert_not_called()
        self.assertEqual(sanitized_connection_events([dict(result, hostname=secret)]), [result])

    def test_bounded_history_and_snapshots_are_independent(self):
        journal = ConnectionDiagnostics()
        for _ in range(MAX_CONNECTION_EVENTS + 3):
            journal.record("close")
        rows = journal.snapshot()
        self.assertEqual(len(rows), MAX_CONNECTION_EVENTS)
        rows[0]["event"] = "private-value"
        self.assertEqual(journal.snapshot()[0]["event"], "close")
        with self.assertRaises(ValueError):
            sanitized_connection_events(rows + [{}])
        row = sanitized_connection_events([dict(errno=True, winerror="secret", elapsed_seconds=float("nan"))])[0]
        self.assertEqual(row, {})

    def test_keepalive_is_configuration_and_failure_is_safe(self):
        journal = ConnectionDiagnostics()
        journal.established()
        journal.keepalive(15, OSError(errno.EPERM, "secret"))
        journal.record("transport_ended")
        row = journal.snapshot()[-1]
        self.assertEqual(row["keepalive_status"], "failed")
        self.assertEqual(row["keepalive_seconds"], 15)
        self.assertEqual(row["liveness"], "not_checked")
        self.assertNotIn("secret", json.dumps(journal.snapshot()))

    def test_invalidate_and_explicit_close_are_distinct(self):
        for invalidate in (False, True):
            with self.subTest(invalidate=invalidate):
                owner = OpenWrtSshClient()
                raw = Mock()
                raw.get_transport.return_value = SimpleNamespace(active=True, saved_exception=None)
                owner._client = raw
                if invalidate:
                    owner._invalidate(raw, "private error host password")
                else:
                    owner.close()
                row = owner.connection_diagnostics.snapshot()[-1]
                self.assertEqual(row["event"], "invalidate" if invalidate else "close")
                self.assertTrue(row["transport_active"])
                self.assertNotIn("private", json.dumps(row))
                raw.close.assert_called_once()

    def test_transport_watch_records_original_exception_before_invalidation(self):
        owner = OpenWrtSshClient()
        transport = threading.Thread(target=lambda: None)
        transport.active = False
        transport.saved_exception = ConnectionResetError(errno.ECONNRESET, "secret")
        transport.get_exception = Mock(side_effect=AssertionError("must not consume"))
        transport.start()
        raw = Mock()
        raw.get_transport.return_value = transport
        owner._client = raw
        notified = threading.Event()
        owner.connection_lost_callback = lambda client: notified.set()
        owner._watch_transport(raw, transport)
        self.assertTrue(notified.wait(2))
        rows = owner.connection_diagnostics.snapshot()
        self.assertEqual([row["event"] for row in rows], ["transport_ended", "invalidate"])
        self.assertEqual(rows[0]["transport_exception_type"], "ConnectionResetError")
        self.assertEqual(rows[1]["reason"], "transport_ended")
        self.assertIsNotNone(transport.saved_exception)
        transport.get_exception.assert_not_called()

    def test_closed_or_replaced_transport_never_invalidates_new_login(self):
        owner = OpenWrtSshClient()
        raw = Mock()
        replacement = Mock()
        transport = threading.Thread(target=lambda: None)
        transport.active = False
        transport.saved_exception = None
        transport.start()
        owner._client = replacement
        owner.connection_lost_callback = Mock()
        done = threading.Event()
        original = owner.connection_diagnostics.record
        def record(*args, **kwargs):
            value = original(*args, **kwargs)
            done.set()
            return value
        with patch.object(owner.connection_diagnostics, "record", side_effect=record):
            owner._watch_transport(raw, transport)
            self.assertTrue(done.wait(2))
        self.assertIs(owner._client, replacement)
        self.assertFalse(owner.connection_diagnostics.snapshot()[-1]["current_connection"])
        owner.connection_lost_callback.assert_not_called()

    def test_transport_end_without_callback_only_records_and_does_not_invalidate(self):
        owner = OpenWrtSshClient()
        transport = threading.Thread(target=lambda: None)
        transport.active = False
        transport.saved_exception = None
        transport.start()
        raw = Mock()
        owner._client = raw
        observed = threading.Event()
        record = owner.connection_diagnostics.record
        def observe(*args, **kwargs):
            result = record(*args, **kwargs)
            observed.set()
            return result
        with patch.object(owner.connection_diagnostics, "record", side_effect=observe):
            owner._watch_transport(raw, transport)
            self.assertTrue(observed.wait(2))
        self.assertIs(owner._client, raw)
        raw.close.assert_not_called()
        self.assertEqual(owner.connection_diagnostics.snapshot()[-1]["transport_exception_state"], "not_recorded")

    def test_operation_failure_records_stage_liveness_and_safe_errno(self):
        for responsive in (False, True):
            with self.subTest(responsive=responsive):
                owner = OpenWrtSshClient()
                raw = Mock()
                raw.get_transport.return_value = SimpleNamespace(active=True, saved_exception=None)
                owner._client = raw
                def opener(register):
                    raise TimeoutError(errno.ETIMEDOUT, "private command host password")
                with patch("modules.capture_services.openwrt.ssh_liveness.probe_authenticated_connection", return_value=responsive) as probe:
                    with self.assertRaises(SshChannelTimeout):
                        owner._open_owned(raw, opener, lambda value: None, 1, None, "command")
                probe.assert_called_once_with(owner, raw)
                rows = owner.connection_diagnostics.snapshot()
                failed = next(row for row in rows if row["event"] == "operation_failed")
                self.assertEqual(failed["stage"], "channel_open")
                self.assertEqual(failed["kind"], "command")
                self.assertEqual(failed["errno"], errno.ETIMEDOUT)
                self.assertEqual(failed["liveness"], "responsive" if responsive else "unconfirmed")
                self.assertEqual(failed["invalidated"], not responsive)
                self.assertEqual(any(row["event"] == "invalidate" for row in rows), not responsive)
                self.assertNotIn("private", json.dumps(rows))

    def test_missing_exit_status_disconnected_command_retains_result_classification(self):
        from modules.capture_services.openwrt.command_runner import OpenWrtCommandRunner
        owner = OpenWrtSshClient()
        owner._client = Mock()
        owner._client.get_transport.return_value.is_active.return_value = False
        channel = Mock()
        channel.exit_status_ready.return_value = True
        channel.recv_ready.return_value = False
        channel.recv_stderr_ready.return_value = False
        channel.recv_exit_status.return_value = -1
        channel.transport = SimpleNamespace(active=False, saved_exception=EOFError("secret"))
        owner.exec_command = Mock(return_value=(Mock(), Mock(), Mock(), channel))
        runner = OpenWrtCommandRunner(owner)
        result = runner._run("private-operation", "private-command", 2)
        self.assertEqual(result.exit_code, -1)
        self.assertFalse(result.timed_out)
        self.assertEqual(result.failure_reason, "")
        row = owner.connection_diagnostics.snapshot()[-1]
        self.assertEqual(row["event"], "exit_status_missing")
        self.assertEqual(row["transport_exception_type"], "EOFError")
        self.assertNotIn("private", json.dumps(row))
