"""Optional plugin checks run before APK upload and preserve download failures."""
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import unittest
from modules.capture_services.openwrt.signal_manager import SignalError
from unittest.mock import Mock, patch

from modules.capture_services.openwrt.apk_offline import ApkOfflineInstaller
from modules.capture_services.openwrt.optional_package_availability import OptionalWebPackageUnavailable
from modules.capture_services.openwrt import apk_package_feed as feed
from tests.test_apk_target_repository import DEVICE, RepositoryFixture


OPTIONAL_MODULE = "modules.capture_services.openwrt.optional_package_availability"


class ApkOptionalInstallationTests(unittest.TestCase):
    def install(self, fixture, package, root, *, cancel=None, fetch=None):
        def stage(name, command, *_):
            fixture.commands.append((name, command))
            if name == "apk_simulate_plan":
                source = next(source for source, rows in fixture.rows.items() if package in rows)
                return "(1/1) Installing " + package + " (" + fixture.rows[source][package] + ")"
            return "OK:"
        installer = ApkOfflineInstaller(stage, fetch=fetch or fixture.fetch,
            uploader=lambda src, dst: fixture.uploads.append((dst, Path(src).read_bytes())))
        return installer.install((package,), DEVICE, root, cancel)

    def assert_no_upload_or_simulation(self, fixture):
        self.assertEqual(fixture.uploads, [])
        self.assertFalse(any(name in {"apk_simulate_plan", "apk_install", "apk_repos", "apk_mkdir"}
                             for name, _ in fixture.commands))

    def test_missing_dnscrypt_and_zerotier_plugins_stop_before_upload_and_simulation(self):
        for package in ("luci-app-dnscrypt-proxy", "luci-app-zerotier"):
            fixture = RepositoryFixture()
            with self.subTest(package=package), TemporaryDirectory() as root, \
                    patch(OPTIONAL_MODULE + ".read_apk_index", side_effect=fixture.read_index) as read:
                with self.assertRaises(OptionalWebPackageUnavailable) as caught:
                    self.install(fixture, package, root)
            self.assertIn("25.12.6", str(caught.exception))
            self.assertIn(package, str(caught.exception))
            self.assertEqual(read.call_count, 4)
            self.assert_no_upload_or_simulation(fixture)

    def test_available_terminal_plugin_continues_to_native_plan_and_installation(self):
        fixture = RepositoryFixture()
        with TemporaryDirectory() as root, \
                patch(OPTIONAL_MODULE + ".read_apk_index", side_effect=fixture.read_index), \
                patch("modules.capture_services.openwrt.apk_metadata.read_apk_index", side_effect=fixture.read_index):
            planned = self.install(fixture, "luci-app-ttyd", root)
        self.assertEqual(planned, [("luci-app-ttyd", fixture.rows["luci"]["luci-app-ttyd"])])
        self.assertIn("apk_install", [name for name, _ in fixture.commands])
        self.assertTrue(any(path.endswith(".apk") for path, _ in fixture.uploads))

    def test_incomplete_download_result_is_unknown_not_plugin_absence(self):
        fixture = RepositoryFixture()
        indexes = {"base": b"native-index:base", "packages": b"native-index:packages"}
        with TemporaryDirectory() as root, patch.object(feed, "download_adb_files", return_value=indexes):
            with self.assertRaises(ValueError) as caught:
                self.install(fixture, "luci-app-zerotier", root)
        self.assertNotIsInstance(caught.exception, OptionalWebPackageUnavailable)
        self.assert_no_upload_or_simulation(fixture)

    def test_corrupt_index_preserves_parse_error(self):
        fixture = RepositoryFixture()
        error = ValueError("Invalid ADB metadata")
        with TemporaryDirectory() as root, patch(OPTIONAL_MODULE + ".read_apk_index", side_effect=error):
            with self.assertRaises(ValueError) as caught:
                self.install(fixture, "luci-app-zerotier", root)
        self.assertIs(caught.exception, error)
        self.assert_no_upload_or_simulation(fixture)

    def test_network_failure_during_index_download_is_not_absence(self):
        fixture = RepositoryFixture()
        error = RuntimeError("Official feed network timed out")
        with TemporaryDirectory() as root, patch.object(feed, "download_adb_files", side_effect=error):
            with self.assertRaises(RuntimeError) as caught:
                self.install(fixture, "luci-app-zerotier", root)
        self.assertIs(caught.exception, error)
        self.assert_no_upload_or_simulation(fixture)

    def test_cancelled_initial_index_download_preserves_cancelled_status(self):
        fixture, cancel = RepositoryFixture(), Event()
        def fetch(*args, **kwargs):
            cancel.set()
            raise RuntimeError("request cancelled")
        with TemporaryDirectory() as root:
            with self.assertRaises(SignalError) as caught:
                self.install(fixture, "luci-app-zerotier", root, cancel=cancel, fetch=fetch)
        self.assertEqual(caught.exception.code, "cancelled")
        self.assert_no_upload_or_simulation(fixture)

    def test_cancel_after_last_index_read_does_not_report_absence(self):
        fixture, cancel = RepositoryFixture(), Event()
        def read(raw, **kwargs):
            rows = fixture.read_index(raw, **kwargs)
            if raw == b"native-index:luci":
                cancel.set()
            return rows
        with TemporaryDirectory() as root, patch(OPTIONAL_MODULE + ".read_apk_index", side_effect=read):
            with self.assertRaises(SignalError) as cancelled:
                self.install(fixture, "luci-app-zerotier", root, cancel=cancel)
            self.assertEqual(cancelled.exception.code, "cancelled")
        self.assert_no_upload_or_simulation(fixture)

    def test_common_and_capture_do_not_parse_availability_or_probe_kernel(self):
        for package in ("tmux", "aircrack-ng"):
            fixture = RepositoryFixture()
            with self.subTest(package=package), TemporaryDirectory() as root, \
                    patch(OPTIONAL_MODULE + ".read_apk_index") as availability, \
                    patch("modules.capture_services.openwrt.apk_metadata.read_apk_index", side_effect=fixture.read_index):
                self.install(fixture, package, root)
            availability.assert_not_called()
            self.assertFalse(any("kernel" in name for name, _ in fixture.commands))
            self.assertFalse(any("/kmods/" in url for url in fixture.requested))
            self.assertIn("apk_install", [name for name, _ in fixture.commands])


if __name__ == "__main__":
    unittest.main()
