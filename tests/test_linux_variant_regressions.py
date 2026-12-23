"""Regressions for the Mint/Debian channel-split review fixes.

Covers runtime admission per variant, legacy GitHub channel sync,
publish/accept variant reconciliation, signed/baseline/catalog variant
consistency, damaged-baseline degradation, firewall partial-rule repair
and download/install variant re-checks.
"""
import hashlib
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace as NS
import unittest
from unittest.mock import Mock, patch
import zipfile

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from modules.app_update_services import linux_catalog, linux_full_package
from modules.app_update_services.catalog import BASELINE, parse_catalog
from modules.app_update_services.linux_install_plan import plan as install_plan
from modules.app_update_services.manifest import Release, canonical
from modules.platform_services import linux_firewall
from modules.platform_services.linux_recovery_launcher import LAUNCHER, SCRIPT
from modules.platform_services.linux_update_admission import (
    ADMISSION, NATIVE_MODULES, runtime_error)
from scripts import linux_release_layout as layout
from scripts.linux_variants import archive_variant
from tests import test_linux_release_layout as layout_fixtures

VERSION = "1.0.21_alpha"
PRIMARY = b"\x7fELF\x02\x01\x01" + b"\0" * 9 + b"\x03\x00\x3e\x00" + b"fixture"


def elf_bytes():
    value = bytearray(64)
    value[:7] = b"\x7fELF\x02\x01\x01"
    value[16:18] = (3).to_bytes(2, "little")
    value[18:20] = (62).to_bytes(2, "little")
    return bytes(value) + b"synthetic; never executed"


def build_archive(root, *, tag="linux_debian-x64", baseline_variant="linux_debian",
                  channel_platform="linux_debian-x64", admission_variant="linux_debian",
                  version=VERSION):
    """A minimal verifiable Linux package ZIP with chosen identity fields."""
    package = Path(root) / "package"
    package.mkdir(parents=True, exist_ok=True)
    values = {
        layout.LAUNCHER: layout.SCRIPT, "LuXiaoGuan": elf_bytes(),
        "resources/base_library.zip": b"synthetic python archive",
        "resources/libpython3.10.so.1.0": b"synthetic python runtime",
        "bin/router_terminal/libroutermanager_terminal.so": elf_bytes(),
        "bin/crack_password.txt": b"default-password\n",
        "themes/dark.qss": b"dark", "themes/light.qss": b"light",
        "images/icons/app-router.png": b"icon",
        "bin/tools/scripts/hcx_autocap.sh": b"#!/bin/sh\n",
        "bin/tools/openwrt_base/base.zip": (
            Path(__file__).resolve().parents[1]
            / "tools/openwrt_base/base.zip").read_bytes(),
    }
    from modules.app_update_services.config import default_update_config
    admission = dict(schema=1, platform="linux-x64", protocol=1,
                     native_checks_passed=True, modules=list(NATIVE_MODULES))
    if admission_variant is not None:
        admission["variant"] = admission_variant
    values[ADMISSION] = json.dumps(admission).encode()
    values["resources/app-update-channel.json"] = canonical(
        default_update_config(channel_platform))
    for name, data in values.items():
        path = package / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
        path.chmod(0o755 if name in {"LuXiaoGuan",
                                     "bin/router_terminal/libroutermanager_terminal.so",
                                     layout.LAUNCHER} else 0o644)
    archive = Path(root) / ("LuXiaoGuan_v" + version + "_" + tag + "_20261223_120000.zip")
    with layout_fixtures.modes():
        layout.write_baseline(
            package, version,
            baseline_variant if baseline_variant is not None else "linux_debian")
        if baseline_variant is None:
            baseline_path = package / BASELINE
            baseline = json.loads(baseline_path.read_bytes())
            del baseline["variant"]
            baseline_path.write_bytes(canonical(baseline))
            baseline_path.chmod(0o644)
        layout.make_zip(package, archive, version)
    return archive


