"""\u5bfc\u51fa\u6700\u8fd1 5 \u5929\u5185\u7684\u9519\u8bef\u4e0e\u5d29\u6e83\u8bca\u65ad\u65e5\u5fd7\u538b\u7f29\u5305\u3002"""
import ctypes
import json
import os
from pathlib import Path
import platform
import sys
import tempfile
import time
import zipfile

RECENT_DIAGNOSTIC_DAYS = 5
MAX_SINGLE_LOG_BYTES = 2 * 1024 * 1024


def _system_memory_snapshot() -> dict:
    """\u91c7\u96c6\u5f53\u524d\u7cfb\u7edf\u7269\u7406\u5185\u5b58\u4e0e\u9875\u9762\u6587\u4ef6\u5feb\u7167\uff0c\u5931\u8d25\u8fd4\u56de\u7a7a\u5b57\u5178\u3002"""
    try:
        if sys.platform == "win32":
            class MEMORYSTATUSEX(ctypes.Structure):
                _fields_ = [
                    ("dwLength", ctypes.c_uint32),
                    ("dwMemoryLoad", ctypes.c_uint32),
                    ("ullTotalPhys", ctypes.c_uint64),
                    ("ullAvailPhys", ctypes.c_uint64),
                    ("ullTotalPageFile", ctypes.c_uint64),
                    ("ullAvailPageFile", ctypes.c_uint64),
                    ("ullTotalVirtual", ctypes.c_uint64),
                    ("ullAvailVirtual", ctypes.c_uint64),
                    ("ullAvailExtendedVirtual", ctypes.c_uint64),
                ]

            stat = MEMORYSTATUSEX()
            stat.dwLength = ctypes.sizeof(MEMORYSTATUSEX)
            if ctypes.windll.kernel32.GlobalMemoryStatusEx(ctypes.byref(stat)):
                mb = 1024 * 1024
                return {
                    "memory_total_mb": round(stat.ullTotalPhys / mb, 1),
                    "memory_available_mb": round(stat.ullAvailPhys / mb, 1),
                    "memory_load_percent": int(stat.dwMemoryLoad),
                    "pagefile_total_mb": round(stat.ullTotalPageFile / mb, 1),
                    "pagefile_available_mb": round(stat.ullAvailPageFile / mb, 1),
                }
        elif os.path.isfile("/proc/meminfo"):
            values = {}
            with open("/proc/meminfo", "r", encoding="utf-8", errors="replace") as stream:
                for line in stream:
                    key, sep, rest = line.partition(":")
                    if not sep:
                        continue
                    parts = rest.strip().split()
                    if parts and parts[0].isdigit():
                        values[key] = int(parts[0])
            result = {}
            for src, dst in (
                ("MemTotal", "memory_total_mb"),
                ("MemAvailable", "memory_available_mb"),
                ("SwapTotal", "swap_total_mb"),
                ("SwapFree", "swap_free_mb"),
            ):
                if src in values:
                    result[dst] = round(values[src] / 1024.0, 1)
            return result
    except Exception:
        return {}
    return {}


