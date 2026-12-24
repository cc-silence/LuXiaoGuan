"""Runtime presenter for GitHub cracker tool update checks, notifications, and downloads."""
from concurrent.futures import ThreadPoolExecutor
import threading
import time
from PySide6.QtCore import QDateTime, QEvent, QObject, QThread, Qt, Signal
from PySide6.QtWidgets import QApplication

from modules.cracker_update_services import (
    CRACKER_APPS,
    cleanup_stale_partial_download,
    download_release_asset,
    fetch_github_releases,
    filter_releases_by_platform,
    get_cracker_app,
    load_notified_tags,
    mark_tags_notified,
    normalize_release_platform,
    release_platform,
)


class _CheckWorker(QThread):
    completed = Signal(object, bool)

    def __init__(self, specs, manual: bool, parent=None):
        super().__init__(parent)
        self._specs = list(specs)
        self._manual = bool(manual)
        self.cancel_event = threading.Event()

    def run(self):
        results = {}

        def fetch_one(spec):
            try:
                releases = fetch_github_releases(spec, cancel_event=self.cancel_event)
                return spec.key, ("ok", releases)
            except Exception as exc:
                return spec.key, ("error", str(exc) or type(exc).__name__)

        with ThreadPoolExecutor(max_workers=max(1, min(2, len(self._specs)))) as pool:
            for key, outcome in pool.map(fetch_one, self._specs):
                results[key] = outcome
        self.completed.emit(results, self._manual)


class _DownloadWorker(QThread):
    progress = Signal(str, int, int)
    succeeded = Signal(str, str)
    failed = Signal(str, str)

    def __init__(
        self,
        app_key: str,
        url: str,
        destination: str,
        tag: str = "",
        expected_size: int = 0,
        parent=None,
    ):
        super().__init__(parent)
        self.app_key = app_key
        self.url = url
        self.destination = destination
        self.tag = tag
        self.expected_size = int(expected_size or 0)
        self.cancel_event = threading.Event()
        self.pause_requested = False
        self.cancel_requested = False

    def run(self):
        try:
            saved = download_release_asset(
                self.url,
                self.destination,
                app_key=self.app_key,
                tag=self.tag,
                expected_size=self.expected_size,
                cancel_event=self.cancel_event,
                progress_cb=lambda done, total: self.progress.emit(self.app_key, int(done), int(total)),
            )
            self.succeeded.emit(self.app_key, str(saved))
        except Exception as exc:
            self.failed.emit(self.app_key, str(exc) or type(exc).__name__)


