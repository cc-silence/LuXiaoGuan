"""Tests for GitHub cracker tool update parsing, state persistence, download, and UI."""
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from PySide6.QtWidgets import QApplication

from modules.config_services.config_store import application_settings_pair
from modules.cracker_update_services import (
    CRACKER_APPS,
    GitHubRelease,
    ReleaseAsset,
    cleanup_stale_partial_download,
    download_release_asset,
    format_release_history,
    is_tag_notified,
    load_notified_tags,
    mark_tags_notified,
    parse_releases_payload,
    select_default_asset,
)
from modules.network_policy import CHANNEL_DIRECT, NetworkChannel


class CrackerReleaseParsingTests(unittest.TestCase):
    def test_parse_filters_drafts_and_prefers_stable(self):
        payload = [
            {"tag_name": "v2.0-draft", "draft": True, "prerelease": False, "assets": []},
            {"tag_name": "v1.9-rc1", "draft": False, "prerelease": True, "assets": []},
            {
                "tag_name": "v1.8.0",
                "name": "Release 1.8.0",
                "published_at": "2026-12-01T10:00:00Z",
                "body": "Fix crash",
                "html_url": "https://github.com/x/y/releases/tag/v1.8.0",
                "draft": False,
                "prerelease": False,
                "assets": [
                    {"name": "notes.txt", "browser_download_url": "https://example.com/notes.txt", "size": 10},
                    {"name": "app.zip", "browser_download_url": "https://example.com/app.zip", "size": 2048},
                ],
                "zipball_url": "https://example.com/src.zip",
            },
        ]
        releases = parse_releases_payload(payload)
        self.assertEqual(len(releases), 1)
        self.assertEqual(releases[0].tag, "v1.8.0")
        selected = select_default_asset(releases[0])
        self.assertIsNotNone(selected)
        self.assertEqual(selected.name, "app.zip")

    def test_select_default_asset_falls_back_to_zipball(self):
        rel = GitHubRelease(
            tag="v1.0",
            name="v1.0",
            published_at="2026-11-01T00:00:00Z",
            body="Initial",
            html_url="",
            prerelease=False,
            assets=(),
            zipball_url="https://api.github.com/repos/a/b/zipball/v1.0",
        )
        asset = select_default_asset(rel)
        self.assertIsNotNone(asset)
        self.assertEqual(asset.name, "v1.0.zip")

    def test_format_release_history_shows_all_or_latest(self):
        r1 = GitHubRelease("v2.0", "v2.0", "2026-12-02T00:00:00Z", "Second", "", False, ())
        r2 = GitHubRelease("v1.0", "v1.0", "2026-11-01T00:00:00Z", "First", "", False, ())
        all_text = format_release_history([r1, r2], all_versions=True)
        self.assertIn("v2.0", all_text)
        self.assertIn("v1.0", all_text)
        latest_text = format_release_history([r1, r2], all_versions=False)
        self.assertIn("v2.0", latest_text)
        self.assertNotIn("v1.0", latest_text)


