"""Exact APK TUN preparation never borrows a nearby kernel build."""
from copy import deepcopy
import hashlib
import shutil
import subprocess
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch

from modules.capture_services.openwrt import apk_kernel_feed as kernel
from modules.capture_services.openwrt.apk_package_feed import ApkIndexes
from modules.capture_services.openwrt.signal_manager import SignalError


ARCH = "aarch64_cortex-a53"
ABI = "f0a7348f9cb959e1bf4d0447669b031e"
VERSION = "6.12.112~" + ABI + "-r1"
RUNNING = "6.12.112"
TUN_VERSION = "6.12.112-r1"
ROOT = "https://downloads.openwrt.org/releases/25.12.6/targets/mediatek/filogic/"
KMOD_PATH = "kmods/6.12.112-1-" + ABI + "/"
MARKER = "__LUXIAOGUAN_KERNEL_PACKAGES_END__"
INDEX = b"verified-kernel-index"


def snapshot(*rows):
    return "".join(name + "\t" + version + "\n" for name, version in rows) + MARKER + "\n"


class KernelFixture:
    def __init__(self):
        self.device = NS(version="25.12.6", distribution="OpenWrt", target="mediatek/filogic",
                         package_architecture=ARCH, package_manager="apk")
        self.indexes = ApkIndexes()
        self.indexes["target"] = b"native-target-index"
        self.indexes.base_urls["target"] = ROOT + "packages/"
        self.installed = snapshot(("kernel", VERSION))
        self.running = RUNNING
        self.commands, self.requests = [], []
        self.rows = {
            b"native-target-index": [dict(name="kernel", version=VERSION, architecture=ARCH)],
            INDEX: [dict(name="kmod-tun", version=TUN_VERSION, architecture=ARCH,
                         depends=[dict(name="kernel", version=VERSION, match=0)])],
        }
        self.objects = {
            ROOT + "sha256sums": (hashlib.sha256(INDEX).hexdigest() + " *" +
                                   KMOD_PATH + "packages.adb\n").encode(),
            ROOT + KMOD_PATH + "packages.adb": INDEX,
        }

    def stage(self, name, command, timeout, label):
        self.commands.append((name, command, timeout))
        if name == "apk_kernel_packages":
            return self.installed
        if name == "apk_running_kernel":
            return self.running
        raise AssertionError("Unexpected router command: " + name)

    def fetch(self, url, **kwargs):
        self.requests.append(url)
        if url not in self.objects:
            raise RuntimeError("HTTP 404: " + url)
        return self.objects[url]

    def read_index(self, raw, *, names=None, cancel_event=None):
        return deepcopy([row for row in self.rows[raw] if names is None or row["name"] in names])

    def prepare(self, wanted=("zerotier",), cancel=None, stage=None, fetch=None):
        with patch.object(kernel, "read_apk_index", side_effect=self.read_index):
            return kernel.prepare_tun_repository(wanted, self.device, self.indexes,
                stage or self.stage, fetch or self.fetch, cancel)


