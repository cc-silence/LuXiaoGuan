"""Unavailable optional plugins differ from incomplete or failed index reads."""
import unittest
from modules.capture_services.openwrt.signal_manager import SignalError
from threading import Event
from types import SimpleNamespace
from unittest.mock import patch

from modules.capture_services.openwrt.optional_package_availability import (
    OptionalWebPackageUnavailable,
    ensure_optional_web_entries,
    ensure_optional_web_packages,
    run_optional_online,
)

MODULE = "modules.capture_services.openwrt.optional_package_availability"


class OptionalPackageAvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.indexes = {name: name.encode() for name in ("target", "base", "packages", "luci")}

    def test_absence_contains_exact_release_and_package(self):
        with self.assertRaises(OptionalWebPackageUnavailable) as caught:
            ensure_optional_web_entries(["luci-app-dnscrypt-proxy"], "25.12.6", [])
        self.assertEqual(caught.exception.release, "25.12.6")
        self.assertEqual(caught.exception.packages, ("luci-app-dnscrypt-proxy",))
        self.assertIn("25.12.6", str(caught.exception))
        self.assertIn("luci-app-dnscrypt-proxy", str(caught.exception))

    def test_existing_package_is_not_rejected(self):
        ensure_optional_web_entries(["luci-app-zerotier"], "23.05.5", ["luci-app-zerotier"])

    def test_common_capture_and_nonweb_other_roots_are_not_checked(self):
        with patch(MODULE + ".read_apk_index") as read:
            ensure_optional_web_packages(["iw", "curl", "aircrack-ng", "zerotier", "block-mount"], "25.12.6", {})
        read.assert_not_called()

    def test_all_feeds_are_read_before_absence_is_reported(self):
        with patch(MODULE + ".read_apk_index", return_value=[]) as read:
            with self.assertRaises(OptionalWebPackageUnavailable):
                ensure_optional_web_packages(["luci-app-zerotier"], "25.12.6", self.indexes)
        self.assertEqual(read.call_count, 4)

    def test_package_in_any_repository_is_accepted(self):
        with patch(MODULE + ".read_apk_index", side_effect=[[], [], [], [{"name": "luci-app-zerotier"}]]):
            ensure_optional_web_packages(["luci-app-zerotier"], "25.12.6", self.indexes)

    def test_missing_feed_is_unknown_not_unavailable(self):
        self.indexes.pop("luci")
        with patch(MODULE + ".read_apk_index") as read:
            with self.assertRaises(ValueError) as caught:
                ensure_optional_web_packages(["luci-app-zerotier"], "25.12.6", self.indexes)
        self.assertNotIsInstance(caught.exception, OptionalWebPackageUnavailable)
        read.assert_not_called()

    def test_parse_and_network_failures_are_preserved(self):
        for error in (ValueError("Invalid ADB block"), RuntimeError("Network timeout")):
            with self.subTest(error=error):
                with patch(MODULE + ".read_apk_index", side_effect=error):
                    with self.assertRaises(type(error)) as caught:
                        ensure_optional_web_packages(["luci-app-zerotier"], "25.12.6", self.indexes)
                self.assertIs(caught.exception, error)

    def test_cancelled_check_never_reports_absence(self):
        event = Event()
        event.set()
        with self.assertRaises(SignalError) as cancelled:
            ensure_optional_web_entries(["luci-app-zerotier"], "25.12.6", [], event)
        self.assertEqual(cancelled.exception.code, "cancelled")

    def test_cancellation_after_last_index_is_not_absence(self):
        event = Event()
        def read(*args, **kwargs):
            if args[0] == b"luci":
                event.set()
            return []
        with patch(MODULE + ".read_apk_index", side_effect=read):
            with self.assertRaises(SignalError) as cancelled:
                ensure_optional_web_packages(["luci-app-zerotier"], "25.12.6", self.indexes, event)
            self.assertEqual(cancelled.exception.code, "cancelled")

    def test_only_missing_selected_roots_are_reported_once(self):
        with self.assertRaises(OptionalWebPackageUnavailable) as caught:
            ensure_optional_web_entries(["luci-app-zerotier", "luci-app-zerotier", "luci-app-ttyd"],
                                        "25.12.6", ["luci-app-ttyd"])
        self.assertEqual(caught.exception.packages, ("luci-app-zerotier",))

    def test_empty_release_and_incomplete_policy_are_not_absence(self):
        for release, policy in (("", ("target", "base", "packages", "luci")),
                                ("25.12.6", ("base", "luci"))):
            with self.subTest(release=release, policy=policy):
                with self.assertRaises(ValueError) as caught:
                    ensure_optional_web_packages(["luci-app-zerotier"], release, self.indexes, expected_feeds=policy)
                self.assertNotIsInstance(caught.exception, OptionalWebPackageUnavailable)


