"""Offscreen regression tests for cross-system release cards and file downloads."""
import os
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from modules.desktop_shell.cross_system_download_presenter import (
    CrossSystemDownloadPresenter, _PackageDownload,
)
from modules.settings_pages.cross_system_download_page import CrossSystemDownloadPage

APP = QApplication.instance() or QApplication([])


class CrossSystemPageTests(unittest.TestCase):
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
                    item.update(state="downloaded", downloaded_path="package.zip")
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
            with patch("sys.platform", "win32"), patch("subprocess.Popen") as launch:
                card.open_folder_button.click()
                launch.assert_called_once_with(["explorer", "/select,", str(path)])
            with patch("modules.platform_services.windows_shortcuts.open_folder_in_explorer") as open_folder, \
                    patch("sys.platform", "linux"):
                card.open_folder_button.click()
                open_folder.assert_called_once_with(path.parent)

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


if __name__ == "__main__":
    unittest.main()