class AdmissionTests(unittest.TestCase):
    def test_mint_package_admitted_on_mint_with_build_python(self):
        for version_id in ("21", "21.3", "22", "22.1"):
            with self.subTest(version_id=version_id):
                self.assertEqual(runtime_error(
                    "Linux", {"ID": "linuxmint", "VERSION_ID": version_id},
                    (3, 10, 12), "linux_mint"), "")

    def test_mint_package_rejected_off_mint_or_old_python(self):
        cases = [
            ({"ID": "debian", "VERSION_ID": "12"}, (3, 10, 22)),
            ({"ID": "linuxmint", "VERSION_ID": "20.3"}, (3, 10, 12)),
            ({"ID": "linuxmint", "VERSION_ID": "23"}, (3, 10, 12)),
            ({"ID": "ubuntu", "VERSION_ID": "22.04"}, (3, 10, 12)),
            ({"ID": "linuxmint", "VERSION_ID": "21.3"}, (3, 10, 11)),
            ({"ID": "linuxmint", "VERSION_ID": "21.3"}, (3, 12, 3)),
        ]
        for release, python in cases:
            with self.subTest(release=release, python=python):
                self.assertTrue(runtime_error("Linux", release, python, "linux_mint"))

    def test_debian_rules_unchanged(self):
        self.assertEqual(runtime_error(
            "Linux", {"ID": "debian", "VERSION_ID": "12"}, (3, 10, 22),
            "linux_debian"), "")
        self.assertEqual(runtime_error(
            "Linux", {"ID": "debian", "VERSION_ID": "13"}, (3, 13, 5),
            "linux_debian"), "")
        self.assertTrue(runtime_error(
            "Linux", {"ID": "debian", "VERSION_ID": "12"}, (3, 10, 12),
            "linux_debian"))
        self.assertTrue(runtime_error(
            "Linux", {"ID": "linuxmint", "VERSION_ID": "22"}, (3, 10, 22),
            "linux_debian"))
        self.assertTrue(runtime_error(
            "Windows", {}, (3, 10, 22), "linux_debian"))
        self.assertTrue(runtime_error(
            "Linux", {"ID": "debian", "VERSION_ID": "12"}, (3, 10, 22),
            "linux_debian", has_pidfd=False))

    @unittest.skipUnless(sys.platform.startswith("linux"), "Linux admission")
    def test_unavailable_reason_uses_package_baseline_variant(self):
        from modules.platform_services import linux_update_admission as admission
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            root.chmod(0o755)
            (root / "resources").mkdir()
            (root / BASELINE).write_text(json.dumps(
                {"variant": "linux_mint", "version": "1.0.0"}), encoding="utf-8")
            (root / ADMISSION).write_text(json.dumps(dict(
                schema=1, platform="linux-x64", variant="linux_mint", protocol=1,
                native_checks_passed=True, modules=list(NATIVE_MODULES))),
                encoding="utf-8")
            (root / ADMISSION).chmod(0o644)
            launcher = root / LAUNCHER
            launcher.write_bytes(SCRIPT)
            launcher.chmod(0o755)

            def reason(release, python=(3, 10, 12)):
                with patch.object(admission.sys, "frozen", True, create=True), \
                        patch.object(admission.platform, "system", return_value="Linux"), \
                        patch.object(admission.platform, "freedesktop_os_release",
                                     return_value=release), \
                        patch.object(admission.sys, "version_info", python):
                    return admission.unavailable_reason(root)

            self.assertEqual(reason({"ID": "linuxmint", "VERSION_ID": "21.3"}), "")
            self.assertIn("Mint", reason({"ID": "debian", "VERSION_ID": "12"},
                                          (3, 10, 22)))
            # Admission record disagreeing with the baseline is rejected.
            record = json.loads((root / ADMISSION).read_text(encoding="utf-8"))
            record["variant"] = "linux_debian"
            (root / ADMISSION).write_text(json.dumps(record), encoding="utf-8")
            (root / ADMISSION).chmod(0o644)
            self.assertTrue(reason({"ID": "linuxmint", "VERSION_ID": "22"}))


class CheckerBaselineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        try:
            from PySide6.QtWidgets import QApplication
        except ImportError:
            raise unittest.SkipTest("PySide6 unavailable")
        cls.app = QApplication.instance() or QApplication([])

    def checker(self, baseline_bytes):
        from modules.app_update_services import checker as checker_module
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        (root / "resources").mkdir()
        (root / "cfg").mkdir()
        if baseline_bytes is not None:
            (root / "resources/app-update-baseline.json").write_bytes(baseline_bytes)
        with patch.object(checker_module, "package_unavailable_reason",
                          return_value=""), \
                patch.object(checker_module, "require_package_platform",
                             return_value="linux-x64"):
            return checker_module.UpdateChecker("1.0.9", root / "cfg/x.json")

    def test_corrupt_baseline_degrades_without_crashing_or_network(self):
        for raw in (b"{not json", b"[1,2]", b"x" * (8 * 1024 * 1024 + 1),
                    json.dumps({"version": "1.0.9",
                                "resource_revision": "x"}).encode()):
            with self.subTest(raw=raw[:20]):
                checker = self.checker(raw)
                errors = []
                checker.failed.connect(lambda message, manual: errors.append(message))
                self.assertFalse(checker.check(manual=True))
                self.assertEqual(len(errors), 1)
                self.assertIn("baseline", errors[0])
                self.assertIsNone(checker._manager)

    def test_invalid_variant_stops_checking_missing_variant_is_debian(self):
        checker = self.checker(json.dumps(
            {"version": "1.0.9", "variant": "linux_other"}).encode())
        errors = []
        checker.failed.connect(lambda message, manual: errors.append(message))
        self.assertFalse(checker.check(manual=True))
        self.assertEqual(len(errors), 1)
        checker = self.checker(json.dumps({"version": "1.0.9"}).encode())
        self.assertEqual(checker._linux_variant, "linux_debian")
        self.assertEqual(checker._baseline_error, "")
        checker = self.checker(json.dumps(
            {"version": "1.0.8", "variant": "linux_mint"}).encode())
        self.assertEqual(checker._linux_variant, "linux_mint")
        self.assertEqual(checker._baseline_error, "")


def full_package_archive(baseline_variant):
    contents = {"LuXiaoGuan": PRIMARY, "resources/lib.so": b"library"}
    entries = []
    for path, data in contents.items():
        sha = hashlib.sha256(data).hexdigest()
        entries.append(dict(path=path, kind="file",
                            mode=0o755 if path == "LuXiaoGuan" else 0o644,
                            sha256=sha, size=len(data),
                            blob_sha256=sha, blob_size=len(data)))
    baseline = dict(schema=2, product="RouterManager", platform="linux-x64",
                    version=VERSION, files=entries, retired=[], migrations=[])
    if baseline_variant is not None:
        baseline["variant"] = baseline_variant
    members = [(name, data, stat.S_IFREG | (0o755 if name == "LuXiaoGuan" else 0o644))
               for name, data in contents.items()]
    members.append((LAUNCHER, SCRIPT, stat.S_IFREG | 0o755))
    members.append((BASELINE, canonical(baseline), stat.S_IFREG | 0o644))
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as zipped:
        for name, data, mode in members:
            info = zipfile.ZipInfo("LuXiaoGuan/" + name)
            info.create_system = 3
            info.external_attr = mode << 16
            zipped.writestr(info, data)
    return output.getvalue()


def release_for(raw, variant=""):
    return Release(version=VERSION, notes="",
                   url="https://example.invalid/files/linux-x64/package.zip",
                   sha256=hashlib.sha256(raw).hexdigest(), size=len(raw),
                   published_at="2026-12-23T12:00:00+08:00",
                   platform="linux-x64", variant=variant)