class OptionalOnlineAvailabilityTests(unittest.TestCase):
    def setUp(self):
        self.device = SimpleNamespace(distribution="OpenWrt", version="25.12.6")
        self.wanted = ("luci-app-zerotier",)

    def error(self, code="transport", raw="Unknown package luci-app-zerotier"):
        from modules.capture_services.openwrt.signal_manager import SignalError
        from modules.capture_services.openwrt.package_manager import package_error_reason
        error = SignalError(code, "Install failed: " + package_error_reason(raw))
        error.package_diagnostic = raw
        return error

    def run_error(self, error, wanted=None, device=None):
        def online():
            raise error
        return run_optional_online(online, self.wanted if wanted is None else wanted,
                                   self.device if device is None else device)

    def test_native_unknown_package_requests_full_availability_check(self):
        from modules.capture_services.openwrt.signal_manager import SignalError
        error = self.error()
        with self.assertRaises(SignalError) as caught:
            self.run_error(error)
        self.assertEqual(caught.exception.code, "offline_retry")
        self.assertTrue(caught.exception.availability_check)
        self.assertEqual(caught.exception.package_diagnostic, error.package_diagnostic)
        self.assertIn("25.12.6", str(caught.exception))

    def test_existing_network_retry_and_cancel_keep_same_error(self):
        for code in ("offline_retry", "cancelled", "disconnected", "internal"):
            error = self.error(code)
            with self.subTest(code=code):
                with self.assertRaises(type(error)) as caught:
                    self.run_error(error)
                self.assertIs(caught.exception, error)

    def test_third_party_common_capture_and_mixed_roots_are_unchanged(self):
        cases = [(self.wanted, SimpleNamespace(distribution="Kwrt", version="25.12.6")),
                 (("iw",), self.device), (("aircrack-ng",), self.device),
                 (("luci-app-zerotier", "curl"), self.device)]
        for wanted, device in cases:
            with self.subTest(wanted=wanted, distribution=device.distribution):
                error = self.error()
                with self.assertRaises(type(error)) as caught:
                    self.run_error(error, wanted, device)
                self.assertIs(caught.exception, error)

    def test_signature_and_dependency_failures_are_not_retried(self):
        for raw in ("Unknown package; bad checksum", "unable to select packages", "conflicts with installed package"):
            with self.subTest(raw=raw):
                error = self.error(raw=raw)
                with self.assertRaises(type(error)) as caught:
                    self.run_error(error)
                self.assertIs(caught.exception, error)

    def test_success_keeps_return_value_and_calls_once(self):
        calls = []
        def online():
            calls.append(True)
            return "installed"
        self.assertEqual(run_optional_online(online, self.wanted, self.device), "installed")
        self.assertEqual(calls, [True])

    def test_unclassified_diagnostic_does_not_become_unknown_package(self):
        error = self.error()
        error.package_diagnostic = "Connection timed out"
        with self.assertRaises(type(error)) as caught:
            self.run_error(error)
        self.assertIs(caught.exception, error)


if __name__ == "__main__":
    unittest.main()