class CrackerUpdatePresenter(QObject):
    """Owns background GitHub checks, one-time release notifications, and asset downloads."""

    stateChanged = Signal()
    activityChanged = Signal()

    def __init__(self, runtime):
        super().__init__(runtime)
        self.runtime = runtime
        self._automatic_started = False
        self._check_worker = None
        self._download_workers: dict[str, _DownloadWorker] = {}
        self.dialog = None
        self.items = {
            spec.key: {
                "spec": spec,
                "state": "idle",
                "releases": [],
                "latest": None,
                "error": "",
                "last_checked": "",
                "download_completed": 0,
                "download_total": 0,
                "download_speed_bps": 0.0,
                "_speed_last_time": 0.0,
                "_speed_last_bytes": 0,
                "downloaded_path": "",
                "download_task": None,
            }
            for spec in CRACKER_APPS
        }
        app = QApplication.instance()
        if app is not None:
            app.installEventFilter(self)

    def eventFilter(self, watched, event):
        if event.type() == QEvent.WindowActivate and watched is self.runtime.main_window:
            self._present_if_visible()
        return False

    @property
    def active(self) -> bool:
        return self._check_worker is not None or bool(self._download_workers)

    def is_checking(self, app_key: str | None = None) -> bool:
        if app_key is None:
            return self._check_worker is not None
        return self.items.get(app_key, {}).get("state") == "checking"

    def window_ready(self):
        """Run automatic startup check once when network download is permitted."""
        if self.runtime._exiting or self._automatic_started:
            return
        from modules.feature_policy import CAPABILITY_NETWORK_DOWNLOAD, FeaturePolicy

        if not FeaturePolicy.from_config(self.runtime.config).allows(CAPABILITY_NETWORK_DOWNLOAD):
            return
        self._automatic_started = True
        self.check_all(manual=False)

    def check_all(self, manual: bool = True):
        self._start_check(list(CRACKER_APPS), manual=manual)

    def check_one(self, app_key: str, manual: bool = True):
        spec = get_cracker_app(app_key)
        if spec is not None:
            self._start_check([spec], manual=manual)

    def _start_check(self, specs, manual: bool):
        if self.runtime._exiting or self._check_worker is not None or not specs:
            return
        for spec in specs:
            item = self.items[spec.key]
            item["state"] = "checking"
            item["error"] = ""
        worker = _CheckWorker(specs, manual=manual, parent=self)
        self._check_worker = worker
        worker.completed.connect(self._on_check_completed, Qt.QueuedConnection)
        worker.finished.connect(self._on_check_finished, Qt.QueuedConnection)
        self.activityChanged.emit()
        self.stateChanged.emit()
        worker.start()

    def _on_check_completed(self, results: dict, manual: bool):
        stamp = QDateTime.currentDateTime().toString("yyyy-MM-dd HH:mm:ss")
        for key, (status, payload) in results.items():
            item = self.items.get(key)
            if item is None:
                continue
            if status == "ok":
                item["releases"] = payload
                item["latest"] = payload[0] if payload else None
                item["error"] = ""
                item["last_checked"] = stamp
                item["state"] = "ready" if item["latest"] is not None else "empty"
                # The global latest may belong to another platform. Defer stale
                # cleanup until the downloader has the selected asset's tag/URL.
            else:
                item["error"] = str(payload)
                item["state"] = "error"
        self.stateChanged.emit()
        if not self.runtime._exiting:
            self._present_if_visible()

    def _on_check_finished(self):
        worker, self._check_worker = self._check_worker, None
        if worker is not None:
            worker.wait()
            worker.deleteLater()
        self.activityChanged.emit()
        self.stateChanged.emit()

    def _pending_notifications(self):
        notified = load_notified_tags()
        pending = []
        for spec in CRACKER_APPS:
            releases = self.items[spec.key].get("releases") or []
            if not releases:
                latest = self.items[spec.key].get("latest")
                releases = [latest] if latest is not None else []
            for platform in ("windows", "linux-mint", "linux-debian"):
                plat_releases = filter_releases_by_platform(releases, platform)
                if not plat_releases:
                    continue
                rel = plat_releases[0]
                if not rel.tag:
                    continue
                notify_key = f"{spec.key}:{platform}"
                prefix = f"{spec.key}:"
                already = any(
                    saved_tag == rel.tag and (
                        (saved_key == spec.key and platform == "windows")
                        or (
                            saved_key.startswith(prefix)
                            and normalize_release_platform(saved_key[len(prefix):]) == platform
                        )
                    )
                    for saved_key, saved_tag in notified.items()
                )
                if not already:
                    pending.append((spec, rel, notify_key))
        return pending

    def _present_if_visible(self):
        owner = self.runtime.main_window
        if (
            owner is None
            or self.runtime._exiting
            or self.dialog is not None
            or QApplication.activeModalWidget() is not None
        ):
            return
        pending = self._pending_notifications()
        if not pending:
            return

        mark_tags_notified({notify_key: rel.tag for _, rel, notify_key in pending})

        from PySide6.QtWidgets import QLabel, QTextEdit
        from modules.common_widgets.common_dialogs import apply_common_dialog_theme
        from modules.common_widgets.frameless_dialog import FramelessDialog
        from modules.settings_pages.settings_widgets import create_settings_button

        dialog = FramelessDialog("\u53d1\u73b0\u8dd1\u5305\u8f6f\u4ef6\u65b0\u7248\u672c", owner, inherit_parent_stylesheet=False)
        apply_common_dialog_theme(dialog, owner)
        dialog.set_scaled_size((520, 340), (660, 460))

        summary = "  |  ".join(f"{spec.display_name}: {rel.tag}" for spec, rel, _ in pending)
        label = QLabel(summary, dialog)
        label.setTextFormat(Qt.PlainText)
        label.setWordWrap(True)
        dialog.content_layout.addWidget(label)

        notes_blocks = []
        for spec, rel, _ in pending:
            date_part = rel.published_at[:10] if rel.published_at else "\u672a\u77e5\u65e5\u671f"
            body = rel.body or "\u6b64\u7248\u672c\u672a\u63d0\u4f9b\u66f4\u65b0\u8bf4\u660e\u3002"
            notes_blocks.append(f"【{spec.display_name} {rel.tag} ({date_part})】\n{body}")
        notes = QTextEdit(dialog)
        notes.setObjectName("settingsMessageText")
        notes.setReadOnly(True)
        notes.setPlainText("\n\n".join(notes_blocks))
        dialog.content_layout.addWidget(notes, 1)

        view_btn = create_settings_button("\u524d\u5f80\u67e5\u770b", dialog, "primary")
        view_btn.clicked.connect(lambda: self._open_cracker_page(dialog, pending))
        later_btn = create_settings_button("\u7a0d\u540e\u518d\u8bf4", dialog, "secondary")
        later_btn.clicked.connect(dialog.reject)
        dialog.button_layout.addWidget(view_btn)
        dialog.button_layout.addWidget(later_btn)

        self.dialog = dialog
        dialog.setAttribute(Qt.WA_DeleteOnClose)
        dialog.finished.connect(self._dialog_closed)
        dialog.open()

    def _dialog_closed(self, _result):
        self.dialog = None

    def _open_cracker_page(self, dialog, pending=()):
        for spec, rel, _ in pending:
            item = self.items.get(spec.key)
            if item is not None:
                item["preferred_platform"] = release_platform(rel)
        dialog.accept()
        self.stateChanged.emit()
        window = self.runtime.main_window
        if window is not None and hasattr(window, "openSettingsWindow"):
            window.openSettingsWindow(cracker_update=True)

    def start_download(self, app_key: str, asset_or_url, destination: str, tag: str = "") -> bool:
        if self.runtime._exiting or app_key in self._download_workers or app_key not in self.items:
            return False
        url = asset_or_url.url if hasattr(asset_or_url, "url") else str(asset_or_url)
        expected_size = int(getattr(asset_or_url, "size", 0) or 0)
        item = self.items[app_key]
        if not tag:
            # Match the requested URL, not the global latest from another platform.
            releases = item.get("releases") or []
            latest = item.get("latest")
            if latest is not None and latest not in releases:
                releases = [*releases, latest]
            tag = next((
                rel.tag for rel in releases
                if any(asset.url == url for asset in rel.assets) or rel.zipball_url == url
            ), "")
        resuming = (
            item.get("state") == "paused"
            and isinstance(item.get("download_task"), dict)
            and item["download_task"].get("url") == url
        )
        item["state"] = "downloading"
        item["error"] = ""
        if not resuming:
            item["download_completed"] = 0
        item["download_total"] = expected_size
        item["download_speed_bps"] = 0.0
        item["_speed_last_time"] = time.monotonic()
        item["_speed_last_bytes"] = item["download_completed"]
        item["downloaded_path"] = ""
        item["download_task"] = {
            "url": url,
            "destination": destination,
            "tag": tag,
            "expected_size": expected_size,
        }

        worker = _DownloadWorker(
            app_key,
            url,
            destination,
            tag=tag,
            expected_size=expected_size,
            parent=self,
        )
        self._download_workers[app_key] = worker
        worker.progress.connect(self._on_download_progress, Qt.QueuedConnection)
        worker.succeeded.connect(self._on_download_succeeded, Qt.QueuedConnection)
        worker.failed.connect(self._on_download_failed, Qt.QueuedConnection)
        worker.finished.connect(lambda k=app_key: self._on_download_finished(k), Qt.QueuedConnection)
        self.activityChanged.emit()
        self.stateChanged.emit()
        worker.start()
        return True

    def pause_download(self, app_key: str):
        worker = self._download_workers.get(app_key)
        if worker is not None:
            worker.pause_requested = True
            worker.cancel_requested = False
            worker.cancel_event.set()

    def resume_download(self, app_key: str) -> bool:
        if app_key in self._download_workers:
            return False
        item = self.items.get(app_key)
        if item is None or item.get("state") != "paused":
            return False
        task = item.get("download_task")
        if not isinstance(task, dict) or not task.get("url") or not task.get("destination"):
            return False
        from modules.cracker_update_services import ReleaseAsset

        asset = ReleaseAsset(name="", url=task["url"], size=int(task.get("expected_size") or 0))
        return self.start_download(app_key, asset, task["destination"], tag=task.get("tag") or "")

    def cancel_download(self, app_key: str):
        worker = self._download_workers.get(app_key)
        if worker is not None:
            worker.cancel_requested = True
            worker.pause_requested = False
            worker.cancel_event.set()
            return
        item = self.items.get(app_key)
        if item is not None and item.get("state") == "paused":
            cleanup_stale_partial_download(app_key, current_tag="__cancel__")
            item["download_task"] = None
            item["download_completed"] = 0
            item["error"] = ""
            item["state"] = "ready" if item.get("latest") is not None else "idle"
            self.stateChanged.emit()

    def _on_download_progress(self, app_key: str, done: int, total: int):
        item = self.items.get(app_key)
        if item is not None:
            now = time.monotonic()
            dt = now - float(item.get("_speed_last_time") or 0.0)
            delta = max(0, int(done) - int(item.get("_speed_last_bytes") or 0))
            prev = float(item.get("download_speed_bps") or 0.0)
            if dt >= 0.25 or (prev == 0.0 and dt > 0.05 and delta > 0):
                inst = delta / dt
                item["download_speed_bps"] = (0.5 * prev + 0.5 * inst) if prev > 0.0 else inst
                item["_speed_last_time"] = now
                item["_speed_last_bytes"] = int(done)
            item["download_completed"] = done
            item["download_total"] = total
            self.stateChanged.emit()

    def _on_download_succeeded(self, app_key: str, saved_path: str):
        item = self.items.get(app_key)
        if item is not None:
            item["state"] = "downloaded"
            item["downloaded_path"] = saved_path
            item["download_speed_bps"] = 0.0
            item["error"] = ""
            self.stateChanged.emit()

    def _on_download_failed(self, app_key: str, reason: str):
        item = self.items.get(app_key)
        if item is None:
            return
        item["download_speed_bps"] = 0.0
        worker = self._download_workers.get(app_key)
        if worker is not None and worker.pause_requested:
            item["state"] = "paused"
            item["error"] = ""
        elif worker is not None and worker.cancel_requested:
            cleanup_stale_partial_download(app_key, current_tag="__cancel__")
            item["download_task"] = None
            item["download_completed"] = 0
            item["error"] = ""
            item["state"] = "ready" if item.get("latest") is not None else "idle"
        else:
            item["state"] = "error"
            item["error"] = reason
        self.stateChanged.emit()

    def _on_download_finished(self, app_key: str):
        worker = self._download_workers.pop(app_key, None)
        if worker is not None:
            worker.wait()
            worker.deleteLater()
        self.activityChanged.emit()
        self.stateChanged.emit()

    def stop(self):
        if self._check_worker is not None:
            self._check_worker.cancel_event.set()
        for worker in list(self._download_workers.values()):
            worker.cancel_event.set()
