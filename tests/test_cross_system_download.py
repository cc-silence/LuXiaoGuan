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
                return Path(path)

            worker = _PackageDownload("windows", release, destination)
            completed = []
            worker.finishedPath.connect(lambda system, result: completed.append((system, result)))
            with patch("modules.desktop_shell.cross_system_download_presenter.download_release_asset", download), \
                    patch("modules.app_update_services.installer", create=True) as installer:
                worker.run()
            self.assertEqual(completed, [("windows", str(destination))])
            self.assertEqual(destination.read_bytes(), content)
            installer.assert_not_called()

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