class FullPackageVariantTests(unittest.TestCase):
    def inventory(self, baseline_variant, signed_variant):
        raw = full_package_archive(baseline_variant)
        return linux_full_package.inventory(
            io.BytesIO(raw), release_for(raw, signed_variant))

    def test_unsigned_variant_only_allows_legacy_or_debian_baseline(self):
        self.assertEqual(self.inventory(None, "")["variant"], "linux_debian")
        self.assertEqual(
            self.inventory("linux_debian", "")["variant"], "linux_debian")
        with self.assertRaisesRegex(ValueError, "variant"):
            self.inventory("linux_mint", "")

    def test_signed_variant_must_match_baseline(self):
        self.assertEqual(
            self.inventory("linux_mint", "linux_mint")["variant"], "linux_mint")
        for baseline, signed in (("linux_debian", "linux_mint"),
                                 ("linux_mint", "linux_debian"),
                                 (None, "linux_mint"),
                                 ("linux_other", "linux_debian")):
            with self.subTest(baseline=baseline, signed=signed):
                with self.assertRaisesRegex(ValueError, "variant"):
                    self.inventory(baseline, signed)


def catalog_dict(variant, version="1.0.22"):
    sha = hashlib.sha256(PRIMARY).hexdigest()
    catalog = dict(
        schema=2, product="RouterManager", platform="linux-x64",
        version=version, resource_revision=0,
        files=[dict(path="LuXiaoGuan", kind="file", mode=0o755, sha256=sha,
                    size=len(PRIMARY), blob_sha256=sha, blob_size=len(PRIMARY))],
        retired=[], migrations=[],
        history=[dict(version=version, notes="",
                      published_at="2026-12-23T12:00:00+08:00",
                      resource_revision=0)])
    if variant is not None:
        catalog["variant"] = variant
    return catalog


class CatalogVariantTests(unittest.TestCase):
    def parse(self, catalog_variant, signed_variant):
        data = canonical(catalog_dict(catalog_variant))
        release = Release(
            version="1.0.22", notes="",
            url="https://example.invalid/files/linux-x64/package.zip",
            sha256="a" * 64, size=7,
            published_at="2026-12-23T12:00:00+08:00", platform="linux-x64",
            catalog_url="https://example.invalid/catalog/x.json",
            catalog_sha256=hashlib.sha256(data).hexdigest(),
            catalog_size=len(data), variant=signed_variant)
        return parse_catalog(data, release)

    def test_catalog_variant_must_match_signed_variant(self):
        self.assertEqual(self.parse(None, "")["version"], "1.0.22")
        self.assertEqual(
            self.parse("linux_mint", "linux_mint")["variant"], "linux_mint")
        for catalog, signed in (("linux_mint", ""), ("linux_mint", "linux_debian"),
                                (None, "linux_mint"), ("linux_other", ""),
                                (["linux_mint"], "linux_mint")):
            with self.subTest(catalog=catalog, signed=signed):
                with self.assertRaisesRegex(ValueError, "variant"):
                    self.parse(catalog, signed)


class InstallPlanVariantTests(unittest.TestCase):
    def fake_files(self, old_catalog):
        raw = canonical(old_catalog)
        entry = old_catalog["files"][0]
        state = dict(kind="file", sha256=entry["sha256"], size=entry["size"],
                     mode=entry["mode"])
        baseline_state = dict(kind="file",
                              sha256=hashlib.sha256(raw).hexdigest(),
                              size=len(raw), mode=0o644)
        files = Mock()
        files.state.side_effect = lambda path, check=None, **kw: (
            baseline_state if path == BASELINE else state)
        files.read_bytes.return_value = raw
        return files

    def test_plan_rejects_cross_variant_and_invalid_variant(self):
        old = catalog_dict("linux_mint", version="1.0.21")
        with self.assertRaisesRegex(ValueError, "variant"):
            install_plan(self.fake_files(old), catalog_dict("linux_debian"))
        with self.assertRaisesRegex(ValueError, "variant"):
            install_plan(self.fake_files(old), catalog_dict("linux_other"))
        result = install_plan(self.fake_files(old), catalog_dict("linux_mint"))
        self.assertEqual(result["conflicts"], [])


