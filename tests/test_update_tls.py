"""Real loopback TLS: stale cross-certificates, strict verification and updates."""
import base64
import datetime
import hashlib
import json
import os
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from pathlib import Path
import ssl
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import requests
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, ed25519
from cryptography.x509.oid import NameOID
from PySide6.QtCore import QEventLoop, QTimer
from PySide6.QtNetwork import QSslCertificate, QSslConfiguration
from PySide6.QtWidgets import QApplication

from modules.app_update_services import ca_trust
from modules.app_update_services.checker import UpdateChecker
from modules.app_update_services.manifest import canonical
from modules.app_update_services.linux_full_package_transfer import _receive
from modules.network_policy import NetworkChannel

APP = QApplication.instance() or QApplication([])


def certificate(name, key, issuer_name, issuer_key, *, ca, expired=False):
    now = datetime.datetime.now(datetime.timezone.utc)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, issuer_name)])
    builder = (x509.CertificateBuilder().subject_name(subject).issuer_name(issuer)
               .public_key(key.public_key()).serial_number(x509.random_serial_number())
               .not_valid_before(now - datetime.timedelta(days=10))
               .not_valid_after(now + datetime.timedelta(days=-1 if expired else 10))
               .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
               .add_extension(x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False)
               .add_extension(x509.AuthorityKeyIdentifier.from_issuer_public_key(issuer_key.public_key()), critical=False))
    if not ca:
        builder = builder.add_extension(x509.SubjectAlternativeName([x509.DNSName('localhost')]), critical=False)
    return builder.sign(issuer_key, hashes.SHA256()).public_bytes(serialization.Encoding.PEM)


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux trust handling')
class UpdateTLSTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        root = Path(cls.temp.name)
        ca_key, intermediate_key, leaf_key = [ec.generate_private_key(ec.SECP256R1()) for _ in range(3)]
        cls.root_ca = certificate('root', ca_key, 'root', ca_key, ca=True)
        old = certificate('intermediate', intermediate_key, 'root', ca_key, ca=True, expired=True)
        new = certificate('intermediate', intermediate_key, 'root', ca_key, ca=True)
        leaf = certificate('localhost', leaf_key, 'intermediate', intermediate_key, ca=False)
        cls.ca_file = root / 'system.pem'
        cls.ca_file.write_bytes(cls.root_ca + old)
        chain_file, key_file = root / 'server.pem', root / 'key.pem'
        chain_file.write_bytes(leaf + new)
        key_file.write_bytes(leaf_key.private_bytes(serialization.Encoding.PEM,
                             serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))
        cls.body = b'signed package bytes'
        signer = ed25519.Ed25519PrivateKey.generate()
        cls.public = base64.b64encode(signer.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        payload = dict(schema=1, product='RouterManager', platform='linux-x64', version='9.0.0',
                       notes='TLS fixture', url='https://updates.example.com/package.zip',
                       size=len(cls.body), sha256=hashlib.sha256(cls.body).hexdigest(),
                       published_at='2026-12-12T12:00:00+08:00')
        cls.manifest = canonical(dict(payload=payload, signature=base64.b64encode(
            signer.sign(canonical(payload))).decode()))

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                body = cls.manifest if self.path.split('?')[0] == '/manifest' else cls.body
                self.send_response(200)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)
            def log_message(self, *_):
                pass

        cls.server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(chain_file, key_file)
        cls.server.socket = context.wrap_socket(cls.server.socket, server_side=True)
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()
        cls.url = f'https://localhost:{cls.server.server_port}'

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()
        cls.thread.join(timeout=3)
        cls.temp.cleanup()

    def setUp(self):
        self.state = tempfile.TemporaryDirectory()
        self.addCleanup(self.state.cleanup)
        for patcher in (
            patch.object(ca_trust, '_source_path', return_value=self.ca_file),
            patch('modules.platform_services.application_paths.user_state_dir',
                  return_value=Path(self.state.name)),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_requests_repairs_stale_chain_but_rejects_wrong_hostname_and_untrusted_ca(self):
        with requests.Session() as session:
            session.trust_env = False
            with self.assertRaises(requests.exceptions.SSLError):
                session.get(self.url, verify=str(self.ca_file), timeout=3)
            with ca_trust.session_trust(session):
                with session.get(self.url, timeout=3) as response:
                    self.assertEqual(response.content, self.body)
                with self.assertRaises(requests.exceptions.SSLError):
                    session.get(self.url.replace('localhost', '127.0.0.1'), timeout=3)
                other_key = ec.generate_private_key(ec.SECP256R1())
                other = Path(self.state.name) / 'other.pem'
                other.write_bytes(certificate('other', other_key, 'other', other_key, ca=True))
                with self.assertRaises(requests.exceptions.SSLError):
                    session.get(self.url, verify=str(other), timeout=3)

    def run_check(self, checker, *, expected_started=True):
        results = []
        loop = QEventLoop()
        completed = lambda value, manual: (results.append(('ok', value)), loop.quit())
        failed = lambda value, manual: (results.append(('failed', value)), loop.quit())
        checker.completed.connect(completed)
        checker.failed.connect(failed)
        deadline = QTimer()
        deadline.setSingleShot(True)
        deadline.timeout.connect(loop.quit)
        deadline.start(5000)
        try:
            # Only the loopback test port bypasses production URL restrictions.
            with patch('modules.app_update_services.checker.https_url', side_effect=lambda value: value):
                self.assertEqual(checker.check(manual=True), expected_started)
                if not results:
                    loop.exec()
            self.assertEqual(len(results), 1)
            self.assertFalse(checker.active)
            return results[0]
        finally:
            deadline.stop()
            checker.cancel()
            checker.completed.disconnect(completed)
            checker.failed.disconnect(failed)

    def test_qt_reads_signed_linux_manifest_and_refreshes_trust_on_repeat_check(self):
        config = Path(self.state.name) / 'channel.json'
        config.write_text(json.dumps(dict(schema=1, enabled=True, network_mode='direct',
                                         github_mirror=False, manifest_url=self.url + '/manifest')), encoding='utf-8')
        original = QSslConfiguration.defaultConfiguration()
        custom = QSslConfiguration(original)
        custom.setCaCertificates(QSslCertificate.fromData(self.ca_file.read_bytes()))
        QSslConfiguration.setDefaultConfiguration(custom)
        checker = UpdateChecker('1.3.3_alpha', config, public_key=self.public)
        try:
            first = self.run_check(checker)
            self.assertEqual(first[0], 'ok')
            self.assertEqual(first[1].version, '9.0.0')
            # Removing the trusted root must affect the next check immediately.
            custom.setCaCertificates([])
            QSslConfiguration.setDefaultConfiguration(custom)
            with patch('modules.app_update_services.diagnostics.record'), \
                 patch('modules.app_update_services.checker.QNetworkAccessManager') as manager:
                self.assertEqual(self.run_check(checker, expected_started=False)[0], 'failed')
                manager.assert_not_called()
        finally:
            checker.deleteLater()
            APP.processEvents()
            QSslConfiguration.setDefaultConfiguration(original)

    def test_full_package_receiver_uses_filtered_trust_and_verifies_signed_bytes(self):
        from modules.platform_services.linux_update_files import RootedFiles
        stage = Path(self.state.name) / 'stage'
        stage.mkdir(mode=0o700)
        worker = SimpleNamespace(channels=[NetworkChannel('direct', 'fixture')], progress=Mock())
        release = SimpleNamespace(url=self.url + '/package.zip', mirrors=(), size=len(self.body),
                                  sha256=hashlib.sha256(self.body).hexdigest())
        with RootedFiles(stage) as staged:
            _receive(worker, release, staged, lambda: None)
        self.assertEqual((stage / 'package.zip').read_bytes(), self.body)


if __name__ == '__main__':
    unittest.main()
