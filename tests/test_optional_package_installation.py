"""Optional plugin availability stays honest through the installation service."""
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from modules.capture_services.openwrt.dependency_batch_install import install_packages
from modules.capture_services.openwrt.dependency_manager import OpenWrtDependencyManager
from modules.capture_services.openwrt.models import DependencyInfo, DependencyState
from modules.capture_services.openwrt.optional_package_availability import OptionalWebPackageUnavailable
from modules.capture_services.openwrt.signal_manager import SignalError
from modules.capture_services.openwrt import signal_package_feed as feed


class OptionalPackageInstallationTests(unittest.TestCase):
    def setUp(self):
        self.device = SimpleNamespace(distribution="OpenWrt", version="23.05.5", package_manager="opkg")
        self.profile = SimpleNamespace(release="23.05.5", package_arch="aarch64_cortex-a53", compatibility_trial="")
        self.package = "luci-app-zerotier"
        self.cancel = Event()
        self.messages = []

    def computer(self, folder):
        return feed._download_profile_packages(self.profile, set(), folder, Mock(), self.cancel,
                                               (self.package,), self.tell, None)

    def tell(self, message, level):
        self.messages.append((message, level))

    def manager(self, error):
        runner = SimpleNamespace(ssh_client=None)
        manager = OpenWrtDependencyManager(runner)
        manager._install_online = Mock(side_effect=error)
        state = DependencyInfo("other_zerotier_ui", "Plugin", DependencyState.MISSING, (self.package,))
        return manager, lambda **_: (state,)

    def unknown_error(self):
        from modules.capture_services.openwrt.package_manager import package_error_reason
        error = SignalError("transport", package_error_reason("Unknown package"))
        error.package_diagnostic = "Unknown package luci-app-zerotier"
        return error

    def test_opkg_full_read_absence_includes_exact_version_and_never_downloads(self):
        with TemporaryDirectory() as folder, patch.object(feed, "fetch_index", return_value={}) as read, \
                patch.object(feed, "_verify_and_store") as store:
            with self.assertRaises(OptionalWebPackageUnavailable) as caught:
                self.computer(folder)
        self.assertIn("23.05.5", str(caught.exception))
        self.assertIn(self.package, str(caught.exception))
        self.assertTrue(read.call_args.kwargs["require_complete"])
        store.assert_not_called()

    def test_opkg_index_download_error_is_not_reported_as_absence(self):
        original = RuntimeError("Unable to read complete official feed: network timed out")
        with TemporaryDirectory() as folder, patch.object(feed, "fetch_index", side_effect=original):
            with self.assertRaises(RuntimeError) as caught:
                self.computer(folder)
        self.assertIs(caught.exception, original)
        self.assertNotIsInstance(caught.exception, OptionalWebPackageUnavailable)

    def test_opkg_cancel_after_read_does_not_report_absence(self):
        def read(*args, **kwargs):
            self.cancel.set()
            return {}
        with TemporaryDirectory() as folder, patch.object(feed, "fetch_index", side_effect=read):
            with self.assertRaises(SignalError) as cancelled:
                self.computer(folder)
            self.assertEqual(cancelled.exception.code, "cancelled")

    def test_batch_unknown_package_reaches_complete_read_and_correct_final_message(self):
        manager, checked = self.manager(self.unknown_error())
        self.device.package_architecture = "aarch64_cortex-a53"
        manager._execute_stage = Mock(return_value="libc - 1.2.4-1\n")
        manager._execute = Mock(return_value="")
        with TemporaryDirectory() as folder, patch.object(feed, "fetch_index", return_value={}):
            with self.assertRaises(SignalError) as caught:
                install_packages(manager, checked, self.device, folder, False, self.cancel,
                                 self.tell, uploader=Mock(), allow_local_bundle=False)
        manager._install_online.assert_called_once()
        self.assertEqual(caught.exception.code, "partial_install")
        self.assertIn("23.05.5", str(caught.exception))
        self.assertIn(self.package, str(caught.exception))
        self.assertIn("官方软件源暂未提供", str(caught.exception))
        self.assertTrue(any("完整核对" in text for text, _ in self.messages))
        self.assertFalse(any("联网路线失败" in text for text, _ in self.messages))
        self.assertIn("Unknown package", caught.exception.package_diagnostic)

    def test_24100_proxy_route_final_message_leads_with_official_absence(self):
        for package, label in (("luci-app-dnscrypt-proxy", "DNSCrypt"),
                               ("luci-app-zerotier", "ZeroTier")):
            with self.subTest(package=package), TemporaryDirectory() as folder:
                self.package = package
                self.device.version = "24.10.0"
                self.device.package_architecture = "mipsel_24kc"
                skipped = SignalError("offline_retry", "Proxy route selected")
                skipped.route_skipped = True
                manager, checked = self.manager(skipped)
                manager._execute_stage = Mock(return_value="libc - 1.2.5-r1\n")
                manager._execute = Mock(return_value="")
                with patch.object(feed, "fetch_index", return_value={}):
                    with self.assertRaises(SignalError) as caught:
                        install_packages(manager, checked, self.device, folder, False,
                                         self.cancel, self.tell, uploader=Mock(),
                                         allow_local_bundle=False)
                text = str(caught.exception)
                self.assertTrue(text.startswith("当前系统版本 OpenWrt 24.10.0"))
                self.assertIn(label + " 网页配置插件", text)
                self.assertIn(package, text)
                self.assertIn("官方软件源暂未提供", text)
                self.assertIn("服务本体是否已安装", text)
                self.assertEqual(caught.exception.code, "partial_install")

    def test_absent_optional_root_does_not_prevent_other_independent_root(self):
        manager, _ = self.manager(self.unknown_error())
        self.device.package_architecture = "aarch64_cortex-a53"
        missing = DependencyInfo("other_zerotier_ui", "Plugin", DependencyState.MISSING, (self.package,))
        another = DependencyInfo("other_files", "Files", DependencyState.MISSING, ("luci-app-filebrowser",))
        checked = lambda **_: (missing, another)
        manager._execute_stage = Mock(return_value="libc - 1.2.4-1\n")
        manager._execute = Mock(return_value="")
        with TemporaryDirectory() as folder, patch.object(feed, "fetch_index", return_value={}):
            with self.assertRaises(SignalError) as caught:
                install_packages(manager, checked, self.device, folder, False, self.cancel,
                                 self.tell, uploader=Mock(), allow_local_bundle=False)
        self.assertEqual(manager._install_online.call_count, 2)
        self.assertEqual(caught.exception.code, "partial_install")
        self.assertIn(self.package, str(caught.exception))
        self.assertIn("luci-app-filebrowser", str(caught.exception))

    def test_real_apk_manager_preserves_unavailable_error_type(self):
        from modules.capture_services.openwrt import apk_package_feed as apk_feed
        from tests.test_apk_target_repository import DEVICE, RepositoryFixture
        fixture = RepositoryFixture()
        manager = OpenWrtDependencyManager(SimpleNamespace(ssh_client=None))
        manager._execute = Mock(return_value="")
        manager._execute_stage = Mock(return_value="")
        with TemporaryDirectory() as folder, \
                patch.object(apk_feed, "fetch_bytes", side_effect=fixture.fetch), \
                patch("modules.capture_services.openwrt.apk_offline.ApkOfflineInstaller.__init__", autospec=True) as init:
            # Keep the real manager wrapper while injecting a deterministic installer.
            def configure(installer, stage, **kwargs):
                installer.stage = stage
                installer.tell = kwargs.get("tell")
                installer.uploader = kwargs.get("uploader")
                installer.fetch = fixture.fetch
                installer.space_check = kwargs.get("space_check")
                installer.cleanup_execute = kwargs.get("cleanup_execute")
                installer.package_lookup = None
            init.side_effect = configure
            with patch("modules.capture_services.openwrt.optional_package_availability.read_apk_index", side_effect=fixture.read_index):
                with self.assertRaises(OptionalWebPackageUnavailable) as caught:
                    manager._install_offline((self.package,), DEVICE, folder, False,
                                             self.cancel, self.tell, uploader=Mock())
        self.assertEqual(caught.exception.code, "environment")
        self.assertIn("25.12.6", str(caught.exception))

    def test_batch_network_failure_during_confirmation_stays_network_error(self):
        manager, checked = self.manager(self.unknown_error())
        original = RuntimeError("Official feed network timeout")
        manager._install_offline = Mock(side_effect=original)
        with self.assertRaises(RuntimeError) as caught:
            install_packages(manager, checked, self.device, None, False, self.cancel,
                             self.tell, allow_local_bundle=False)
        self.assertIs(caught.exception, original)
        self.assertNotIn("暂未提供", str(caught.exception))

    def test_batch_cancelled_online_does_not_try_computer_route(self):
        original = SignalError("cancelled", "Cancelled")
        manager, checked = self.manager(original)
        manager._install_offline = Mock()
        with self.assertRaises(SignalError) as caught:
            install_packages(manager, checked, self.device, None, False, self.cancel,
                             self.tell, allow_local_bundle=False)
        self.assertIs(caught.exception, original)
        manager._install_offline.assert_not_called()

    def test_existing_optional_plugin_still_resolves_and_downloads(self):
        index = {self.package: object()}
        with TemporaryDirectory() as folder, patch.object(feed, "fetch_index", return_value=index), \
                patch.object(feed, "resolve_closure", return_value=["resolved"]) as resolve, \
                patch.object(feed, "_verify_and_store", return_value=["file.ipk"]) as store:
            self.assertEqual(self.computer(folder), ["file.ipk"])
        resolve.assert_called_once()
        store.assert_called_once()


if __name__ == "__main__":
    unittest.main()
