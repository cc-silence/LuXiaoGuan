"""Linux manifest fallback when the bundled Qt OpenSSL plugin is unusable."""
import base64
import json
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtWidgets import QApplication

from modules.app_update_services.checker import UpdateChecker
from modules.app_update_services.manifest import canonical


APP = QApplication.instance() or QApplication([])


class LinuxRequestsManifestTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.key = Ed25519PrivateKey.generate()
        cls.public = base64.b64encode(cls.key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        payload = dict(
            schema=1, product="RouterManager", platform="linux-x64",
            variant="linux_debian", version="9.0.0", notes="fallback",
            url="https://updates.example.com/package.zip", size=1,
            sha256="a" * 64, published_at="2026-12-24T00:00:00+08:00",
        )
        cls.manifest = canonical(dict(
            payload=payload,
            signature=base64.b64encode(cls.key.sign(canonical(payload))).decode(),
        ))

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", str(len(cls.manifest)))
                self.end_headers()
                self.wfile.write(cls.manifest)

            def log_message(self, *_):
                pass

        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)

    def test_linux_fallback_uses_requests_and_keeps_signature_validation(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "config").mkdir()
            (root / "resources").mkdir()
            (root / "resources/app-update-baseline.json").write_text(
                json.dumps({"version": "1.0.0", "variant": "linux_mint",
                            "resource_revision": 0}), encoding="utf-8")
            config = root / "config/channel.json"
            config.write_text(json.dumps({
                "schema": 1,
                "enabled": True,
                "network_mode": "direct",
                "github_mirror": False,
                "manifest_url": f"http://127.0.0.1:{self.server.server_port}/manifest",
            }), encoding="utf-8")
            checker = UpdateChecker("1.0.0", config, public_key=self.public)
            result = []
            loop = QEventLoop()
            checker.completed.connect(lambda release, manual: (
                result.append(("ok", release)), loop.quit()))
            checker.failed.connect(lambda message, manual: (
                result.append(("failed", message)), loop.quit()))
            deadline = QTimer()
            deadline.setSingleShot(True)
            deadline.timeout.connect(loop.quit)
            deadline.start(5000)
            try:
                with patch("modules.app_update_services.checker.https_url",
                           side_effect=lambda value: value), \
                     patch("modules.app_update_services.checker.QSslSocket.supportsSsl",
                           return_value=False):
                    self.assertTrue(checker.check(manual=True))
                    loop.exec()
                self.assertEqual(result[0][0], "ok")
                self.assertEqual(result[0][1].version, "9.0.0")
                self.assertTrue(checker._requests_mode)
            finally:
                deadline.stop()
                checker.cancel()
                checker.deleteLater()
                APP.processEvents()


if __name__ == "__main__":
    unittest.main()
