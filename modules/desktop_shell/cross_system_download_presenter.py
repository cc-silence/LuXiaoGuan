"""Manual cross-system release checks and file-only downloads."""
import hashlib
import os
import tempfile
import time
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QDateTime, Qt, QThread, QThreadPool, Signal, Slot

from modules.app_update_services.checker import UpdateChecker
from modules.config_manager import BASE_DIR
from modules.cracker_update_services.downloader import download_release_asset, remove_partial_download
from modules.app_update_services.sources import package_routes
from modules.cracker_update_services.github_releases import GitHubRelease, ReleaseAsset
from modules.cracker_update_services.registry import user_desktop_dir
from modules.platform_services.update_dispatch import channel_config


SYSTEM_PLATFORMS = {
    "windows": "win-x64",
    "linux-mint": "linux_mint-x64",
    "linux-debian": "linux_debian-x64",
}


def _package_digest(path, cancelled, deadline=None):
    hasher = hashlib.sha256()
    with path.open("rb") as stream:
        while True:
            if cancelled.is_set() or (deadline is not None and time.monotonic() >= deadline):
                raise InterruptedError("下载已取消")
            chunk = stream.read(1024 * 1024)
            if not chunk:
                return hasher.hexdigest()
            hasher.update(chunk)


class _ExistingPackage(QObject):
    verified = Signal(str, object, str)

    def __init__(self, system, name, release):
        super().__init__()
        self.system, self.name, self.release = system, name, release
        self.cancelled = threading.Event()

    def run(self):
        # A local copy is optional. Never trust a filename alone or block the UI.
        deadline = time.monotonic() + 60
        try:
            path = user_desktop_dir() / self.name
            if self.cancelled.is_set() or not path.is_file() or path.stat().st_size != self.release.size:
                return
            if _package_digest(path, self.cancelled, deadline) == self.release.sha256:
                self.verified.emit(self.system, self, str(path))
        except OSError:
            # Missing, unreadable or interrupted: leave the download available.
            return


class _PackageDownload(QThread):
    progress = Signal(str, int, int)
    finishedPath = Signal(str, str)

    def __init__(self, system, release, destination, parent=None):
        super().__init__(parent)
        self.system = system
        self.release = release
        self.destination = Path(destination)
        self.cancel_event = threading.Event()
        self.pause_requested = False
        self.cancel_requested = False
        self.resume_requested = False

    def run(self):
        temp = None
        try:
            self.destination.parent.mkdir(parents=True, exist_ok=True)
            fd, temp = tempfile.mkstemp(prefix=".routermanager-download-", suffix=".part",
                                        dir=self.destination.parent)
            os.close(fd)
            Path(temp).unlink()
            download_release_asset(
                self.release.url, temp, app_key="cross-system-" + self.system,
                tag=self.release.version, expected_size=self.release.size,
                progress_cb=lambda done, total: self.progress.emit(self.system, done, total),
                cancel_event=self.cancel_event,
                channels=[route.channel for route in package_routes(self.release.url)],
            )
            digest = _package_digest(Path(temp), self.cancel_event)
            if digest != self.release.sha256:
                raise ValueError("安装包 SHA256 校验失败，已停止保存文件。")
            if self.cancel_event.is_set():
                raise InterruptedError("下载已取消")
            os.replace(temp, self.destination)
            temp = None
            self.finishedPath.emit(self.system, str(self.destination))
        except Exception as exc:
            self.finishedPath.emit(self.system, "ERROR:" + (str(exc) or type(exc).__name__))
        finally:
            if temp and os.path.exists(temp):
                os.unlink(temp)


