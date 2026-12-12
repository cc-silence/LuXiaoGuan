"""Offline bundle evidence preserves route behavior and export-only delivery."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from unittest.mock import MagicMock, Mock, patch
import zipfile

import requests
from modules.network_policy import NetworkChannel
from modules.capture_services.openwrt.common_bundle_download import _receive
from modules.capture_services.openwrt.common_bundle_diagnostics import (
    observing, diagnosed, snapshot, sanitized_download_evidence, RouteAttempt, MAX_RECORDS)


class CommonBundleDiagnosticTests(unittest.TestCase):
    def setUp(self):
        self.stack = ExitStack()
        self.addCleanup(self.stack.close)
        self.messages = []
        self.stack.enter_context(observing(lambda text, level: self.messages.append((text, level))))
        self.session = MagicMock()
        self.session.__enter__.return_value = self.session
        self.stack.enter_context(patch("requests.Session", return_value=self.session))
        self.bridge = MagicMock()
        self.bridge.__enter__.return_value = self.bridge
        self.bridge.http_proxy.side_effect = lambda value: value
        self.stack.enter_context(patch("modules.http_socks_bridge.ProxyBridgePool", return_value=self.bridge))
        self.channels = [NetworkChannel("http_proxy", "untrusted label", "http://user:password@proxy:80"),
                         NetworkChannel("socks_proxy", "SOCKS", "socks5://proxy:1080"),
                         NetworkChannel("system_proxy", "system", "http://proxy:81"),
                         NetworkChannel("direct", "direct")]

    def response(self, status=200, blocks=(b"ok",), headers=None):
        response = MagicMock(status_code=status, headers=headers or {})
        response.__enter__.return_value = response
        response.iter_content.return_value = blocks
        return response

    def receive(self, **kwargs):
        return _receive("https://user:password@fixture/private?token=secret", kwargs.pop("target", None),
                        kwargs.pop("limit", 100), kwargs.pop("cancel", Event()), lambda *_: None,
                        time.monotonic() + 30, kwargs.pop("channels", self.channels), **kwargs)

    def rows(self):
        return [json.loads(text.split(" ", 1)[1]) for text, _ in self.messages]

    def test_all_route_categories_and_status_failover_keep_original_order(self):
        self.session.get.side_effect = [self.response(407), self.response(503), self.response(429), self.response()]
        self.assertEqual(self.receive(), b"ok")
        rows = self.rows()
        self.assertEqual([r["route"] for r in rows[::2]], [c.name for c in self.channels])
        self.assertEqual([r["http_status"] for r in rows[1::2]], [407, 503, 429, 200])
        self.assertEqual(rows[-1]["downloaded_bytes"], 2)
        self.assertEqual(rows[-1]["status"], "success")
        self.assertEqual(rows[-1]["attempt_id"], rows[-2]["attempt_id"])
        self.assertNotEqual(rows[0]["attempt_id"], rows[-1]["attempt_id"])
        self.assertTrue(all("timestamp" in row for row in sanitized_download_evidence(rows)))
        self.assertFalse(self.session.trust_env)
        self.assertTrue(all(level == "diagnostic" for _, level in self.messages))
        for row in rows:
            self.assertGreaterEqual(row["elapsed_ms"], 0)
            self.assertEqual(row["target"], "https://fixture:443")

    def test_bridge_error_and_chained_errno_are_safe(self):
        failure = requests.ConnectionError("password secret")
        failure.__cause__ = ConnectionRefusedError(111, "password secret")
        self.bridge.http_proxy.side_effect = [OSError(5, "password"), "", "", ""]
        self.session.get.side_effect = [failure, self.response()]
        self.assertEqual(self.receive(), b"ok")
        failed = [row for row in self.rows() if "exception_type" in row]
        self.assertEqual([row["stage"] for row in failed], ["proxy_prepare", "connect_headers"])
        self.assertEqual(failed[-1]["errno"], 111)
        self.assertEqual(failed[-1]["exception_type"], "ConnectionError")
        self.assertEqual(sanitized_download_evidence(failed)[-1]["connection_reason"], "connection_refused")
        for secret in ("password", "secret", "user", "private", "untrusted label"):
            self.assertNotIn(secret, str(self.messages))

    def test_body_failure_preserves_partial_bytes(self):
        def blocks():
            yield b"abcd"
            raise requests.ReadTimeout("password")
        self.session.get.return_value = self.response(blocks=blocks())
        with self.assertRaises(RuntimeError):
            self.receive(channels=self.channels[-1:])
        row = self.rows()[-1]
        self.assertEqual((row["stage"], row["downloaded_bytes"], row["exception_type"]),
                         ("read_body", 4, "ReadTimeout"))

    def test_resumed_bytes_exclude_existing_cache(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "archive.part"
            target.write_bytes(b"ab")
            self.session.get.return_value = self.response(206, (b"cd",), {"Content-Range": "bytes 2-3/4", "Content-Length": "2"})
            self.assertEqual(self.receive(target=target, limit=4, expected_sha=hashlib.sha256(b"abcd").hexdigest()), 4)
            self.assertEqual(target.read_bytes(), b"abcd")
        self.assertEqual(self.rows()[-1]["downloaded_bytes"], 2)
        self.assertEqual(self.session.get.call_args.kwargs["headers"]["Range"], "bytes=2-")

    def test_cancellation_and_integrity_error_still_propagate(self):
        cancel = Event()
        def blocks():
            yield b"ab"
            cancel.set()
            yield b"cd"
        self.session.get.return_value = self.response(blocks=blocks())
        with self.assertRaises(InterruptedError):
            self.receive(cancel=cancel)
        self.assertEqual(self.rows()[-1]["status"], "cancelled")
        self.assertEqual(self.rows()[-1]["downloaded_bytes"], 2)
        cancel.clear()
        self.session.get.return_value = self.response(blocks=(b"overflow",))
        with self.assertRaises(ValueError):
            self.receive(limit=2)
        self.assertEqual(self.rows()[-1]["exception_type"], "ValueError")

    def test_export_keeps_bounded_metadata_without_secret_values(self):
        from modules.log_services import export_logs
        self.session.get.return_value = self.response()
        self.receive(channels=self.channels[-1:])
        self.assertEqual(len(self.messages), 2)
        self.assertTrue(all(len(text) < 1024 for text, _ in self.messages))
        with tempfile.TemporaryDirectory() as directory:
            path = str(Path(directory) / "logs.zip")
            export_logs(path, "dependency", self.messages)
            with zipfile.ZipFile(path) as archive:
                text = archive.read("information.txt").decode("utf-8")
        self.assertIn("offline_bundle_download", text)
        self.assertIn("downloaded_bytes", text)
        for secret in ("password", "token=secret", "/private", "user@"):
            self.assertNotIn(secret, text)

    def test_worker_sink_is_scoped_and_delivery_failure_cannot_fail_download(self):
        @diagnosed
        def operation(cancel, progress, stage):
            return self.receive(channels=self.channels[-1:])
        self.session.get.return_value = self.response()
        sink = Mock(side_effect=RuntimeError("observer failed"))
        self.assertEqual(operation(Event(), Mock(), sink), b"ok")
        self.assertEqual(sink.call_count, 2)
        self.assertFalse(self.messages)
        self.receive(channels=self.channels[-1:])
        self.assertEqual(len(self.messages), 2)

    def test_service_forwards_diagnostics_without_changing_status(self):
        from modules.capture_services.common_bundle_service import CommonBundleDownloadService
        service = Mock(message="visible status")
        CommonBundleDownloadService._stage(service, "safe evidence", "diagnostic")
        service.owner.dependencyMessageGenerated.emit.assert_called_once_with("safe evidence", "diagnostic")
        self.assertEqual(service.message, "visible status")
        service.changed.emit.assert_not_called()

    def test_snapshot_is_global_bounded_and_copies_rows(self):
        from types import SimpleNamespace
        channel = SimpleNamespace(name="direct", url="https://fixture/private?token=secret")
        with observing(None):
            attempt = RouteAttempt(channel, "archive")
            for _ in range(MAX_RECORDS + 20):
                attempt.emit("success")
        rows = snapshot()
        self.assertEqual(len(rows), MAX_RECORDS)
        rows[0]["target"] = "changed"
        self.assertNotEqual(snapshot()[0]["target"], "changed")

    def test_sanitizer_rejects_arbitrary_fields_labels_and_unsafe_errno(self):
        row = dict(kind="capture", resource="archive", route="direct", stage="read_body",
                   status="success", target="https://user:password@fixture/private?token=secret",
                   exception_type="ValueError", http_status=200, downloaded_bytes=2,
                   errno="secret", winerror=2**100, error="secret", headers={"Cookie": "secret"})
        from modules.log_history import HistoryMasker
        from modules.display_privacy import masker_for
        masker = HistoryMasker()
        masker.identities = masker_for(["fixture"])
        rows = sanitized_download_evidence([row] * (MAX_RECORDS + 1), masker)
        self.assertEqual(len(rows), MAX_RECORDS)
        self.assertNotIn("fixture", rows[0]["target"])
        self.assertEqual(rows[0]["kind"], "capture")
        for key in ("errno", "winerror", "error", "headers"):
            self.assertNotIn(key, rows[0])
        self.assertNotIn("secret", str(rows))
        self.assertEqual(sanitized_download_evidence(None), [])
        self.assertEqual(sanitized_download_evidence([dict(route=[], kind={})]), [{}])

    def test_capture_operation_records_kind_in_global_snapshot(self):
        @diagnosed
        def operation(cancel, progress, stage, kind="common"):
            return self.receive(channels=self.channels[-1:])
        self.session.get.return_value = self.response()
        self.assertEqual(operation(Event(), Mock(), Mock(), kind="capture"), b"ok")
        self.assertEqual(snapshot()[-1]["kind"], "capture")


if __name__ == "__main__":
    unittest.main()