@unittest.skipUnless(sys.platform.startswith("linux"), "Linux download layers")
class DownloadVariantTests(unittest.TestCase):
    def installed_root(self, variant):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        root.chmod(0o755)
        (root / "resources").mkdir()
        (root / BASELINE).write_text(json.dumps(
            {"variant": variant, "version": "1.0.21"}), encoding="utf-8")
        return root

    def test_full_package_download_rechecks_installed_variant(self):
        from modules.app_update_services import linux_full_package_transfer as transfer
        worker = NS(root=self.installed_root("linux_debian"), manifest=b"x",
                    cancel_event=threading.Event(), channels=[],
                    progress=Mock())
        release = NS(platform="linux-x64", variant="linux_mint",
                     catalog_url="", version="1.0.22", sha256="a" * 64, size=7)
        with patch.object(transfer, "verify_manifest", return_value=release):
            with self.assertRaisesRegex(ValueError, "variant"):
                transfer.download(worker)

    def test_incremental_download_rechecks_installed_variant(self):
        from modules.app_update_services import linux_download
        worker = NS(root=self.installed_root("linux_mint"), manifest=b"x",
                    catalog=catalog_dict("linux_debian"),
                    cancel_event=threading.Event(), channels=[],
                    progress=Mock())
        release = NS(platform="linux-x64", variant="linux_debian",
                     catalog_url="https://example.invalid/catalog/x.json",
                     version="1.0.22")
        with patch.object(linux_download, "verify_manifest", return_value=release), \
                patch.object(linux_download, "parse_catalog"):
            with self.assertRaisesRegex(ValueError, "variant"):
                linux_download.download(worker, {"files": [], "download_bytes": 0})


class FirewallPartialRuleTests(unittest.TestCase):
    def status(self, present):
        lines = ["Status: active",
                 "Default: deny (incoming), deny (outgoing), deny (routed)"]
        for rule in linux_firewall.RULES[:present]:
            lines.append("Anywhere ALLOW OUT Anywhere # " + rule[-1])
        return "\n".join(lines) + "\n"

    def test_partial_rules_are_not_ready_and_only_missing_are_added(self):
        status = self.status(3)
        with patch.object(linux_firewall, "is_linux_firewall_applicable",
                          return_value=True), \
                patch.object(linux_firewall, "_ufw_path", return_value="/usr/sbin/ufw"), \
                patch.object(linux_firewall, "ufw_status_text", return_value=status):
            self.assertFalse(linux_firewall.persistent_allow_rules_ready([]))
        run = Mock(return_value=Mock(returncode=0, stdout=b"Rule added\n"))
        with patch.object(linux_firewall, "is_linux_firewall_applicable",
                          return_value=True), \
                patch.object(linux_firewall, "_ufw_path", return_value="/usr/sbin/ufw"), \
                patch.object(linux_firewall, "ufw_status_text", return_value=status), \
                patch.object(linux_firewall, "is_elevated", return_value=True), \
                patch.object(linux_firewall, "_run_ufw", run):
            messages = linux_firewall.ensure_persistent_allow_rules([])
        self.assertEqual(run.call_count, len(linux_firewall.RULES) - 3)
        added = {call.args[0][-1] for call in run.call_args_list}
        self.assertEqual(added, {rule[-1] for rule in linux_firewall.RULES[3:]})
        self.assertTrue(any("补齐" in message for message in messages))

    def test_comments_from_numbered_status_count_toward_readiness(self):
        verbose = ("Status: active\n"
                   "Default: deny (incoming), deny (outgoing), deny (routed)\n")
        numbered = "\n".join(
            "[%2d] Anywhere ALLOW OUT Anywhere # %s" % (index + 1, rule[-1])
            for index, rule in enumerate(linux_firewall.RULES))
        run = Mock(return_value=Mock(returncode=0, stdout=numbered.encode()))
        with patch.object(linux_firewall, "is_linux_firewall_applicable",
                          return_value=True), \
                patch.object(linux_firewall, "_ufw_path", return_value="/usr/sbin/ufw"), \
                patch.object(linux_firewall, "ufw_status_text", return_value=verbose), \
                patch.object(linux_firewall, "_run_ufw", run):
            self.assertTrue(linux_firewall.persistent_allow_rules_ready([]))
        run.assert_called_once()

    def test_all_rules_present_is_ready_and_adds_nothing(self):
        status = self.status(len(linux_firewall.RULES))
        run = Mock(return_value=Mock(returncode=0, stdout=b""))
        with patch.object(linux_firewall, "is_linux_firewall_applicable",
                          return_value=True), \
                patch.object(linux_firewall, "_ufw_path", return_value="/usr/sbin/ufw"), \
                patch.object(linux_firewall, "ufw_status_text", return_value=status), \
                patch.object(linux_firewall, "_run_ufw", run):
            self.assertTrue(linux_firewall.persistent_allow_rules_ready([]))
            messages = linux_firewall.ensure_persistent_allow_rules([])
        run.assert_not_called()
        self.assertTrue(any("已存在" in message for message in messages))


