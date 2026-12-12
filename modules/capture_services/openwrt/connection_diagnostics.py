"""Bounded SSH lifecycle observations, without commands, peers or raw errors.

Keepalive records describe configuration only, never proof of a peer reply.
Reading saved_exception deliberately avoids Paramiko's destructive get_exception.
"""
from collections import deque
from datetime import datetime, timezone
from math import isfinite
from threading import RLock
import re

from modules.capture_services.capture_logging import LOGGER

MAX_CONNECTION_EVENTS = 64
ENUMS = {
    "event": {"connected", "adopted", "keepalive", "transport_ended", "invalidate",
              "close", "operation_failed", "exit_status_missing"},
    "reason": {"transport_ended", "explicit_invalidate", "channel_open_failure",
               "explicit_close", "connection_adopted", "authenticated", "missing_exit_status"},
    "kind": {"command", "sftp", "terminal", "control", "diagnostic", "capture", "liveness"},
    "stage": {"channel_open", "pty_request", "exec_request", "sftp_subsystem",
              "sftp_negotiation", "execute", "read_channel", "result", "script_input"},
    "liveness": {"not_checked", "responsive", "unconfirmed"},
    "keepalive_status": {"configured", "failed", "unknown", "inherited"},
    "transport_exception_state": {"present", "not_recorded", "unavailable"},
}
EXCEPTIONS = frozenset({"Exception", "OSError", "TimeoutError", "ConnectionError",
    "ConnectionResetError", "ConnectionAbortedError", "ConnectionRefusedError",
    "BrokenPipeError", "EOFError", "SSHException", "ChannelException", "SshChannelTimeout",
    "ChannelOpenCancelled", "InterruptedError", "RuntimeError", "ValueError", "gaierror",
    "AuthenticationException", "IncompatiblePeer", "MessageOrderError"})
BOOLS = {"transport_active", "current_connection", "invalidated", "isolate_failure"}
NUMBERS = {"id", "connection_id", "elapsed_seconds", "keepalive_seconds", "exit_code"}
ERROR_NUMBERS = {"errno", "winerror", "transport_errno", "transport_winerror"}


def safe_connection_event(row):
    if not isinstance(row, dict):
        raise ValueError("invalid SSH connection diagnostic record")
    result = {key: value for key, value in row.items()
              if key in ENUMS and isinstance(value, str) and value in ENUMS[key]}
    result.update({key: value for key, value in row.items() if key in BOOLS and type(value) is bool})
    for key in NUMBERS | ERROR_NUMBERS:
        value = row.get(key)
        limit = 65535 if key in ERROR_NUMBERS else 10**10
        if type(value) in (int, float) and isfinite(value) and abs(value) <= limit:
            if key not in ERROR_NUMBERS or type(value) is int:
                result[key] = value
    for key in ("exception_type", "transport_exception_type"):
        value = row.get(key)
        if isinstance(value, str) and value in EXCEPTIONS:
            result[key] = value
    timestamp = row.get("timestamp")
    if isinstance(timestamp, str) and re.fullmatch(r"[0-9T:+.Z-]{1,40}", timestamp):
        result["timestamp"] = timestamp
    return result


def sanitized_connection_events(rows):
    """Validate a bounded export again, even when supplied by an external caller."""
    if not isinstance(rows, list) or len(rows) > MAX_CONNECTION_EVENTS:
        raise ValueError("SSH connection diagnostic record limit exceeded")
    return [safe_connection_event(row) for row in rows]


def _error_fields(error, prefix=""):
    if not isinstance(error, BaseException):
        return {}
    name = type(error).__name__
    fields = {prefix + "exception_type": name if name in EXCEPTIONS else "Exception"}
    for key in ("errno", "winerror"):
        value = getattr(error, key, None)
        if type(value) is int and abs(value) <= 65535:
            fields[prefix + key] = value
    return fields


def _transport_fields(transport):
    # Access only stored attributes; never consume the pending exception or
    # issue a network request. Some alternative/test transports lack __dict__.
    attributes = getattr(transport, "__dict__", {})
    active = attributes.get("active")
    fields = {"transport_exception_state": "unavailable"}
    if type(active) is bool:
        fields["transport_active"] = active
    if "saved_exception" in attributes:
        error = attributes["saved_exception"]
        fields["transport_exception_state"] = "present" if isinstance(error, BaseException) else "not_recorded"
        fields.update(_error_fields(error, "transport_"))
    return fields


class ConnectionDiagnostics:
    """Device-scoped observations; old-device watchers cannot pollute new history."""
    def __init__(self):
        self._lock = RLock()
        self._identity = None
        self._epoch = 0
        self._sequence = 0
        self._connection_id = 0
        self._keepalive = {"keepalive_status": "unknown"}
        self._rows = deque(maxlen=MAX_CONNECTION_EVENTS)

    def bind(self, identity):
        with self._lock:
            if identity != self._identity:
                self._identity = identity
                self._epoch += 1
                self._rows.clear()
                self._keepalive = {"keepalive_status": "unknown"}

    def context(self):
        with self._lock:
            return dict(expected_epoch=self._epoch, connection_id=self._connection_id, **self._keepalive)

    def established(self, *, adopted=False):
        with self._lock:
            self._connection_id += 1
            self._keepalive = {"keepalive_status": "inherited" if adopted else "unknown"}
            return self.record("adopted" if adopted else "connected",
                               reason="connection_adopted" if adopted else "authenticated")

    def keepalive(self, seconds, error=None):
        with self._lock:
            self._keepalive = dict(keepalive_status="failed" if error is not None else "configured",
                                   keepalive_seconds=seconds)
            return self.record("keepalive", error=error)

    def record(self, event, *, transport=None, error=None, expected_epoch=None, **fields):
        with self._lock:
            if expected_epoch is not None and expected_epoch != self._epoch:
                return None
            self._sequence += 1
            row = dict(self._keepalive, connection_id=self._connection_id,
                       liveness="not_checked", **_transport_fields(transport))
            row.update(fields)
            row.update(_error_fields(error))
            row.update(id=self._sequence, event=event, timestamp=datetime.now(timezone.utc).isoformat())
            safe = safe_connection_event(row)
            self._rows.append(safe)
        LOGGER.info("SSH connection diagnostic %s", safe)
        return dict(safe)

    def snapshot(self):
        with self._lock:
            return sanitized_connection_events(list(self._rows))
