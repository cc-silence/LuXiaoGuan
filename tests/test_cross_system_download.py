"""Offscreen regression tests for cross-system release cards and file downloads."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import hashlib
import tempfile
import unittest
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import ANY, patch

from PySide6.QtCore import QThreadPool
from PySide6.QtTest import QSignalSpy
from PySide6.QtWidgets import QApplication

from modules.desktop_shell.cross_system_download_presenter import (
    CrossSystemDownloadPresenter, _PackageDownload,
)
from modules.settings_pages.cross_system_download_page import CrossSystemDownloadPage

APP = QApplication.instance() or QApplication([])
PRESENTER = "modules.desktop_shell.cross_system_download_presenter"
SHORTCUTS = "modules.platform_services.windows_shortcuts"


class CrossSystemPageTests(unittest.TestCase):
    def _page(self):
        page = CrossSystemDownloadPage("windows")
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.presenter.close)
        return page

    def _check_mint(self, page, directory, content=b"zip"):
        release = SimpleNamespace(platform="linux-x64", variant="linux_mint", version="4.2.1",
                                  url="https://updates.example/mint.zip", size=len(content),
                                  sha256=hashlib.sha256(content).hexdigest(), published_at="", notes="")
        with patch(PRESENTER + ".user_desktop_dir", return_value=Path(directory)):
            page.presenter._checked("linux-mint", release)
            self.assertTrue(QThreadPool.globalInstance().waitForDone(3000))
            APP.processEvents()
        return page.cards["linux-mint"]

    def test_each_local_platform_shows_only_the_other_two(self):
        expected = {
            "windows": {"linux-mint", "linux-debian"},
            "linux-mint": {"windows", "linux-debian"},
            "linux-debian": {"windows", "linux-mint"},
        }
        for current, systems in expected.items():
            with self.subTest(current=current):
                page = CrossSystemDownloadPage(current)
                self.assertEqual(set(page.cards), systems)
                self.assertTrue(all(card.version_label.text() == "最新版本：尚未获取"
                                    for card in page.cards.values()))
                self.assertTrue(all(card.platform_combo.isHidden() and card.view_mode.isHidden()
                                    and card.notes_scroll.isHidden() and card.open_folder_button.isHidden()
                                    for card in page.cards.values()))
                self.assertTrue(all(item["state"] == "idle" for item in page.presenter.items.values()))
                page.deleteLater()
        APP.processEvents()

    def test_folder_button_requires_completed_download_and_follows_copy_link(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        path = Path(directory.name) / "package.zip"
        path.touch()
        for current in ("windows", "linux-debian", "linux-mint"):
            page = CrossSystemDownloadPage(current)
            self.addCleanup(page.deleteLater)
            self.addCleanup(page.presenter.close)
            page.resize(1120, 480)
            page.show()
            for system, card in page.cards.items():
                with self.subTest(current=current, target=system):
                    item = page.presenter.items[system]
                    button = card.open_folder_button
                    item.update(state="downloaded", downloaded_path=str(path))
                    card.refresh()
                    APP.processEvents()
                    self.assertTrue(button.isVisible())
                    self.assertEqual(button.text(), "打开文件所在目录")
                    row = (card.check_button, card.download_button, card.copy_link_button, button)
                    for left, right in zip(row, row[1:]):
                        self.assertLess(left.geometry().right(), right.x())
                    for state in ("idle", "ready", "checking", "downloading", "paused", "error"):
                        item["state"] = state
                        card.refresh()
                        self.assertTrue(button.isHidden(), state)
                    item.update(state="downloaded", downloaded_path="")
                    card.refresh()
                    self.assertTrue(button.isHidden())
            page.close()

    def test_folder_button_click_opens_download_location(self):
        page = CrossSystemDownloadPage("windows")
        self.addCleanup(page.deleteLater)
        self.addCleanup(page.presenter.close)
        card = page.cards["linux-mint"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "package.zip"
            path.touch()
            page.presenter.items["linux-mint"].update(state="downloaded", downloaded_path=str(path))
            card.refresh()
            with patch("sys.platform", "win32"), patch(SHORTCUTS + ".select_file_in_explorer") as launch:
                card.open_folder_button.click()
                launch.assert_called_once_with(path)
            with patch("modules.platform_services.windows_shortcuts.open_folder_in_explorer") as open_folder, \
                    patch("sys.platform", "linux"):
                card.open_folder_button.click()
                open_folder.assert_called_once_with(path.parent, create=False, on_error=ANY)

    def test_deleted_package_hides_button_and_click_does_not_recreate_directory(self):
        page = self._page()
        card = page.cards["linux-mint"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sub" / "package.zip"
            for click in (False, True):
                path.parent.mkdir()
                path.touch()
                card._item().update(state="downloaded", downloaded_path=str(path))
                card.refresh()
                path.unlink()
                path.parent.rmdir()
                if click:
                    with patch.object(card, "_folder_error") as error:
                        card.open_folder_button.click()
                        error.assert_called_once()
                else:
                    card.refresh()
                self.assertTrue(card.open_folder_button.isHidden())
                self.assertFalse(path.parent.exists())
                self.assertNotEqual(card._item()["state"], "downloaded")

    def test_file_removal_updates_card_without_manual_refresh(self):
        page = self._page()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "linux-mint-LuXiaoGuan_v4.2.1.zip"
            path.write_bytes(b"zip")
            card = self._check_mint(page, directory)
            self.assertFalse(card.open_folder_button.isHidden())
            changed = QSignalSpy(card._watcher.fileChanged)
            path.unlink()
            self.assertTrue(changed.count() or changed.wait(3000))
            self.assertTrue(card.open_folder_button.isHidden())
            self.assertEqual(card._item()["state"], "ready")
            self.assertTrue(card.download_button.isEnabled())

    def test_folder_launch_errors_keep_valid_download_available(self):
        card = self._page().cards["linux-mint"]
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "package.zip"
            path.touch()
            card._item().update(state="downloaded", downloaded_path=str(path))
            card.refresh()
            with patch.object(card, "_folder_error") as error, patch("sys.platform", "linux"), \
                    patch(SHORTCUTS + ".open_folder_in_explorer") as launch:
                for failure in (PermissionError(), OSError("no file manager"), RuntimeError()):
                    launch.side_effect = failure
                    card.open_folder_button.click()
                    error.assert_called_once()
                    error.reset_mock()
                launch.side_effect = None
                launch.return_value = False
                card.open_folder_button.click()
                error.assert_called_once()
                error.reset_mock()
                launch.call_args.kwargs["on_error"]("launch failed")
                error.assert_called_once_with("launch failed")
                self.assertFalse(card.open_folder_button.isHidden())

    def test_restore_after_manual_check_only_for_verified_default_package(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "linux-mint-LuXiaoGuan_v4.2.1.zip"
            for content, expected in ((b"zip", True), (b"bad", False), (b"shorter", False)):
                path.write_bytes(content)
                page = self._page()
                card = self._check_mint(page, directory)
                self.assertEqual(card._item()["state"], "downloaded" if expected else "ready")
                self.assertEqual(card._item()["downloaded_path"], str(path) if expected else "")
                self.assertEqual(card.open_folder_button.isHidden(), not expected)
                page.presenter.close()

    def test_long_path_keeps_all_actions_visible_after_resize(self):
        page = self._page()
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / ("测试 abc" * 16 + ".zip")
            path.touch()
            card = self._check_mint(page, directory)
            card._item().update(state="downloaded", downloaded_path=str(path))
            page.refresh()
            page.show()
            for width in (1120, 620, 1120):
                page.resize(width, 650)
                APP.processEvents()
                self.assertFalse(page.grab().isNull())
                self.assertIn(str(path), card.status_label.toolTip())
                self.assertIn("…", card.status_label.text())
                for button in (card.check_button, card.download_button, card.copy_link_button,
                               card.open_folder_button):
                    self.assertTrue(button.isVisible() and button.isEnabled())
                    self.assertTrue(button.visibleRegion().contains(button.rect().center()))
                    self.assertLess(button.mapTo(page, button.rect().topRight()).x(), width)
            page.close()

    def test_active_cancel_resets_after_stop_and_allows_another_download(self):
        page = self._page()
        with tempfile.TemporaryDirectory() as directory, patch.object(_PackageDownload, "start"), \
                patch(PRESENTER + ".remove_partial_download") as remove:
            card = self._check_mint(page, directory)
            presenter = page.presenter
            key = card.spec.key
            destination = Path(directory) / "another.zip"
            for paused in (False, True):
                presenter.download(key, destination)
                worker = presenter.workers[key]
                presenter._progress(key, 1, 3)
                if paused:
                    card.pause_resume_button.click()
                    card.pause_resume_button.click()
                    self.assertTrue(worker.resume_requested)
                card.cancel_icon_button.click()
                self.assertTrue(worker.cancel_event.is_set())
                self.assertTrue(card.pause_resume_button.isHidden() and card.cancel_icon_button.isHidden())
                self.assertFalse(card.download_button.isEnabled())
                worker.finishedPath.emit(key, "ERROR:cancelled")
                worker.finished.emit()
                APP.processEvents()
                remove.assert_called_once_with("cross-system-linux-mint")
                remove.reset_mock()
                self.assertNotIn(key, presenter.workers)
                self.assertEqual(card._item()["state"], "ready")
                self.assertEqual(card._item()["download_completed"], 0)
                self.assertTrue(card.download_button.isEnabled())
                self.assertTrue(card.progress_bar.isHidden())

    def test_cancel_running_thread_then_download_again(self):
        page = self._page()
        started = Event()

        def transfer(_url, temp, **kwargs):
            if not started.is_set():
                started.set()
                if not kwargs["cancel_event"].wait(3):
                    raise TimeoutError("cancel not received")
                raise InterruptedError()
            Path(temp).write_bytes(b"zip")

        with tempfile.TemporaryDirectory() as directory, patch(PRESENTER + ".package_routes", return_value=[]), \
                patch(PRESENTER + ".download_release_asset", transfer), \
                patch(PRESENTER + ".remove_partial_download") as remove:
            card = self._check_mint(page, directory)
            key = card.spec.key
            destination = Path(directory) / "retry.zip"
            page.presenter.download(key, destination)
            worker = page.presenter.workers[key]
            self.assertTrue(started.wait(3))
            card.cancel_icon_button.click()
            self.assertTrue(worker.wait(4000))
            APP.processEvents()
            remove.assert_called_once_with("cross-system-linux-mint")
            self.assertTrue(card.download_button.isEnabled())
            self.assertFalse(destination.exists())
            page.presenter.download(key, destination)
            self.assertTrue(page.presenter.workers[key].wait(4000))
            APP.processEvents()
            self.assertEqual(destination.read_bytes(), b"zip")
            self.assertEqual(card._item()["state"], "downloaded")

    def test_manual_check_only_starts_selected_target(self):
        page = CrossSystemDownloadPage("windows")
        presenter = page.presenter
        calls = {system: 0 for system in presenter.systems}
        for system in presenter.systems:
            checker = presenter.items[system]["checker"]
            checker.check = lambda manual=False, key=system: calls.__setitem__(key, calls[key] + 1)
        self.assertEqual(calls, {"linux-mint": 0, "linux-debian": 0})
        page.cards["linux-mint"].check_button.click()
        self.assertEqual(calls, {"linux-mint": 1, "linux-debian": 0})
        presenter.close()
        page.deleteLater()

    def test_target_mismatch_rejects_release(self):
        presenter = CrossSystemDownloadPresenter("windows")
        wrong = SimpleNamespace(platform="linux-x64", variant="linux_debian", version="9.0", url="https://invalid")
        presenter._checked("linux-mint", wrong)
        self.assertEqual(presenter.items["linux-mint"]["state"], "error")
        self.assertIsNone(presenter.items["linux-mint"]["release"])
        presenter.close()

    def test_selected_card_uses_its_verified_target_url(self):
        page = CrossSystemDownloadPage("windows")
        release = SimpleNamespace(platform="linux-x64", variant="linux_mint", version="4.2.1",
                                  url="https://updates.example/mint.zip", size=12,
                                  sha256="a" * 64, published_at="2026-12-24T12:00:00+08:00", notes="")
        page.presenter._checked("linux-mint", release)
        card = page.cards["linux-mint"]
        self.assertEqual(card.version_label.text(), "最新版本：linux-mint-v4.2.1")
        self.assertEqual(card._selected_asset().url, release.url)
        with patch.object(page.presenter, "start_download") as start_download, \
                patch("modules.settings_pages.cracker_update_page.QFileDialog.getSaveFileName",
                      return_value=("package.zip", "")):
            card._download()
        self.assertEqual(start_download.call_args.args[0], "linux-mint")
        self.assertEqual(start_download.call_args.args[1].url, release.url)
        card._copy_link()
        self.assertEqual(APP.clipboard().text(), release.url)
        page.presenter.close()
        page.deleteLater()

    def test_download_progress_updates_card_fields_and_percentage(self):
        page = CrossSystemDownloadPage("windows")
        presenter = page.presenter
        item = presenter.items["linux-mint"]
        item["state"] = "downloading"
        presenter._progress("linux-mint", 25, 100)
        APP.processEvents()
        card = page.cards["linux-mint"]
        self.assertEqual(item["download_completed"], 25)
        self.assertEqual(item["download_total"], 100)
        self.assertEqual(item["download_speed_bps"], item["speed"])
        self.assertIn("25%", card.progress_label.text())
        presenter.close()
        page.deleteLater()

    def test_simple_card_exposes_pause_resume_and_cancel_only_while_active(self):
        page = CrossSystemDownloadPage("windows")
        card = page.cards["linux-mint"]
        item = page.presenter.items["linux-mint"]
        item.update(state="downloading", download_completed=25, download_total=100)
        card.refresh()
        self.assertFalse(card.pause_resume_button.isHidden())
        self.assertFalse(card.cancel_icon_button.isHidden())
        item["state"] = "paused"
        card.refresh()
        self.assertFalse(card.pause_resume_button.isHidden())
        self.assertEqual(card.progress_bar.value(), 250)
        item["state"] = "ready"
        card.refresh()
        self.assertTrue(card.pause_resume_button.isHidden())
        self.assertTrue(card.cancel_icon_button.isHidden())
        page.presenter.close()
        page.deleteLater()


class FileOnlyDownloadTests(unittest.TestCase):
    def test_download_hashes_and_places_file_without_installer(self):
        content = b"signed application zip placeholder"
        release = SimpleNamespace(url="https://example.invalid/package.zip", version="8.0",
                                  size=len(content), sha256=hashlib.sha256(content).hexdigest())
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "package.zip"

            def download(_url, path, **kwargs):
                Path(path).write_bytes(content)
                kwargs["progress_cb"](len(content), len(content))
                self.assertEqual(kwargs["channels"], ["proxy-route"])
                return Path(path)

            worker = _PackageDownload("windows", release, destination)
            completed = []
            worker.finishedPath.connect(lambda system, result: completed.append((system, result)))
            with patch("modules.desktop_shell.cross_system_download_presenter.download_release_asset", download), \
                    patch("modules.desktop_shell.cross_system_download_presenter.package_routes", return_value=[SimpleNamespace(channel="proxy-route")]) as routes, \
                    patch("modules.app_update_services.installer", create=True) as installer:
                worker.run()
            self.assertEqual(completed, [("windows", str(destination))])
            self.assertEqual(destination.read_bytes(), content)
            installer.assert_not_called()
            routes.assert_called_once_with(release.url)

    def test_resume_preserves_progress_and_restarts_after_worker_stops(self):
        presenter = CrossSystemDownloadPresenter("windows")
        system = "linux-mint"
        item = presenter.items[system]
        item.update(state="downloading", download_completed=37, download_total=100,
                    download_destination="package.zip")
        class Worker:
            pause_requested = True
            cancel_requested = False
            resume_requested = False
            from threading import Event
            cancel_event = Event()
        worker = Worker()
        presenter.workers[system] = worker
        presenter.pause_download(system)
        self.assertEqual(item["state"], "paused")
        self.assertEqual(item["download_completed"], 37)
        presenter.resume_download(system)
        self.assertTrue(worker.resume_requested)
        with patch.object(presenter, "_resume") as resume:
            presenter._downloaded(system, "ERROR:下载已取消")
            presenter._worker_stopped(system)
            resume.assert_called_once_with(system)
        presenter.close()

    def test_cancel_removes_partial_cache_and_resets_state(self):
        presenter = CrossSystemDownloadPresenter("windows")
        system = "linux-mint"
        item = presenter.items[system]
        item.update(state="paused", download_completed=37, download_total=100,
                    download_destination="package.zip", release=object())
        with patch("modules.desktop_shell.cross_system_download_presenter.remove_partial_download") as remove:
            presenter.cancel_download(system)
        remove.assert_called_once_with("cross-system-linux-mint")
        self.assertEqual(item["state"], "ready")
        self.assertEqual(item["download_completed"], 0)
        self.assertEqual(item["download_destination"], "")
        presenter.close()

    def test_bad_hash_never_places_destination(self):
        release = SimpleNamespace(url="https://example.invalid/package.zip", version="8.0",
                                  size=3, sha256="0" * 64)
        with tempfile.TemporaryDirectory() as directory:
            destination = Path(directory) / "package.zip"

            def download(_url, path, **_kwargs):
                Path(path).write_bytes(b"bad")
                return Path(path)

            worker = _PackageDownload("windows", release, destination)
            completed = []
            worker.finishedPath.connect(lambda system, result: completed.append((system, result)))
            with patch("modules.desktop_shell.cross_system_download_presenter.download_release_asset", download):
                worker.run()
            self.assertTrue(completed[0][1].startswith("ERROR:"))
            self.assertFalse(destination.exists())


class CrossSystemCheckAccessTests(unittest.TestCase):
    def test_linux_check_loads_testing_code_into_both_checkers_first(self):
        presenter = CrossSystemDownloadPresenter("linux-debian")
        self.addCleanup(presenter.close)
        seen = {}

        def load(callback):
            presenter._access.code = "fixture-code"
            callback(None)

        presenter._access.controller = SimpleNamespace(shutdown=lambda: None, active=False)
        with patch.object(presenter._access, "load", side_effect=load), \
                patch.object(presenter.items["windows"]["checker"], "check",
                             side_effect=lambda manual: seen.update(
                                 windows=presenter.items["windows"]["checker"].test_code,
                                 mint=presenter.items["linux-mint"]["checker"].test_code)):
            presenter.check("windows")
        self.assertEqual(seen, {"windows": "fixture-code", "mint": "fixture-code"})

    def test_future_manifest_version_is_recognised_not_hardcoded(self):
        import base64
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from modules.app_update_services.manifest import canonical, verify_manifest

        key = Ed25519PrivateKey.generate()
        public = base64.b64encode(key.public_key().public_bytes(
            serialization.Encoding.Raw, serialization.PublicFormat.Raw)).decode()
        payload = dict(schema=1, product="RouterManager", platform="linux-x64",
                       variant="linux_mint", version="9.9.9_alpha", notes="future",
                       url="https://updates.example.com/files/package.zip", size=123,
                       sha256="a" * 64, published_at="2027-01-01T12:00:00+08:00")
        data = canonical(dict(payload=payload, signature=base64.b64encode(
            key.sign(canonical(payload))).decode()))
        release = verify_manifest(data, public, expected_platform="linux-x64")
        presenter = CrossSystemDownloadPresenter("linux-debian")
        self.addCleanup(presenter.close)
        with tempfile.TemporaryDirectory() as directory, \
                patch(PRESENTER + ".user_desktop_dir", return_value=Path(directory)):
            presenter._checked("linux-mint", release)
            QThreadPool.globalInstance().waitForDone(3000)
        item = presenter.items["linux-mint"]
        self.assertEqual(item["state"], "ready")
        self.assertEqual(item["latest"].tag, "linux-mint-v9.9.9_alpha")


if __name__ == "__main__":
    unittest.main()