class ArchiveVariantTests(unittest.TestCase):
    def test_exact_tag_segment_only(self):
        self.assertEqual(archive_variant(
            "LuXiaoGuan_v1.0.21_alpha_linux_mint-x64_20261223_120000.zip"),
            "linux_mint")
        self.assertEqual(archive_variant(
            "LuXiaoGuan_v1.0.21_alpha_linux-x64.zip"), "linux_debian")
        for name in ("LuXiaoGuan_v1.0.21_xlinux_mint-x64_20261223.zip",
                     "LuXiaoGuan_v1.0.21_linux_mint-x64evil.zip",
                     "LuXiaoGuan_v1.0.21_linux_mint-x64_linux_debian-x64.zip",
                     "LuXiaoGuan_v1.0.21.zip"):
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    archive_variant(name)


class PublishingPrepareVariantTests(unittest.TestCase):
    def setUp(self):
        try:
            from tests.test_linux_update_catalog import signed, PUBLIC
        except ImportError:
            self.skipTest("cryptography unavailable")
        self.signed, self.public = signed, PUBLIC
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def prepare(self, archive, descriptor):
        from scripts.publishing import application as publisher
        descriptor = dict(descriptor, archive=archive.name,
                          size=archive.stat().st_size,
                          sha256=publisher.sha256_file(archive))
        descriptor_path = self.root / "release.json"
        descriptor_path.write_text(json.dumps(descriptor), encoding="utf-8")
        sign = Mock(side_effect=self.signed)
        with patch.object(publisher, "ROOT", self.root), \
                patch.object(publisher, "metadata_path",
                             return_value=descriptor_path), \
                patch.object(publisher, "sign", sign), \
                patch.object(publisher, "PUBLIC_KEY", self.public), \
                patch.object(publisher, "gateway",
                             return_value="https://example.invalid"):
            try:
                return publisher.prepare(archive, "fixture notes"), sign
            except Exception:
                return sign

    def descriptor(self, **overrides):
        data = dict(schema=1, product="RouterManager", platform="linux-x64",
                    version=VERSION)
        data.update(overrides)
        return data

    def test_legacy_debian_and_mint_packages_prepare(self):
        archive = build_archive(self.root / "legacy", tag="linux-x64",
                                baseline_variant=None,
                                channel_platform="linux-x64",
                                admission_variant=None)
        (result, sign) = self.prepare(archive, self.descriptor())
        self.assertEqual(result[2]["variant"], "linux_debian")
        self.assertIn("/files/linux_debian-x64/", result[2]["url"])

        archive = build_archive(self.root / "mint", tag="linux_mint-x64",
                                baseline_variant="linux_mint",
                                channel_platform="linux_mint-x64",
                                admission_variant="linux_mint")
        (result, sign) = self.prepare(archive, self.descriptor(
            variant="linux_mint", mint_compatibility="linux-mint-21-and-22"))
        self.assertEqual(result[2]["variant"], "linux_mint")
        self.assertIn("/files/linux_mint-x64/", result[2]["url"])

    def test_mismatched_identity_rejected_before_signing(self):
        cases = [
            # Mint package, descriptor variant missing (would route Debian).
            (dict(tag="linux_mint-x64", baseline_variant="linux_mint",
                  channel_platform="linux_mint-x64",
                  admission_variant="linux_mint"),
             self.descriptor()),
            # Descriptor says Debian, baseline is Mint.
            (dict(tag="linux_debian-x64", baseline_variant="linux_mint",
                  channel_platform="linux_debian-x64",
                  admission_variant="linux_mint"),
             self.descriptor(variant="linux_debian")),
            # Descriptor says Mint, channel configuration says Debian.
            (dict(tag="linux_mint-x64", baseline_variant="linux_mint",
                  channel_platform="linux_debian-x64",
                  admission_variant="linux_mint"),
             self.descriptor(variant="linux_mint",
                             mint_compatibility="linux-mint-21-and-22")),
            # Channel identifier in descriptor platform.
            (dict(tag="linux_mint-x64", baseline_variant="linux_mint",
                  channel_platform="linux_mint-x64",
                  admission_variant="linux_mint"),
             self.descriptor(platform="linux_mint-x64", variant="linux_mint",
                             mint_compatibility="linux-mint-21-and-22")),
            # Mint 22-only / unknown / missing compatibility.
            (dict(tag="linux_mint-x64", baseline_variant="linux_mint",
                  channel_platform="linux_mint-x64",
                  admission_variant="linux_mint"),
             self.descriptor(variant="linux_mint",
                             mint_compatibility="linux-mint-22-only")),
            (dict(tag="linux_mint-x64", baseline_variant="linux_mint",
                  channel_platform="linux_mint-x64",
                  admission_variant="linux_mint"),
             self.descriptor(variant="linux_mint",
                             mint_compatibility="unknown-build-host")),
            (dict(tag="linux_mint-x64", baseline_variant="linux_mint",
                  channel_platform="linux_mint-x64",
                  admission_variant="linux_mint"),
             self.descriptor(variant="linux_mint")),
            # Invalid descriptor variant.
            (dict(tag="linux_debian-x64", baseline_variant="linux_debian",
                  channel_platform="linux_debian-x64",
                  admission_variant="linux_debian"),
             self.descriptor(variant="linux_other")),
        ]
        for number, (build, descriptor) in enumerate(cases):
            with self.subTest(case=number):
                archive = build_archive(self.root / ("case%d" % number), **build)
                sign = self.prepare(archive, descriptor)
                self.assertIsInstance(sign, Mock)
                sign.assert_not_called()