class CrackerStateStoreTests(unittest.TestCase):
    def test_notified_tag_persisted_once_per_version(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            store = application_settings_pair(root / "u.json", root / "f.json")
            self.assertEqual(load_notified_tags(store), {})
            self.assertFalse(is_tag_notified("wifi_cracker", "v1.0", store))

            mark_tags_notified({"wifi_cracker": "v1.0", "wikey": "v2.1"}, store)
            self.assertTrue(is_tag_notified("wifi_cracker", "v1.0", store))
            self.assertTrue(is_tag_notified("wikey", "v2.1", store))
            self.assertFalse(is_tag_notified("wifi_cracker", "v1.1", store))


class CrackerDownloaderTests(unittest.TestCase):
    def test_download_writes_atomically_and_supports_cancel(self):
        class FakeResponse:
            headers = {"Content-Length": "10"}

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

            def raise_for_status(self):
                pass

            def iter_content(self, chunk_size=65536):
                yield b"hello"
                yield b"world"

        with tempfile.TemporaryDirectory() as folder:
            dest = Path(folder) / "pkg.zip"
            channels = [NetworkChannel(CHANNEL_DIRECT, "direct")]
            with patch("requests.Session.get", return_value=FakeResponse()):
                saved = download_release_asset(
                    "https://example.com/pkg.zip", dest, channels=channels
                )
            self.assertEqual(saved, dest)
            self.assertEqual(dest.read_bytes(), b"helloworld")
            self.assertFalse(list(Path(folder).glob(".luxiaoguan-cracker-*.part")))

            cancel = threading.Event()
            cancel.set()
            with self.assertRaises(InterruptedError):
                download_release_asset(
                    "https://example.com/pkg.zip", dest, cancel_event=cancel, channels=channels
                )

    def test_resumable_download_and_stale_cleanup(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            cache = root / "cache"
            dest = root / "final.zip"
            channels = [NetworkChannel(CHANNEL_DIRECT, "direct")]
            cancel = threading.Event()

            class Part1Response:
                status_code = 200
                headers = {"Content-Length": "10", "ETag": '"abc"'}

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def raise_for_status(self):
                    pass

                def iter_content(self, chunk_size=65536):
                    yield b"hello"
                    cancel.set()
                    yield b"world"

            with patch("requests.Session.get", return_value=Part1Response()):
                with self.assertRaises(InterruptedError):
                    download_release_asset(
                        "https://example.com/v1.zip",
                        dest,
                        app_key="wifi_cracker",
                        tag="v1.0",
                        expected_size=10,
                        cancel_event=cancel,
                        channels=channels,
                        cache_dir=cache,
                    )

            self.assertTrue((cache / "wifi_cracker.part").is_file())
            self.assertEqual((cache / "wifi_cracker.part").read_bytes(), b"hello")
            self.assertTrue((cache / "wifi_cracker.meta.json").is_file())

            seen_headers = {}

            class Part2Response:
                status_code = 206
                headers = {"Content-Length": "5", "ETag": '"abc"'}

                def __enter__(self):
                    return self

                def __exit__(self, *args):
                    return False

                def raise_for_status(self):
                    pass

                def iter_content(self, chunk_size=65536):
                    yield b"world"

            def fake_get(url, headers=None, **kwargs):
                seen_headers.update(headers or {})
                return Part2Response()

            with patch("requests.Session.get", side_effect=fake_get):
                saved = download_release_asset(
                    "https://example.com/v1.zip",
                    dest,
                    app_key="wifi_cracker",
                    tag="v1.0",
                    expected_size=10,
                    channels=channels,
                    cache_dir=cache,
                )

            self.assertEqual(seen_headers.get("Range"), "bytes=5-")
            self.assertEqual(saved.read_bytes(), b"helloworld")
            self.assertFalse((cache / "wifi_cracker.part").exists())
            self.assertFalse((cache / "wifi_cracker.meta.json").exists())

            # Stale partial from v1.0 is removed when v2.0 is detected
            (cache / "wifi_cracker.part").write_bytes(b"old")
            (cache / "wifi_cracker.meta.json").write_text('{"tag": "v1.0", "url": "https://example.com/v1.zip"}', encoding="utf-8")
            self.assertTrue(cleanup_stale_partial_download("wifi_cracker", current_tag="v2.0", cache_dir=cache))
            self.assertFalse((cache / "wifi_cracker.part").exists())
            self.assertFalse((cache / "wifi_cracker.meta.json").exists())


class CrackerUpdatePageUiTests(unittest.TestCase):
    def test_page_renders_left_and_right_cards(self):
        from PySide6.QtCore import QObject
        from modules.desktop_shell.cracker_update_presenter import CrackerUpdatePresenter
        from modules.settings_pages.cracker_update_page import CrackerUpdatePage

        app = QApplication.instance() or QApplication([])
        runtime = QObject()
        runtime._exiting = False
        runtime.main_window = None
        runtime.config = None
        self.addCleanup(runtime.deleteLater)
        presenter = CrackerUpdatePresenter(runtime)
        page = CrackerUpdatePage(presenter)
        self.addCleanup(page.deleteLater)
        self.addCleanup(presenter.deleteLater)

        self.assertEqual(CRACKER_APPS[0].display_name, "WifiCracker")
        self.assertEqual(CRACKER_APPS[1].display_name, "WiKey\u8dd1\u5305\u5de5\u5177")
        self.assertIn("wifi_cracker", page.cards)
        self.assertIn("wikey", page.cards)
        from PySide6.QtCore import Qt
        card = page.cards["wifi_cracker"]
        self.assertTrue(bool(card.status_label.textInteractionFlags() & Qt.TextSelectableByMouse))
        self.assertFalse(hasattr(card, "cancel_button"))
        self.assertFalse(card.pause_resume_button.isVisible())
        self.assertFalse(card.cancel_icon_button.isVisible())

        presenter.items["wifi_cracker"]["state"] = "downloading"
        presenter.items["wifi_cracker"]["download_total"] = 1024 * 1024
        presenter.items["wifi_cracker"]["download_completed"] = 512 * 1024
        card.refresh()
        self.assertFalse(card.pause_resume_button.isHidden())
        self.assertFalse(card.cancel_icon_button.isHidden())
        self.assertEqual(card.pause_resume_button.toolTip(), "\u6682\u505c\u4e0b\u8f7d")

        presenter.items["wifi_cracker"]["state"] = "paused"
        card.refresh()
        self.assertFalse(card.pause_resume_button.isHidden())
        self.assertEqual(card.pause_resume_button.toolTip(), "\u7ee7\u7eed\u4e0b\u8f7d")

        presenter.cancel_download("wifi_cracker")
        self.assertEqual(presenter.items["wifi_cracker"]["state"], "idle")
        self.assertTrue(card.pause_resume_button.isHidden())
        self.assertTrue(card.cancel_icon_button.isHidden())
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