class InstalledKernelTests(unittest.TestCase):
    @unittest.skipUnless(shutil.which("awk"), "AWK is unavailable on this host")
    def test_actual_awk_rejects_duplicate_or_missing_record_fields(self):
        program = kernel._SNAPSHOT.split("awk '", 1)[1].split("' /lib/apk/db/installed", 1)[0]
        valid = "P:kernel\nV:" + VERSION + "\n\nP:kmod-tun\nV:" + TUN_VERSION + "\n"
        result = subprocess.run([shutil.which("awk"), program], input=valid, text=True,
                                capture_output=True, timeout=5, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout, "kernel\t" + VERSION + "\nkmod-tun\t" + TUN_VERSION + "\n")
        malformed = ("P:kernel\nP:kernel\nV:" + VERSION + "\n",
                     "P:kernel\nV:old\nV:" + VERSION + "\n", "P:kernel\n",
                     "V:" + VERSION + "\n", "P:kernel\nV:\n")
        for text in malformed:
            with self.subTest(text=text):
                result = subprocess.run([shutil.which("awk"), program], input=text, text=True,
                                        capture_output=True, timeout=5, check=False)
                self.assertNotEqual(result.returncode, 0)

    def test_complete_snapshot_preserves_full_versions(self):
        stage = Mock(return_value=snapshot(("kernel", VERSION), ("kmod-tun", TUN_VERSION)))
        self.assertEqual(kernel.installed_kernel(stage), {"kernel": VERSION, "kmod-tun": TUN_VERSION})
        self.assertEqual(stage.call_args.args[0], "apk_kernel_packages")
        self.assertIn("/lib/apk/db/installed", stage.call_args.args[1])
        self.assertLessEqual(stage.call_args.args[2], 30)

    def test_incomplete_duplicate_ambiguous_or_missing_kernel_fails(self):
        bad = ("", "kernel\t" + VERSION + "\n", MARKER + "\n", MARKER + "\n" + MARKER,
               snapshot(("kernel", VERSION), ("kernel", VERSION)),
               snapshot(("unrelated", "1")), snapshot(("kernel", "")),
               snapshot(("kernel", "bad version")), "kernel " + VERSION + "\n" + MARKER)
        for text in bad:
            with self.subTest(text=text), self.assertRaises(ValueError):
                kernel.installed_kernel(Mock(return_value=text))

    def test_cancelled_snapshot_never_becomes_an_empty_success(self):
        for after in (False, True):
            with self.subTest(after=after):
                cancel = Event()
                if not after:
                    cancel.set()
                def read(*args):
                    cancel.set()
                    return snapshot(("kernel", VERSION))
                stage = Mock(side_effect=read)
                with self.assertRaises(SignalError) as failure:
                    kernel.installed_kernel(stage, cancel)
                self.assertEqual(failure.exception.code, "cancelled")
                self.assertEqual(stage.call_count, int(after))

    def test_stage_runtime_failure_preserves_cancellation_or_original_error(self):
        for cancelled in (False, True):
            with self.subTest(cancelled=cancelled):
                cancel = Event()
                original = RuntimeError("remote stage failed")
                def fail(*args):
                    if cancelled:
                        cancel.set()
                    raise original
                if cancelled:
                    with self.assertRaises(SignalError) as result:
                        kernel.installed_kernel(fail, cancel)
                    self.assertEqual(result.exception.code, "cancelled")
                else:
                    with self.assertRaises(RuntimeError) as result:
                        kernel.installed_kernel(fail, cancel)
                    self.assertIs(result.exception, original)


