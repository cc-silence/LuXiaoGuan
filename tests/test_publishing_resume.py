"""Offline regressions for resumable publication transfers."""
import hashlib
import http.server
import socketserver
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

from scripts.publishing import github_release, storage_api


class _ResumeHandler(http.server.BaseHTTPRequestHandler):
    payload = b''
    drops = 0

    def log_message(self, *args):
        return

    def do_GET(self):
        total = len(self.payload)
        start = 0
        header = self.headers.get('Range')
        if header:
            start = int(header.split('=')[1].split('-')[0])
        remaining = self.payload[start:]
        if type(self).drops > 0:
            type(self).drops -= 1
            self.send_response(200 if start == 0 else 206)
            if start:
                self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, total - 1, total))
            self.send_header('Content-Length', str(total - start))
            self.end_headers()
            self.wfile.write(remaining[:len(remaining) // 2])
            self.wfile.flush()
            self.close_connection = True
            return
        self.send_response(200 if start == 0 else 206)
        if start:
            self.send_header('Content-Range', 'bytes %d-%d/%d' % (start, total - 1, total))
        self.send_header('Content-Length', str(len(remaining)))
        self.end_headers()
        self.wfile.write(remaining)


class PublicVerifyTests(unittest.TestCase):
    def test_public_verify_resumes_after_dropped_connection(self):
        payload = b'routermanager-resume-check' * 4096
        handler = type('Handler', (_ResumeHandler,), {'payload': payload, 'drops': 1})
        server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = 'http://127.0.0.1:%d/asset' % server.server_address[1]
            with mock.patch('modules.network_policy.configured_proxy_channels', return_value=[]):
                github_release._verify_public(url, len(payload), hashlib.sha256(payload).hexdigest())
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        self.assertEqual(handler.drops, 0)

    def test_public_verify_rejects_wrong_digest(self):
        payload = b'x' * 1024
        handler = type('Handler', (_ResumeHandler,), {'payload': payload, 'drops': 0})
        server = socketserver.ThreadingTCPServer(('127.0.0.1', 0), handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            url = 'http://127.0.0.1:%d/asset' % server.server_address[1]
            with mock.patch('modules.network_policy.configured_proxy_channels', return_value=[]):
                with self.assertRaises(ValueError):
                    github_release._verify_public(url, len(payload), '0' * 64)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class _FakeSession:
    def __init__(self):
        self.proxies = {}


class UploadRetryTests(unittest.TestCase):
    def _api(self, failures):
        api = object.__new__(storage_api.StorageAPI)
        api.session = _FakeSession()
        calls = []
        def request(method, suffix='', **kwargs):
            calls.append(suffix)
            if len(calls) <= failures:
                raise storage_api.StorageTransportError('Cloudflare storage API unavailable')
            return b'ok'
        api._request = request
        return api, calls

    def test_immutable_upload_retries_the_same_route(self):
        api, calls = self._api(2)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'asset.bin'
            source.write_bytes(b'payload')
            with mock.patch('modules.network_policy.configured_proxy_channels',
                            return_value=[mock.Mock(proxy_url='http://127.0.0.1:9')]):
                self.assertEqual(api.put(source, 'app-linux-x64-1.0.0_alpha/asset.bin',
                                         'application/zip'), b'ok')
        self.assertEqual(len(calls), 3)

    def test_mutable_channel_is_never_retried_blindly(self):
        api, calls = self._api(1)
        with tempfile.TemporaryDirectory() as temporary:
            source = Path(temporary) / 'manifest.json'
            source.write_bytes(b'{}')
            with mock.patch('modules.network_policy.configured_proxy_channels',
                            return_value=[mock.Mock(proxy_url='http://127.0.0.1:9')]):
                with self.assertRaises(storage_api.StorageTransportError):
                    api.put(source, 'channel/linux-x64-alpha.json', 'application/json')
        self.assertEqual(len(calls), 1)


class _FakeResponse:
    def __init__(self, body):
        self.status_code = 200
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def iter_content(self, size):
        yield self._body


class _FlakySession:
    def __init__(self, failures):
        self.failures = failures
        self.calls = []
        self.proxies = {}

    def request(self, method, url, **kwargs):
        self.calls.append(method)
        if len(self.calls) <= self.failures:
            raise __import__('requests').ConnectionError('dropped')
        return _FakeResponse(b'{"success":true,"result":[]}')


class ReadRetryTests(unittest.TestCase):
    def test_read_only_request_retries_transport_failures(self):
        api = object.__new__(storage_api.StorageAPI)
        api.session = _FlakySession(2)
        api.base = 'https://example.invalid'
        self.assertEqual(api._request('GET'), b'{"success":true,"result":[]}')
        self.assertEqual(api.session.calls, ['GET', 'GET', 'GET'])

    def test_upload_request_is_not_retried_inside_one_request(self):
        api = object.__new__(storage_api.StorageAPI)
        api.session = _FlakySession(1)
        api.base = 'https://example.invalid'
        with self.assertRaises(storage_api.StorageTransportError):
            api._request('PUT')
        self.assertEqual(api.session.calls, ['PUT'])


if __name__ == '__main__':
    unittest.main()