def export_crash_diagnostics(
    destination,
    app_version="",
    days=RECENT_DIAGNOSTIC_DAYS,
    store=None,
    cancel=None,
    timeout=60,
):
    """\u5c06\u6700\u8fd1 days \u5929\u5185\u7684\u9519\u8bef\u4e0e\u5d29\u6e83\u65e5\u5fd7\u8131\u654f\u540e\u539f\u5b50\u5bfc\u51fa\u4e3a ZIP\u3002"""
    from modules.error_log_hooks import current_error_logs
    from modules.error_logs import redact_error, regular_file
    from modules.log_history import HistoryMasker
    from modules.log_services import (
        MAX_TOTAL_BYTES,
        Masker,
        log_category_label,
        sanitized_text,
    )
    from modules.release_identity import PACKAGE_DIRECTORY

    deadline = time.monotonic() + timeout

    def check():
        if cancel is not None and cancel.is_set():
            raise InterruptedError("export cancelled")
        if time.monotonic() >= deadline:
            raise TimeoutError("export deadline exceeded")

    check()
    if store is None:
        store = current_error_logs()

    masker = HistoryMasker()
    masker.identities = Masker()
    destination = Path(destination)

    cutoff = store.clock() - days * 86400
    skipped = []
    files = []
    try:
        store.cleanup()
        files = store.files()
    except OSError as exc:
        skipped.append({"file": "error-logs", "reason": sanitized_text(str(exc), masker)})

    attachments = []
    index = []
    used = 0
    crash_count = 0
    error_count = 0

    for path, info in files:
        check()
        if info.st_mtime < cutoff or info.st_size <= 0:
            continue
        if info.st_size > MAX_SINGLE_LOG_BYTES:
            skipped.append({"file": path.name, "reason": "file exceeds single log size limit"})
            continue
        try:
            before = regular_file(path)
            if before is None:
                skipped.append({"file": path.name, "reason": "not a regular file"})
                continue
            with path.open("rb") as stream:
                opened = os.fstat(stream.fileno())
                if (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
                    skipped.append({"file": path.name, "reason": "file replaced during export"})
                    continue
                raw = stream.read(MAX_SINGLE_LOG_BYTES + 1)
            if len(raw) > MAX_SINGLE_LOG_BYTES:
                skipped.append({"file": path.name, "reason": "file exceeds single log size limit"})
                continue
            text = raw.decode("utf-8", errors="replace")
            redacted = sanitized_text(redact_error(text), masker)
            data = redacted.encode("utf-8")
            if used + len(data) > MAX_TOTAL_BYTES:
                skipped.append({"file": path.name, "reason": "total export budget exceeded"})
                continue
            archive_name = f"error-logs/{path.name}"
            attachments.append((archive_name, data))
            index.append({"file": archive_name, "size": len(data)})
            used += len(data)
            if path.name.startswith("crash-"):
                crash_count += 1
            else:
                error_count += 1
        except OSError as exc:
            skipped.append({"file": path.name, "reason": sanitized_text(str(exc), masker)})

    qt_ver = ""
    try:
        from PySide6.QtCore import qVersion
        qt_ver = qVersion()
    except Exception:
        pass

    environment = {
        "version": app_version,
        "system": platform.system(),
        "release": platform.release(),
        "architecture": platform.machine(),
        "python": platform.python_version(),
        "qt": qt_ver,
        "memory": _system_memory_snapshot(),
        "window_days": days,
        "files_included": len(attachments),
        "crash_files_included": crash_count,
        "error_files_included": error_count,
    }
    if getattr(store, "last_error", ""):
        environment["store_last_error"] = sanitized_text(store.last_error, masker)

    info_lines = [
        f"[info] {json.dumps(environment, ensure_ascii=False)}",
    ]
    if not attachments:
        info_lines.append(
            f"[info] \u8fd1 {days} \u5929\u5185\u672a\u53d1\u73b0\u975e\u7a7a\u7684\u9519\u8bef\u6216\u5d29\u6e83\u65e5\u5fd7\u6587\u4ef6\u3002"
        )
    if skipped:
        info_lines.append(f"[warning] skipped={len(skipped)}")
    payload = "\n".join(info_lines).encode("utf-8")

    metadata = json.dumps(
        {
            "days": days,
            "attachments": index,
            "skipped": skipped,
            "crash_files_included": crash_count,
            "error_files_included": error_count,
        },
        ensure_ascii=False,
        indent=2,
    ).encode("utf-8")

    readme = (
        f"{PACKAGE_DIRECTORY} {app_version}\n"
        f"Category: {log_category_label('crash-diagnostics')}\n"
        f"Window: last {days} days\n"
        "Export is always redacted.\n"
    ).encode("utf-8")

    fd, temporary = tempfile.mkstemp(
        prefix=".luxiaoguan-log-", suffix=".part", dir=destination.parent
    )
    os.close(fd)
    try:
        check()
        with zipfile.ZipFile(temporary, "w", zipfile.ZIP_DEFLATED) as archive:
            archive.writestr("information.txt", payload)
            for name, data in attachments:
                check()
                archive.writestr(name, data)
            archive.writestr("diagnostic-index.json", metadata)
            archive.writestr("README.txt", readme)
        check()
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)

    return {
        "zip_path": str(destination),
        "files_included": len(attachments),
        "crash_files_included": crash_count,
        "error_files_included": error_count,
        "skipped": skipped,
        "days": days,
    }