class CrossSystemDownloadPresenter(QObject):
    """Own one explicitly targeted signed checker for each other system."""
    changed = Signal()
    activityChanged = Signal()

    def __init__(self, current_system, parent=None):
        super().__init__(parent)
        self.current_system = current_system
        self.systems = [name for name in SYSTEM_PLATFORMS if name != current_system]
        self.items = {}
        self.workers = {}
        self._probes = {}
        # Linux checkers start without a testing code (the constructor must
        # not block on credential storage); load it the same way the online
        # update page does, or cross-system checks only ever see stable.
        from .app_update_access import UpdateAccess
        self._access = UpdateAccess(self)
        self._access.activityChanged.connect(self.activityChanged)
        self._pending_checks = []
        self._access_loading = False
        for system in self.systems:
            checker = UpdateChecker("0.0.0", channel_config(BASE_DIR), self,
                                    target_platform=SYSTEM_PLATFORMS[system])
            checker.completed.connect(lambda release, manual, key=system: self._checked(key, release))
            checker.failed.connect(lambda message, manual, key=system: self._failed(key, message))
            checker.activityChanged.connect(self.activityChanged)
            self.items[system] = {"checker": checker, "state": "idle", "release": None,
                                  "error": "", "checked": "", "progress": (0, 0), "path": "",
                                  "speed": 0.0, "speed_at": 0.0, "speed_done": 0,
                                  "releases": [], "latest": None, "last_checked": "",
                                  "download_completed": 0, "download_total": 0,
                                  "download_speed_bps": 0.0, "downloaded_path": "",
                                  "download_destination": ""}

    def check(self, system):
        item = self.items[system]
        if item["state"] in {"checking", "downloading", "cancelling"}:
            return
        self._stop_probe(system)
        item["state"] = "checking"
        item["release"] = None
        item["latest"] = None
        item["releases"] = []
        item["error"] = ""
        self.changed.emit()
        self.activityChanged.emit()
        if self.current_system == "windows" or self._access.controller is None:
            item["checker"].check(manual=True)
            return
        # Reload on each manual check so a code saved on the online update
        # page after this presenter was created is picked up.
        self._pending_checks.append(system)
        if not self._access_loading:
            self._access_loading = True
            try:
                self._access.load(self._access_loaded)
            except (OSError, ValueError) as exc:
                self._access_loaded(exc)

    def _access_loaded(self, error):
        self._access_loading = False
        pending, self._pending_checks = self._pending_checks, []
        if error is not None:
            for system in pending:
                self._failed(system, str(error))
            self.activityChanged.emit()
            return
        for item in self.items.values():
            item["checker"].test_code = self._access.code
        for system in pending:
            if self.items[system]["state"] == "checking":
                self.items[system]["checker"].check(manual=True)

    def check_one(self, system, manual=True):
        self.check(system)

    def is_checking(self, system=None):
        if system is not None:
            return self.items[system]["state"] == "checking"
        return any(item["state"] == "checking" for item in self.items.values())

    def _checked(self, system, release):
        item = self.items[system]
        self._stop_probe(system)
        if release is not None:
            target = SYSTEM_PLATFORMS[system]
            if release.platform != ("linux-x64" if target.startswith("linux_") else target):
                self._failed(system, "发布平台与所选系统不一致，已拒绝该通道数据。")
                return
            if target.startswith("linux_") and (release.variant or "linux_debian") != target[:-4]:
                self._failed(system, "Linux 发行版与所选系统不一致，已拒绝该通道数据。")
                return
        stamp = QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss")
        item.update(release=release, state="ready" if release else "empty", error="",
                    checked=stamp, last_checked=stamp, downloaded_path="", path="")
        if release is None:
            item.update(latest=None, releases=[])
        else:
            prefix = "linux-mint-" if system == "linux-mint" else (
                "linux-debian-" if system == "linux-debian" else "")
            tag = prefix + "v" + release.version if prefix else "v" + release.version
            name = (system + "-" if system != "windows" else "") + "LuXiaoGuan_v" + release.version + ".zip"
            asset = ReleaseAsset(name, release.url, release.size)
            latest = GitHubRelease(tag, tag, release.published_at, release.notes,
                                   release.url, False, (asset,))
            item.update(latest=latest, releases=[latest])
            probe = self._probes[system] = _ExistingPackage(system, name, release)
            probe.verified.connect(self._restore, Qt.QueuedConnection)
            QThreadPool.globalInstance().start(probe.run)
        self.changed.emit()
        self.activityChanged.emit()

    def _stop_probe(self, system):
        probe = self._probes.pop(system, None)
        if probe is not None:
            probe.cancelled.set()

    @Slot(str, object, str)
    def _restore(self, system, probe, path):
        item = self.items[system]
        if self._probes.get(system) is probe and item["state"] == "ready":
            self._stop_probe(system)
            item.update(download_completed=probe.release.size, download_total=probe.release.size)
            self._downloaded(system, path)

    def _failed(self, system, message):
        self.items[system].update(state="error", error=message, release=None)
        self.changed.emit()

    def download(self, system, destination):
        item = self.items[system]
        release = item["release"]
        if release is None or system in self.workers:
            return
        worker = _PackageDownload(system, release, destination, self)
        self._start_download(system, worker, destination)

    def _start_download(self, system, worker, destination):
        item = self.items[system]
        self._stop_probe(system)
        worker.progress.connect(lambda key, done, total: self._progress(key, done, total), Qt.QueuedConnection)
        worker.finishedPath.connect(self._downloaded, Qt.QueuedConnection)
        worker.finished.connect(lambda key=system: self._worker_stopped(key), Qt.QueuedConnection)
        self.workers[system] = worker
        item.update(state="downloading", download_destination=str(destination),
                    speed=0.0, speed_at=time.monotonic(), speed_done=item.get("download_completed", 0),
                    download_speed_bps=0.0)
        worker.start()
        self.changed.emit()
        self.activityChanged.emit()

    def pause_download(self, system):
        worker = self.workers.get(system)
        item = self.items[system]
        if worker is None or item["state"] != "downloading":
            return
        worker.pause_requested = True
        worker.cancel_event.set()
        item["state"] = "paused"
        item["download_speed_bps"] = 0.0
        self.changed.emit()
        self.activityChanged.emit()

    def resume_download(self, system):
        item = self.items[system]
        if item["state"] != "paused" or not item.get("download_destination"):
            return
        worker = self.workers.get(system)
        if worker is not None:
            worker.resume_requested = True
            return
        self._resume(system)

    def _resume(self, system):
        item = self.items[system]
        release = item.get("release")
        destination = item.get("download_destination")
        if release is None or not destination:
            return
        worker = _PackageDownload(system, release, destination, self)
        self._start_download(system, worker, destination)

    def cancel_download(self, system):
        item = self.items[system]
        worker = self.workers.get(system)
        if worker is not None:
            worker.cancel_requested = True
            worker.pause_requested = False
            worker.resume_requested = False
            worker.cancel_event.set()
            item["state"] = "cancelling"
            self.changed.emit()
            return
        self._reset_cancelled(system)

    def _reset_cancelled(self, system):
        item = self.items[system]
        remove_partial_download("cross-system-" + system)
        item.update(state="ready" if item.get("release") else "idle", error="",
                    download_completed=0, download_total=0, download_speed_bps=0.0,
                    download_destination="", downloaded_path="", path="", progress=(0, 0),
                    speed=0.0)
        self.changed.emit()
        self.activityChanged.emit()

    def start_download(self, system, asset, destination, tag=""):
        self.download(system, destination)

    def _progress(self, system, done, total):
        item = self.items[system]
        if item["state"] != "downloading":
            return
        now = time.monotonic()
        elapsed = now - item["speed_at"]
        if elapsed >= 0.25:
            item["speed"] = max(0.0, (done - item["speed_done"]) / elapsed)
            item["speed_at"], item["speed_done"] = now, done
        item["progress"] = (done, total)
        item.update(download_completed=done, download_total=total,
                    download_speed_bps=item["speed"])
        self.changed.emit()
        self.activityChanged.emit()

    def _downloaded(self, system, result):
        worker = self.workers.get(system)
        item = self.items[system]
        if worker is not None and (worker.cancel_requested or worker.pause_requested):
            return
        if result.startswith("ERROR:"):
            item.update(state="error", error=result[6:])
        else:
            item.update(state="downloaded", path=result, downloaded_path=result,
                        download_completed=item.get("download_total", 0))
        self.changed.emit()
        self.activityChanged.emit()

    def _worker_stopped(self, system):
        worker = self.workers.get(system)
        if worker is None:
            return
        self.workers.pop(system, None)
        item = self.items[system]
        if worker.cancel_requested:
            self._reset_cancelled(system)
            return
        elif worker.pause_requested:
            item["state"] = "paused"
            if worker.resume_requested:
                self._resume(system)
            else:
                self.changed.emit()
        self.activityChanged.emit()

    def close(self):
        self._pending_checks = []
        self._access.stop()
        for system in list(self._probes):
            self._stop_probe(system)
        for item in self.items.values():
            item["checker"].cancel()
        for worker in self.workers.values():
            worker.cancel_event.set()

    stop = close

    @property
    def active(self):
        return (bool(self.workers) or self._access.active or bool(self._pending_checks)
                or any(item["checker"].active for item in self.items.values()))
