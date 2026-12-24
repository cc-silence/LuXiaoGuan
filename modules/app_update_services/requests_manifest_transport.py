"""Requests fallback for Linux hosts whose bundled Qt TLS cannot load.

PySide6 6.3.2's OpenSSL plugin is built for OpenSSL 1.x, while Linux Mint
21/22 uses OpenSSL 3. The update UI still lives in Qt, but manifest I/O can
use the existing requests transport so certificate verification and proxy
policy remain enabled.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass

import requests
from PySide6.QtCore import QObject, Signal
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest

from modules.http_socks_bridge import ProxyBridgePool
from .ca_trust import session_trust
from .network_errors import request_failure_reason


@dataclass
class RequestsReply:
    """Small QNetworkReply-shaped value consumed by UpdateChecker."""

    status: int | None
    headers: dict[bytes, bytes]
    payload: bytes
    error_code: int = QNetworkReply.NoError
    error_text: str = ""

    _requests_reply = True

    def attribute(self, attribute):
        if attribute == QNetworkRequest.HttpStatusCodeAttribute:
            return self.status
        return None

    def error(self):
        return self.error_code

    def errorString(self):
        return self.error_text

    def rawHeader(self, name):
        return self.headers.get(bytes(name), b"")

    def bytesAvailable(self):
        return len(self.payload)

    def readAll(self):
        payload, self.payload = self.payload, b""
        return payload

    def abort(self):
        self.payload = b""

    def deleteLater(self):
        pass


def _error_code(exc):
    reason = request_failure_reason(exc)
    from PySide6.QtNetwork import QNetworkReply as Reply
    return {
        "tls": Reply.SslHandshakeFailedError,
        "timeout": Reply.TimeoutError,
        "dns": Reply.HostNotFoundError,
        "proxy": Reply.ProxyConnectionRefusedError,
    }.get(reason, Reply.UnknownNetworkError)


class RequestsManifestTransport(QObject):
    """One cancellable manifest request executed away from the Qt GUI thread."""

    finished = Signal(object)

    def __init__(self, *, url, proxy_url, headers, limit, timeout, parent=None):
        super().__init__(parent)
        self.url = url
        self.proxy_url = proxy_url or ""
        self.headers = dict(headers)
        self.limit = int(limit)
        self.timeout = float(timeout)
        self._cancel = threading.Event()
        self._thread = None

    def start(self):
        if self._thread is not None:
            raise RuntimeError("Manifest transport already started")
        self._thread = threading.Thread(target=self._run, daemon=True,
                                        name="RouterManagerUpdateManifest")
        self._thread.start()

    def cancel(self):
        self._cancel.set()

    def _run(self):
        if self._cancel.is_set():
            return
        try:
            with requests.Session() as session, session_trust(session), ProxyBridgePool() as bridges:
                session.trust_env = False
                proxy = bridges.http_proxy(self.proxy_url)
                proxies = {"http": proxy, "https": proxy} if proxy else {}
                response = session.get(
                    self.url,
                    headers=self.headers,
                    proxies=proxies,
                    timeout=(5, self.timeout),
                    stream=True,
                    allow_redirects=False,
                )
                with response:
                    payload = bytearray()
                    for chunk in response.iter_content(64 * 1024):
                        if self._cancel.is_set():
                            return
                        if chunk:
                            payload.extend(chunk)
                            if len(payload) > self.limit:
                                break
                    headers = {
                        str(key).encode("latin-1"): str(value).encode("latin-1")
                        for key, value in response.headers.items()
                    }
                    reply = RequestsReply(response.status_code, headers, bytes(payload))
        except InterruptedError:
            return
        except requests.RequestException as exc:
            if self._cancel.is_set():
                return
            reply = RequestsReply(
                None, {}, b"", _error_code(exc), type(exc).__name__,
            )
        except (OSError, ValueError, RuntimeError) as exc:
            if self._cancel.is_set():
                return
            reply = RequestsReply(
                None, {}, b"", QNetworkReply.UnknownNetworkError,
                type(exc).__name__,
            )
        if not self._cancel.is_set():
            self.finished.emit(reply)