class MirroredLegacyChannelTests(unittest.TestCase):
    def publish(self, channel_platform, variant):
        from scripts.publishing import mirrored
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        archive = root / "LuXiaoGuan_v1.0.22.zip"
        archive.write_bytes(b"archive")
        url = "https://example.invalid/app-" + channel_platform + "-1.0.22/x.zip"
        payload = dict(platform="linux-x64", variant=variant, version="1.0.22",
                       sha256="a" * 64, size=7, url="https://example.invalid/x.zip",
                       mirrors=[url])
        manifest = root / "manifest.json"
        manifest.write_bytes(json.dumps({"payload": payload}).encode())
        switched, retired = [], []

        class FakeStorageAPI:
            def inventory(self):
                return {}

            def read(self, key):
                raise AssertionError("no current channel expected")

            def close(self):
                pass

        fake_publish = Mock(return_value=dict(status="published", channel="stable",
                                              version="1.0.22"))
        with patch.object(mirrored, "_snapshot_offline", return_value={}), \
                patch.object(mirrored.application, "prepare",
                             return_value=(archive, manifest, payload, {})), \
                patch.object(mirrored.application, "publish",
                             NS(__wrapped__=fake_publish)), \
                patch.object(mirrored.gh, "ensure_repository"), \
                patch.object(mirrored.gh, "upload_immutable", return_value=url), \
                patch.object(mirrored.gh, "switch_channel",
                             side_effect=lambda name, path: switched.append(name)
                             or "https://example.invalid/" + name), \
                patch.object(mirrored.gh, "retire_slot",
                             side_effect=lambda *args, **kwargs:
                             retired.append((args, kwargs))), \
                patch("scripts.publishing.storage_api.StorageAPI", FakeStorageAPI):
            result = mirrored.publish_app.__wrapped__(archive, "notes",
                                                      channel="stable")
        return result, switched, retired

    def test_debian_publication_syncs_legacy_github_channel_and_tags(self):
        result, switched, retired = self.publish("linux_debian-x64", "linux_debian")
        self.assertEqual(switched, ["linux_debian-x64-stable.json",
                                    "linux-x64-stable.json"])
        self.assertIn("legacy_github_manifest_url", result)
        self.assertEqual(retired[0][0][0], "app-linux_debian-x64-")
        self.assertEqual(retired[1][0][0], "app-linux-x64-")
        self.assertEqual(retired[1][1].get("current_version"), "1.0.22")

    def test_mint_publication_does_not_touch_legacy_channel(self):
        result, switched, retired = self.publish("linux_mint-x64", "linux_mint")
        self.assertEqual(switched, ["linux_mint-x64-stable.json"])
        self.assertNotIn("legacy_github_manifest_url", result)
        self.assertEqual(len(retired), 1)