class TunRepositoryPreparationTests(unittest.TestCase):
    def test_normal_capture_and_common_requests_do_not_probe_or_fetch(self):
        for wanted in (("tmux",), ("aircrack-ng", "iw"), ("ttyd",), ("luci-app-filebrowser",)):
            with self.subTest(wanted=wanted):
                fixture = KernelFixture()
                self.assertIsNone(fixture.prepare(wanted))
                self.assertEqual(fixture.commands, [])
                self.assertEqual(fixture.requests, [])

    def test_existing_tun_skips_running_kernel_and_module_download(self):
        fixture = KernelFixture()
        fixture.installed = snapshot(("kernel", VERSION), ("kmod-tun", TUN_VERSION))
        self.assertIsNone(fixture.prepare())
        self.assertEqual([row[0] for row in fixture.commands], ["apk_kernel_packages"])
        self.assertEqual(fixture.requests, [])
        self.assertNotIn("kmods", fixture.indexes)

    def test_exact_official_tun_is_prepared_for_raw_equal_masks_zero_and_one(self):
        for wanted in (("zerotier",), ("kmod-tun",)):
            for mask in (0, 1):
                with self.subTest(wanted=wanted, mask=mask):
                    fixture = KernelFixture()
                    fixture.rows[INDEX][0]["depends"][0]["match"] = mask
                    result = fixture.prepare(wanted)
                    self.assertEqual(result, kernel.TunRepository(VERSION, RUNNING, TUN_VERSION))
                    self.assertEqual(fixture.indexes["kmods"], INDEX)
                    self.assertEqual(fixture.indexes.base_urls["kmods"], ROOT + KMOD_PATH)
                    self.assertEqual(fixture.requests, [ROOT + "sha256sums", ROOT + KMOD_PATH + "packages.adb"])
                    self.assertEqual([row[0] for row in fixture.commands], ["apk_kernel_packages", "apk_running_kernel"])

    def test_unverified_firmware_never_looks_up_kernel_modules(self):
        for distribution, version in (("kwrt", "25.12.6"), ("OpenWrt", "SNAPSHOT"),
                                      ("OpenWrt", "25.12-SNAPSHOT"), ("OpenWrt", "25.12.0-rc1")):
            with self.subTest(distribution=distribution, version=version):
                fixture = KernelFixture()
                fixture.device.distribution, fixture.device.version = distribution, version
                with self.assertRaises(ValueError):
                    fixture.prepare()
                self.assertEqual(fixture.requests, [])
                self.assertNotIn("apk_running_kernel", [row[0] for row in fixture.commands])

    def test_incomplete_or_nonrunning_kernel_identity_does_not_fetch_modules(self):
        cases = (("6.12.112", RUNNING), ("6.12.112-r1", RUNNING),
                 (VERSION, "6.12.113"), (VERSION, "6.12.112-1"), (VERSION, ""))
        for version, running in cases:
            with self.subTest(version=version, running=running):
                fixture = KernelFixture()
                fixture.installed = snapshot(("kernel", version))
                fixture.running = running
                with self.assertRaises(ValueError):
                    fixture.prepare()
                self.assertEqual(fixture.requests, [])

    def test_target_metadata_must_match_full_kernel_and_architecture(self):
        for fault in ("missing_target", "missing_kernel", "duplicate_kernel", "version", "architecture"):
            with self.subTest(fault=fault):
                fixture = KernelFixture()
                rows = fixture.rows[b"native-target-index"]
                if fault == "missing_target":
                    del fixture.indexes["target"]
                elif fault == "missing_kernel":
                    rows.clear()
                elif fault == "duplicate_kernel":
                    rows.append(deepcopy(rows[0]))
                else:
                    rows[0][fault] = "different"
                with self.assertRaises(ValueError):
                    fixture.prepare()
                self.assertEqual(fixture.requests, [])
                self.assertNotIn("kmods", fixture.indexes)

    def test_selected_target_source_cannot_cross_release_or_platform(self):
        for selected in (ROOT.replace("25.12.6", "25.12.0") + "packages/",
                         ROOT.replace("mediatek/filogic", "ramips/mt7621") + "packages/",
                         "https://third-party.invalid/packages/"):
            with self.subTest(selected=selected):
                fixture = KernelFixture()
                fixture.indexes.base_urls["target"] = selected
                with self.assertRaises(ValueError):
                    fixture.prepare()
                self.assertEqual(fixture.requests, [])

    def test_archive_target_keeps_the_same_exact_release_and_kernel_path(self):
        fixture = KernelFixture()
        archive_root = ROOT.replace("downloads.openwrt.org", "archive.openwrt.org")
        fixture.indexes.base_urls["target"] = archive_root + "packages/"
        fixture.objects = {url.replace(ROOT, archive_root): raw for url, raw in fixture.objects.items()}
        fixture.prepare()
        self.assertEqual(fixture.requests, [archive_root + "sha256sums", archive_root + KMOD_PATH + "packages.adb"])
        self.assertEqual(fixture.indexes.base_urls["kmods"], archive_root + KMOD_PATH)

    def test_missing_conflicting_or_wrong_abi_checksum_is_rejected(self):
        for fault in ("missing", "other_abi", "invalid_digest", "conflict", "wrong_bytes"):
            with self.subTest(fault=fault):
                fixture = KernelFixture()
                key = ROOT + "sha256sums"
                if fault == "missing":
                    fixture.objects[key] = b""
                elif fault == "other_abi":
                    fixture.objects[key] = fixture.objects[key].replace(ABI.encode(), b"a" * 32)
                elif fault == "invalid_digest":
                    fixture.objects[key] = b"not-a-digest *" + (KMOD_PATH + "packages.adb\n").encode()
                elif fault == "conflict":
                    fixture.objects[key] += ("0" * 64 + " *" + KMOD_PATH + "packages.adb\n").encode()
                else:
                    fixture.objects[ROOT + KMOD_PATH + "packages.adb"] = b"corrupt"
                with self.assertRaises(ValueError):
                    fixture.prepare()
                self.assertNotIn("kmods", fixture.indexes)

    def test_tun_architecture_and_exact_kernel_dependency_are_required(self):
        for fault in ("absent", "duplicate", "architecture", "kernel", "version", "operator", "extra_dependency"):
            with self.subTest(fault=fault):
                fixture = KernelFixture()
                rows = fixture.rows[INDEX]
                if fault == "absent":
                    rows.clear()
                elif fault == "duplicate":
                    rows.append(deepcopy(rows[0]))
                elif fault == "architecture":
                    rows[0]["architecture"] = "x86_64"
                elif fault in ("kernel", "version", "operator"):
                    field, value = {"kernel": ("name", "libc"), "version": ("version", VERSION.replace(ABI, "a" * 32)),
                                    "operator": ("match", 7)}[fault]
                    rows[0]["depends"][0][field] = value
                else:
                    rows[0]["depends"].append(dict(name="other", version="", match=0))
                with self.assertRaises(ValueError):
                    fixture.prepare()
                self.assertNotIn("kmods", fixture.indexes)

    def test_network_failures_are_not_reported_as_missing_module_success(self):
        for url in (ROOT + "sha256sums", ROOT + KMOD_PATH + "packages.adb"):
            with self.subTest(url=url):
                fixture = KernelFixture()
                original = fixture.fetch
                def fetch(current, **kwargs):
                    if current == url:
                        raise RuntimeError("network unavailable")
                    return original(current, **kwargs)
                with self.assertRaisesRegex(RuntimeError, "network unavailable"):
                    fixture.prepare(fetch=fetch)
                self.assertNotIn("kmods", fixture.indexes)

    def test_cancel_during_probe_or_network_read_keeps_cancelled_outcome(self):
        steps = ("apk_kernel_packages", "apk_running_kernel", ROOT + "sha256sums", ROOT + KMOD_PATH + "packages.adb")
        for step in steps:
            with self.subTest(step=step):
                fixture = KernelFixture()
                cancel = Event()
                def stage(name, *args):
                    output = fixture.stage(name, *args)
                    if name == step:
                        cancel.set()
                    return output
                def fetch(url, **kwargs):
                    output = fixture.fetch(url, **kwargs)
                    if url == step:
                        cancel.set()
                    return output
                with self.assertRaises(SignalError) as failure:
                    fixture.prepare(cancel=cancel, stage=stage, fetch=fetch)
                self.assertEqual(failure.exception.code, "cancelled")
                self.assertNotIn("kmods", fixture.indexes)

    def test_cancelled_fetch_or_decoder_exception_preserves_cancelled_status(self):
        for phase in ("fetch", "target_decoder", "module_decoder"):
            with self.subTest(phase=phase):
                fixture = KernelFixture()
                cancel = Event()
                original_read = fixture.read_index
                def read(raw, **kwargs):
                    if phase == "target_decoder" and raw == b"native-target-index" or phase == "module_decoder" and raw == INDEX:
                        cancel.set()
                        raise RuntimeError("decoder cancelled")
                    return original_read(raw, **kwargs)
                fixture.read_index = read
                def fetch(url, **kwargs):
                    if phase == "fetch":
                        cancel.set()
                        raise RuntimeError("request cancelled")
                    return fixture.fetch(url, **kwargs)
                with self.assertRaises(SignalError) as failure:
                    fixture.prepare(cancel=cancel, fetch=fetch)
                self.assertEqual(failure.exception.code, "cancelled")
                self.assertNotIn("kmods", fixture.indexes)


