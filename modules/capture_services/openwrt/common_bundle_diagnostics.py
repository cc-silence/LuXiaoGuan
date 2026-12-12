"""Task-local, bounded evidence for PC-side offline bundle routes."""
from contextlib import contextmanager
from contextvars import ContextVar
from collections import deque
from datetime import datetime, timezone
from functools import wraps
from inspect import signature
import json
import re
from threading import Lock
from uuid import uuid4
import time

from modules.platform_services.network_diagnostics import failure_fields, REASONS
from .package_download_diagnostics import endpoint

_sink = ContextVar("common_bundle_diagnostic_sink", default=None)
_ROUTES = frozenset({"http_proxy", "socks_proxy", "system_proxy", "direct"})
_kind = ContextVar("common_bundle_diagnostic_kind", default="common")
MAX_RECORDS = 128
_rows = deque(maxlen=MAX_RECORDS)
_lock = Lock()


def snapshot():
    """Return independent copies; common/capture share one finite budget."""
    with _lock:
        return [dict(row) for row in _rows]


def sanitized_download_evidence(rows, masker=None):
    """Revalidate exported rows and apply the exporter's identity masking."""
    from modules.log_services import sanitized_text
    if masker is None:
        from modules.display_privacy import masker_for
        masker = masker_for([])
    result = []
    if not isinstance(rows, (list, tuple)):
        return result
    labels = {"kind": {"common", "capture"}, "resource": {"manifest", "archive"},
              "route": _ROUTES | {"unknown"},
              "stage": {"proxy_prepare", "connect_headers", "read_body"},
              "status": {"started", "failed", "success", "cancelled"},
              "connection_reason": REASONS}
    for item in rows[-MAX_RECORDS:]:
        if not isinstance(item, dict):
            continue
        row = {key: value for key, allowed in labels.items()
               if isinstance(value := item.get(key), str) and value in allowed}
        target = item.get("target")
        if isinstance(target, str):
            row["target"] = sanitized_text(endpoint(target)[:300], masker)
        for key in ("elapsed_ms", "downloaded_bytes", "http_status", "errno", "winerror"):
            value = item.get(key)
            lower, upper = (-(2**31), 2**32) if key in {"errno", "winerror"} else (0, 2**63)
            if key == "http_status":
                lower, upper = 100, 600
            if type(value) is int and lower <= value < upper:
                row[key] = value
            elif value is None and key == "http_status" and key in item:
                row[key] = None
        name = item.get("exception_type")
        if isinstance(name, str) and re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", name):
            row["exception_type"] = name
        attempt_id = item.get("attempt_id")
        if isinstance(attempt_id, str) and re.fullmatch(r"[a-f0-9]{32}", attempt_id):
            row["attempt_id"] = attempt_id
        timestamp = item.get("timestamp")
        if isinstance(timestamp, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\.\d{6}\+00:00", timestamp):
            row["timestamp"] = timestamp
        result.append(row)
    return result


@contextmanager
def observing(sink):
    token = _sink.set(sink)
    try:
        yield
    finally:
        _sink.reset(token)


def diagnosed(operation):
    """Install the existing worker message callback only for this operation."""
    parameters = signature(operation)
    @wraps(operation)
    def run(cancel, progress, stage, *args, **kwargs):
        kind = parameters.bind_partial(cancel, progress, stage, *args, **kwargs).arguments.get("kind", "common")
        token = _kind.set(kind if kind in {"common", "capture"} else "common")
        try:
            with observing(stage):
                return operation(cancel, progress, stage, *args, **kwargs)
        finally:
            _kind.reset(token)
    return run


class RouteAttempt:
    """Two small records per route, no retained body, URL or exception text."""
    def __init__(self, channel, resource):
        self.sink = _sink.get()
        name = getattr(channel, "name", "")
        self.row = dict(attempt_id=uuid4().hex, kind=_kind.get(), resource=resource, route=name if name in _ROUTES else "unknown",
                        target=endpoint(channel.url)[:300], stage="proxy_prepare",
                        http_status=None, downloaded_bytes=0)
        self.started = time.monotonic()
        self.status = "failed"
        self.offset = 0

    def emit(self, status, error=None):
        row = dict(self.row, status=status,
                   timestamp=datetime.now(timezone.utc).isoformat(timespec="microseconds"),
                   elapsed_ms=max(0, int((time.monotonic() - self.started) * 1000)))
        if error is not None:
            name = type(error).__name__
            row["exception_type"] = name if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,79}", name) else "Exception"
            row.update({key: value for key, value in failure_fields(error).items()
                        if key == "connection_reason" or
                        (type(value) is int and -(2**31) <= value < 2**32)})
        with _lock:
            _rows.append(row)
        if self.sink is None:
            return
        try:
            self.sink("offline_bundle_download " + json.dumps(row, ensure_ascii=True), "diagnostic")
        except Exception:
            pass  # Evidence delivery cannot replace the transfer's result/error.

    def progress(self, completed):
        self.row["downloaded_bytes"] += max(0, completed - self.offset)
        self.offset = completed