class RetireLegacySlotTests(unittest.TestCase):
    def test_legacy_prefix_retires_against_renamed_current(self):
        from scripts.publishing import github_release as gh
        rows = [dict(tag_name=tag, body="Signed LuXiaoGuan release assets.",
                     published_at="2026-12-23T00:00:00Z")
                for tag in ("app-linux-x64-1.0.20", "app-linux-x64-1.0.22",
                            "app-linux_debian-x64-1.0.22")]
        with patch.object(gh, "api", return_value=rows), \
                patch.object(gh, "release", return_value={"assets": []}), \
                patch.object(gh, "command") as command:
            gh.retire_slot("app-linux-x64-", "app-linux_debian-x64-1.0.22",
                           "stable", current_version="1.0.22")
        command.assert_called_once_with(
            "release", "delete", "app-linux-x64-1.0.20",
            "--repo", gh.REPOSITORY, "--cleanup-tag", "--yes")


class AcceptVariantTests(unittest.TestCase):
    def accept(self, archive, report_variant, variant):
        from scripts import accept_linux_release as accept_module
        from scripts.publishing.application import sha256_file
        temp = Path(tempfile.mkdtemp())
        self.addCleanup(lambda: __import__("shutil").rmtree(temp, ignore_errors=True))
        report = dict(status="candidate-built-desktop-acceptance-pending",
                      archive=str(archive), version=VERSION,
                      sha256=sha256_file(archive))
        if report_variant is not None:
            report["variant"] = report_variant
        report_path = temp / "report.json"
        report_path.write_text(json.dumps(report), encoding="utf-8")
        with patch.object(accept_module, "inspect_runtime",
                          return_value={"ready": True}), \
                patch.dict(os.environ, {"DISPLAY": ":0"}):
            os.environ.pop("QT_QPA_PLATFORM", None)
            os.environ.pop("WAYLAND_DISPLAY", None)
            return accept_module.accept(report_path, variant)

    def test_accept_rejects_substring_tag_and_baseline_mismatch(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            archive = build_archive(root / "a", tag="xlinux_mint-x64",
                                    baseline_variant="linux_mint",
                                    channel_platform="linux_mint-x64",
                                    admission_variant="linux_mint")
            with self.assertRaisesRegex(ValueError, "tag"):
                self.accept(archive, "linux_mint", "linux_mint")
            archive = build_archive(root / "b", tag="linux_mint-x64",
                                    baseline_variant="linux_debian",
                                    channel_platform="linux_mint-x64",
                                    admission_variant="linux_debian")
            with self.assertRaisesRegex(ValueError, "variant"):
                self.accept(archive, "linux_mint", "linux_mint")


if __name__ == "__main__":
    unittest.main()