class TunRepositoryGuardTests(unittest.TestCase):
    def repository(self):
        return kernel.TunRepository(VERSION, RUNNING, TUN_VERSION)

    def test_native_plan_accepts_only_verified_tun_and_regular_packages(self):
        self.repository().verify_plan((("libc-extra", "1"), ("kmod-tun", TUN_VERSION), ("zerotier", "1")))
        for name, version in (("kernel", VERSION), ("kmod-mac80211", "1"), ("kmod-tun", "other")):
            with self.subTest(name=name), self.assertRaises(ValueError):
                self.repository().verify_plan(((name, version),))

    def test_still_matching_live_device_is_accepted_before_install(self):
        fixture = KernelFixture()
        self.repository().verify_device(fixture.stage)
        self.assertEqual([row[0] for row in fixture.commands], ["apk_kernel_packages", "apk_running_kernel"])

    def test_kernel_tun_or_running_identity_changes_stop_install(self):
        for fault in ("kernel", "tun", "running"):
            with self.subTest(fault=fault):
                fixture = KernelFixture()
                if fault == "kernel":
                    fixture.installed = snapshot(("kernel", VERSION.replace(ABI, "a" * 32)))
                elif fault == "tun":
                    fixture.installed = snapshot(("kernel", VERSION), ("kmod-tun", TUN_VERSION))
                else:
                    fixture.running = "6.12.113"
                with self.assertRaises(ValueError):
                    self.repository().verify_device(fixture.stage)

    def test_guard_cancellation_never_turns_into_an_identity_mismatch(self):
        cancel = Event()
        cancel.set()
        stage = Mock()
        with self.assertRaises(SignalError) as failure:
            self.repository().verify_device(stage, cancel)
        self.assertEqual(failure.exception.code, "cancelled")
        stage.assert_not_called()


if __name__ == "__main__":
    unittest.main()
