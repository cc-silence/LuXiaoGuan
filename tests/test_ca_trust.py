"""Update trust expiry, session isolation, failure and platform boundaries."""
import datetime
from contextlib import contextmanager
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from modules.app_update_services import ca_trust


def _pem(*, expired, now=None, starts_in_days=-10, expires_in_days=10):
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'test-only')])
    now = now or datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now + datetime.timedelta(days=starts_in_days))
            .not_valid_after(now + datetime.timedelta(days=-1 if expired else expires_in_days))
            .sign(key, hashes.SHA256()))
    return cert.public_bytes(serialization.Encoding.PEM)


class FilterTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        patcher = patch('modules.platform_services.application_paths.user_state_dir', return_value=self.root / 'state')
        patcher.start()
        self.addCleanup(patcher.stop)
        platform = patch.object(ca_trust, 'is_linux', return_value=True)
        platform.start()
        self.addCleanup(platform.stop)

    def session(self, payload):
        source = self.root / ('source-%d.pem' % len(list(self.root.glob('source*'))))
        source.write_bytes(payload)
        return SimpleNamespace(verify=str(source))

    def test_expired_certificate_is_dropped(self):
        valid, expired = _pem(expired=False), _pem(expired=True)
        self.assertEqual(ca_trust.filtered_bundle(valid + expired), valid)

    def test_certificate_not_yet_valid_is_dropped(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        valid = _pem(expired=False, now=now)
        future = _pem(expired=False, now=now, starts_in_days=10, expires_in_days=30)
        self.assertEqual(ca_trust.filtered_bundle(valid + future), valid)

    def test_non_linux_session_is_unchanged(self):
        session = SimpleNamespace(verify=True)
        with patch.object(ca_trust, 'is_linux', return_value=False), patch.object(ca_trust, '_source_path') as source:
            with ca_trust.session_trust(session):
                self.assertIs(session.verify, True)
            source.assert_not_called()

    def test_download_uses_requests_source_and_ignores_unrelated_ssl_environment(self):
        with patch.dict('os.environ', {'SSL_CERT_FILE': '/missing/custom.pem',
                                      'REQUESTS_CA_BUNDLE': '/missing/requests.pem',
                                      'CURL_CA_BUNDLE': '/missing/curl.pem'}), \
             patch('requests.certs.where', return_value='/selected/requests.pem'):
            self.assertEqual(ca_trust._source_path(SimpleNamespace(verify=True)), Path('/selected/requests.pem'))
        self.assertEqual(ca_trust._source_path(SimpleNamespace(verify='/explicit.pem')), Path('/explicit.pem'))
        with self.assertRaises(ValueError):
            ca_trust._source_path(SimpleNamespace(verify=False))

    def test_concurrent_sessions_own_independent_bytes_and_cleanup(self):
        first, second = _pem(expired=False), _pem(expired=False)
        a, b = self.session(first), self.session(second)
        original_a, original_b = a.verify, b.verify
        with ca_trust.session_trust(a):
            path_a = Path(a.verify)
            with ca_trust.session_trust(b):
                path_b = Path(b.verify)
                self.assertNotEqual(path_a, path_b)
                self.assertEqual(path_a.read_bytes(), first)
                self.assertEqual(path_b.read_bytes(), second)
                if os.name == 'posix':
                    self.assertEqual(path_a.stat().st_mode & 0o777, 0o600)
                    self.assertEqual(path_a.parent.stat().st_mode & 0o777, 0o700)
            self.assertFalse(path_b.exists())
            self.assertEqual(path_a.read_bytes(), first)
        self.assertFalse(path_a.exists())
        self.assertEqual((a.verify, b.verify), (original_a, original_b))

    def test_explicit_ca_directory_keeps_requests_validation_and_ignores_environment(self):
        import requests
        directory = self.root / 'trusted-directory'
        directory.mkdir()
        with requests.Session() as session:
            session.verify = str(directory)
            session.trust_env = False
            with patch.dict('os.environ', {'REQUESTS_CA_BUNDLE': '/missing/requests.pem',
                                          'CURL_CA_BUNDLE': '/missing/curl.pem'}), \
                 patch.object(ca_trust, 'filtered_bundle') as filter_certificates:
                with ca_trust.session_trust(session):
                    settings = session.merge_environment_settings('https://localhost', {}, False, None, None)
                    connection = SimpleNamespace()
                    session.get_adapter('https://localhost').cert_verify(
                        connection, 'https://localhost', settings['verify'], None)
                    self.assertEqual(connection.ca_cert_dir, str(directory))
                    self.assertEqual(connection.cert_reqs, 'CERT_REQUIRED')
                    self.assertEqual(session.verify, str(directory))
                filter_certificates.assert_not_called()
        self.assertFalse((self.root / 'state').exists())

    def test_each_new_session_rechecks_expiry_without_source_changes(self):
        now = datetime.datetime.now(datetime.timezone.utc)
        valid = _pem(expired=False, now=now, expires_in_days=20)
        expiring = _pem(expired=False, now=now)
        session = self.session(valid + expiring)
        clock = type('Clock', (), {'now': staticmethod(lambda _: now)})
        with patch.object(ca_trust.datetime, 'datetime', clock):
            with ca_trust.session_trust(session):
                self.assertEqual(len(x509.load_pem_x509_certificates(Path(session.verify).read_bytes())), 2)
            now += datetime.timedelta(days=11)
            with ca_trust.session_trust(session):
                self.assertEqual(Path(session.verify).read_bytes(), valid)

    def test_invalid_empty_missing_and_unwritable_source_stops_before_download(self):
        with patch('modules.app_update_services.diagnostics.record') as record:
            for payload in (b'invalid', b'', _pem(expired=True)):
                session = self.session(payload)
                original = session.verify
                with self.assertRaises(ValueError), ca_trust.session_trust(session):
                    self.fail('invalid trust allowed a download')
                self.assertEqual(session.verify, original)
            session = SimpleNamespace(verify=str(self.root / 'missing.pem'))
            with self.assertRaises(OSError), ca_trust.session_trust(session):
                self.fail('missing trust allowed a download')
            session = self.session(_pem(expired=False))
            with patch('modules.platform_services.application_paths.user_state_dir', side_effect=PermissionError('private path')):
                with self.assertRaises(PermissionError), ca_trust.session_trust(session):
                    self.fail('failed preparation allowed a download')
            self.assertNotIn('private path', str(record.call_args))

    def test_cancelled_or_failed_download_releases_snapshot(self):
        session = self.session(_pem(expired=False))
        original = session.verify
        with self.assertRaises(InterruptedError):
            with ca_trust.session_trust(session):
                snapshot = Path(session.verify)
                raise InterruptedError('fixture')
        self.assertFalse(snapshot.parent.exists())
        self.assertEqual(session.verify, original)

    def test_snapshot_creation_and_write_failures_are_recorded_and_cleaned(self):
        @contextmanager
        def failed_write(**kwargs):
            with tempfile.NamedTemporaryFile(**kwargs) as stream:
                def write(_):
                    raise OSError('private path and error details')
                yield SimpleNamespace(write=write, name=stream.name)

        failing = Mock(side_effect=PermissionError('private path and error details'))
        for label, directory_factory, file_factory in (
                ('directory', failing, tempfile.NamedTemporaryFile),
                ('file', tempfile.TemporaryDirectory, failing),
                ('write', tempfile.TemporaryDirectory, failed_write)):
            with self.subTest(stage=label):
                session = self.session(_pem(expired=False))
                original = session.verify
                helpers = SimpleNamespace(TemporaryDirectory=directory_factory,
                                          NamedTemporaryFile=file_factory)
                with patch.object(ca_trust, 'tempfile', helpers), \
                     patch('modules.app_update_services.diagnostics.record') as record:
                    with self.assertRaises(OSError), ca_trust.session_trust(session):
                        self.fail('failed snapshot allowed a download')
                    record.assert_called_once()
                    self.assertEqual(record.call_args.args[0], 'ca_preparation_failed')
                    self.assertNotIn('private path', str(record.call_args))
                self.assertEqual(session.verify, original)
                self.assertEqual(list((self.root / 'state').iterdir()), [])

    def test_qt_preserves_default_trust_and_verification_options(self):
        from PySide6.QtNetwork import QSslConfiguration, QSslCertificate, QSslSocket
        original = QSslConfiguration.defaultConfiguration()
        custom = QSslConfiguration(original)
        valid = QSslCertificate.fromData(_pem(expired=False))[0]
        expired = QSslCertificate.fromData(_pem(expired=True))[0]
        custom.setCaCertificates([valid, expired])
        custom.setPeerVerifyMode(QSslSocket.VerifyPeer)
        QSslConfiguration.setDefaultConfiguration(custom)
        try:
            with patch.object(ca_trust, 'is_linux', return_value=True):
                filtered = ca_trust.qt_configuration()
            self.assertEqual(filtered.caCertificates(), [valid])
            self.assertEqual(filtered.peerVerifyMode(), QSslSocket.VerifyPeer)
            self.assertEqual(filtered.protocol(), custom.protocol())
            self.assertEqual(QSslConfiguration.defaultConfiguration().caCertificates(), [valid, expired])
        finally:
            QSslConfiguration.setDefaultConfiguration(original)
