"""APK plans and verified downloads must see the same official repositories."""
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from modules.capture_services.openwrt import apk_package_feed as feed
from modules.capture_services.openwrt.apk_offline import ApkOfflineInstaller, REMOTE_ROOT


ORIGIN = "https://downloads.openwrt.org/releases/25.12.6/"
TARGET_ROOT = ORIGIN + "targets/mediatek/filogic/"
ARCH_ROOT = ORIGIN + "packages/aarch64_cortex-a53/"
DEVICE = NS(version="25.12.6", package_manager="apk", distribution="OpenWrt",
            package_architecture="aarch64_cortex-a53", target="mediatek/filogic")


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


class RepositoryFixture:
    def __init__(self):
        self.profile = feed.normalize_apk_profile(DEVICE.version, DEVICE.package_architecture, "apk")
        self.rows = {
            "target": {"librt": "1.2.5-r5", "block-mount": "2026.05.23~16718b6e-r1"},
            "base": {"libcap": "2.69-r1", "tmux": "3.5a-r1"},
            "packages": {"ttyd": "1.7.7-r1", "aircrack-ng": "1.7-r4",
                         "libuv1": "1.48.0-r1", "libwebsockets-full": "4.4.1-r1"},
            "luci": {"luci-app-ttyd": "26.342.43300~beae246", "luci-app-filebrowser": "1.1.0-r1"},
        }
        self.objects, self.requested, self.uploads, self.commands = {}, [], [], []
        arch_sums, target_sums = [], []
        for name, base, adb_url in feed.adb_sources(self.profile, DEVICE.target):
            if not base.startswith("https://downloads.openwrt.org/"):
                continue
            self.objects[adb_url] = ("native-index:" + name).encode()
            json_rows = dict(self.rows[name])
            if "libuv1" in json_rows:
                json_rows["libuv"] = json_rows.pop("libuv1")
            self.objects[base + "index.json"] = json.dumps({"packages": json_rows}).encode()
            for package, version in self.rows[name].items():
                filename = feed.package_filename(package, version)
                raw = ("verified-package:" + name + ":" + filename).encode()
                self.objects[base + filename] = raw
                line = digest(raw) + " *" + ("packages" if name == "target" else name) + "/" + filename
                (target_sums if name == "target" else arch_sums).append(line)
        self.objects[ARCH_ROOT + "sha256sums"] = ("\n".join(arch_sums) + "\n").encode()
        # The target table also contains kmods; a basename match must not use those hashes.
        self.objects[TARGET_ROOT + "sha256sums"] = ("\n".join(target_sums) + "\n" +
            "0" * 64 + " *kmods/other-kernel/librt-1.2.5-r5.apk\n").encode()

    def fetch(self, url, **kwargs):
        self.requested.append(url)
        if url not in self.objects:
            raise RuntimeError("HTTP 404: " + url)
        return self.objects[url]

    def read_index(self, raw, *, names=None, cancel_event=None):
        source = raw.decode().removeprefix("native-index:")
        return [dict(name=name, version=version) for name, version in self.rows[source].items()
                if names is None or name in names]

    def run(self, root, planned, *, cancel=None, stop_at=None):
        def stage(name, command, *_):
            self.commands.append((name, command))
            if name == "apk_simulate_plan":
                return "\n".join(f"({i}/{len(planned)}) Installing {name} ({version})"
                                 for i, (name, version) in enumerate(planned, 1))
            return "OK:"

        def fetch(url, **kwargs):
            raw = self.fetch(url, **kwargs)
            if url == stop_at:
                cancel.set()
            return raw

        installer = ApkOfflineInstaller(stage, uploader=lambda src, dst: self.uploads.append(
            (dst, Path(src).read_bytes())), fetch=fetch)
        with patch("modules.capture_services.openwrt.apk_metadata.read_apk_index", side_effect=self.read_index), \
                patch("modules.capture_services.openwrt.optional_package_availability.read_apk_index", side_effect=self.read_index):
            return installer.install((planned[-1][0],), DEVICE, root, cancel)


class ApkTargetSourceTests(unittest.TestCase):
    def test_native_repositories_cover_target_and_architecture_without_crossing_branches(self):
        targets = ("mediatek/filogic", "mediatek/mt7622", "ramips/mt7621", "ipq40xx/generic",
                   "ipq806x/generic", "ipq807x/generic", "qualcommax/ipq807x", "ath79/generic",
                   "ath79/nand", "bcm53xx/generic", "bcm27xx/bcm2711", "mvebu/cortexa9",
                   "mvebu/cortexa53", "sunxi/cortexa53", "x86/64")
        for release in ("25.12.0", "25.12.6", "25.12.0-rc1", "25.12-SNAPSHOT", "SNAPSHOT"):
            profile = feed.normalize_apk_profile(release, "test_arch", "apk")
            for target in targets:
                with self.subTest(release=release, target=target):
                    adb = feed.adb_sources(profile, target)
                    self.assertEqual({f for f, _, _ in adb}, {"target", "base", "packages", "luci"})
                    self.assertTrue(all("/targets/" + target + "/packages/" in b
                                        for f, b, _ in adb if f == "target"))
                    self.assertFalse(any("/releases/packages-25.12/targets/" in u for _, _, u in adb))

    def test_unsafe_target_is_rejected_before_any_network(self):
        fixture = RepositoryFixture()
        for target in ("../filogic", "mediatek/../filogic", "/filogic", "mediatek", "a/b?c"):
            with self.subTest(target=target), self.assertRaises(ValueError):
                feed.download_adb_files(fixture.fetch, fixture.profile, target)
        self.assertEqual(fixture.requested, [])

    def test_legacy_architecture_callers_keep_their_sources_and_hash_keys(self):
        fixture = RepositoryFixture()
        merged = feed.merge_index(fixture.fetch, fixture.profile, require_complete=True)
        self.assertNotIn("librt", merged)
        sums = feed.fetch_sha256sums(fixture.fetch, fixture.profile)
        self.assertIn("ttyd-1.7.7-r1.apk", sums)
        self.assertTrue(all(isinstance(key, str) for key in sums))
        self.assertFalse(any("/targets/" in url for url in fixture.requested))

    def test_target_index_failure_is_reported_without_an_unknown_package_claim(self):
        fixture = RepositoryFixture()
        del fixture.objects[TARGET_ROOT + "packages/packages.adb"]
        with self.assertRaisesRegex(RuntimeError, "target"):
            feed.download_adb_files(fixture.fetch, fixture.profile, DEVICE.target)

    def test_native_names_override_logical_json_aliases_without_another_metadata_download(self):
        fixture = RepositoryFixture()
        indexes = feed.download_adb_files(fixture.fetch, fixture.profile, DEVICE.target)
        with patch("modules.capture_services.openwrt.apk_metadata.read_apk_index", side_effect=fixture.read_index):
            packages = feed.packages_from_adb(indexes, ("libuv1", "librt"))
        self.assertEqual(packages["libuv1"].base_url, ARCH_ROOT + "packages/")
        self.assertEqual(packages["librt"].feed, "target")
        self.assertEqual(set(packages), {"libuv1", "librt"})
        self.assertFalse(any(url.endswith("index.json") for url in fixture.requested))

    def test_successful_index_mirror_is_kept_for_the_package_location(self):
        fixture = RepositoryFixture()
        primary = TARGET_ROOT + "packages/packages.adb"
        archived = primary.replace("downloads.openwrt.org", "archive.openwrt.org")
        fixture.objects[archived] = fixture.objects.pop(primary)
        indexes = feed.download_adb_files(fixture.fetch, fixture.profile, DEVICE.target)
        with patch("modules.capture_services.openwrt.apk_metadata.read_apk_index", side_effect=fixture.read_index):
            packages = feed.packages_from_adb(indexes, ("librt",))
        self.assertEqual(packages["librt"].base_url + "packages.adb", archived)

    def test_target_hash_is_scoped_and_kmods_cannot_override_it(self):
        fixture = RepositoryFixture()
        filename = "librt-1.2.5-r5.apk"
        raw = fixture.objects[TARGET_ROOT + "packages/" + filename]
        fixture.objects[ARCH_ROOT + "sha256sums"] += ("1" * 64 + " *base/" + filename + "\n").encode()
        sums = feed.fetch_package_sha256sums(fixture.fetch, [
            feed.ApkPackage("librt", "1.2.5-r5", TARGET_ROOT + "packages/", "target"),
            feed.ApkPackage("librt", "1.2.5-r5", ARCH_ROOT + "base/", "base")])
        self.assertEqual(sums[("target", filename)], digest(raw))
        self.assertEqual(sums[("base", filename)], "1" * 64)
        self.assertNotIn(filename, sums)
        self.assertNotIn(TARGET_ROOT + "packages/sha256sums", fixture.requested)

    def test_scoped_hash_table_rejects_conflicting_package_entries(self):
        fixture = RepositoryFixture()
        fixture.objects[TARGET_ROOT + "sha256sums"] += ("1" * 64 + " *packages/librt-1.2.5-r5.apk\n").encode()
        with self.assertRaisesRegex(RuntimeError, "\u51b2\u7a81"):
            feed.fetch_package_sha256sums(fixture.fetch, [
                feed.ApkPackage("librt", "1.2.5-r5", TARGET_ROOT + "packages/", "target")])

    def test_branch_hashes_follow_the_successful_shared_package_tree(self):
        fixture = RepositoryFixture()
        root = "https://downloads.openwrt.org/releases/packages-25.12/aarch64_cortex-a53/"
        fixture.objects[root + "sha256sums"] = fixture.objects[ARCH_ROOT + "sha256sums"]
        package = feed.ApkPackage("ttyd", "1.7.7-r1", root + "packages/", "packages")
        sums = feed.fetch_package_sha256sums(fixture.fetch, [package])
        self.assertIn(("packages", "ttyd-1.7.7-r1.apk"), sums)
        self.assertEqual(fixture.requested, [root + "sha256sums"])

    def test_mixed_roots_retain_only_planned_hashes_and_ignore_unrelated_conflicts(self):
        fixture = RepositoryFixture()
        shared = "https://downloads.openwrt.org/releases/packages-25.12/aarch64_cortex-a53/"
        fixture.objects[shared + "sha256sums"] = fixture.objects[ARCH_ROOT + "sha256sums"] + (
            "1" * 64 + " *packages/unrelated-1.apk\n").encode()
        fixture.objects[ARCH_ROOT + "sha256sums"] += ("0" * 64 + " *packages/unrelated-1.apk\n").encode()
        packages = [feed.ApkPackage("tmux", "3.5a-r1", ARCH_ROOT + "base/", "base"),
                    feed.ApkPackage("ttyd", "1.7.7-r1", shared + "packages/", "packages")]
        sums = feed.fetch_package_sha256sums(fixture.fetch, packages)
        self.assertEqual(set(sums), {("base", "tmux-3.5a-r1.apk"), ("packages", "ttyd-1.7.7-r1.apk")})

    def test_target_hash_mirror_retry_keeps_the_selected_repository_path(self):
        fixture = RepositoryFixture()
        primary = TARGET_ROOT + "sha256sums"
        archived = primary.replace("downloads.openwrt.org", "archive.openwrt.org")
        fixture.objects[archived] = fixture.objects.pop(primary)
        package = feed.ApkPackage("librt", "1.2.5-r5", TARGET_ROOT + "packages/", "target")
        sums = feed.fetch_package_sha256sums(fixture.fetch, [package])
        self.assertEqual(set(sums), {("target", "librt-1.2.5-r5.apk")})
        self.assertEqual(fixture.requested, [primary, archived])


class ApkTargetInstallationTests(unittest.TestCase):
    def test_web_terminal_mixed_plan_downloads_verifies_and_uploads_both_sources(self):
        fixture = RepositoryFixture()
        planned = [(name, fixture.rows[source][name]) for source, name in (
            ("base", "libcap"), ("target", "librt"), ("packages", "libuv1"),
            ("packages", "libwebsockets-full"), ("packages", "ttyd"), ("luci", "luci-app-ttyd"))]
        with TemporaryDirectory() as root:
            self.assertEqual(fixture.run(root, planned), planned)
        self.assertIn((REMOTE_ROOT + "/target/librt-1.2.5-r5.apk",
                       fixture.objects[TARGET_ROOT + "packages/librt-1.2.5-r5.apk"]), fixture.uploads)
        self.assertTrue(any(dst == REMOTE_ROOT + "/packages/ttyd-1.7.7-r1.apk" for dst, _ in fixture.uploads))
        names = [name for name, _ in fixture.commands]
        self.assertEqual(names.count("apk_install"), 1)
        self.assertEqual(names[-1], "apk_cleanup")
        self.assertFalse(any(url.endswith("index.json") for url in fixture.requested))
        repo_command = next(command for name, command in fixture.commands if name == "apk_repos")
        self.assertIn(REMOTE_ROOT + "/target/packages.adb", repo_command)

    def test_mount_management_downloads_its_primary_package_from_target(self):
        fixture = RepositoryFixture()
        planned = [("block-mount", fixture.rows["target"]["block-mount"])]
        with TemporaryDirectory() as root:
            fixture.run(root, planned)
        self.assertTrue(any(dst.startswith(REMOTE_ROOT + "/target/block-mount-") for dst, _ in fixture.uploads))
        self.assertIn("apk_install", [name for name, _ in fixture.commands])

    def test_architecture_only_common_and_capture_packages_do_not_fetch_target_hashes(self):
        for source, name in (("base", "tmux"), ("packages", "aircrack-ng"),
                             ("packages", "ttyd"), ("luci", "luci-app-filebrowser")):
            with self.subTest(package=name), TemporaryDirectory() as root:
                fixture = RepositoryFixture()
                fixture.run(root, [(name, fixture.rows[source][name])])
                self.assertNotIn(TARGET_ROOT + "sha256sums", fixture.requested)
                self.assertIn("apk_install", [name for name, _ in fixture.commands])

    def test_missing_target_hash_or_wrong_bytes_never_uploads_packages_or_installs(self):
        for fault in ("missing_hash", "wrong_bytes", "hash_network_failure"):
            with self.subTest(fault=fault), TemporaryDirectory() as root:
                fixture = RepositoryFixture()
                if fault == "missing_hash":
                    fixture.objects[TARGET_ROOT + "sha256sums"] = (
                        "0" * 64 + " *packages/unrelated-1.apk\n" +
                        "0" * 64 + " *kmods/other-kernel/librt-1.2.5-r5.apk\n").encode()
                elif fault == "wrong_bytes":
                    fixture.objects[TARGET_ROOT + "packages/librt-1.2.5-r5.apk"] = b"bad bytes"
                else:
                    del fixture.objects[TARGET_ROOT + "sha256sums"]
                with self.assertRaises(RuntimeError):
                    fixture.run(root, [("librt", "1.2.5-r5")])
                self.assertFalse(any(dst.endswith(".apk") for dst, _ in fixture.uploads))
                self.assertNotIn("apk_install", [name for name, _ in fixture.commands])
                self.assertEqual(fixture.commands[-1][0], "apk_cleanup")

    def test_target_version_mismatch_stops_before_package_download(self):
        fixture = RepositoryFixture()
        with TemporaryDirectory() as root, self.assertRaises(ValueError):
            fixture.run(root, [("librt", "other-version")])
        self.assertFalse(any(url.endswith(".apk") for url in fixture.requested))
        self.assertNotIn("apk_install", [name for name, _ in fixture.commands])
        self.assertEqual(fixture.commands[-1][0], "apk_cleanup")

    def test_cancelled_target_hash_or_package_read_prevents_install_and_cleans_up(self):
        for suffix in ("sha256sums", "packages/librt-1.2.5-r5.apk"):
            with self.subTest(suffix=suffix), TemporaryDirectory() as root:
                fixture = RepositoryFixture()
                with self.assertRaises(RuntimeError):
                    fixture.run(root, [("librt", "1.2.5-r5")], cancel=Event(), stop_at=TARGET_ROOT + suffix)
                self.assertFalse(any(dst.endswith(".apk") for dst, _ in fixture.uploads))
                self.assertNotIn("apk_install", [name for name, _ in fixture.commands])
                self.assertEqual(fixture.commands[-1][0], "apk_cleanup")

    def test_corrupt_native_metadata_prevents_package_transfer_and_cleans_up(self):
        fixture = RepositoryFixture()
        fixture.read_index = lambda *_args, **_kwargs: (_ for _ in ()).throw(ValueError("Invalid ADB metadata"))
        with TemporaryDirectory() as root, self.assertRaisesRegex(ValueError, "Invalid ADB"):
            fixture.run(root, [("librt", "1.2.5-r5")])
        self.assertFalse(any(dst.endswith(".apk") for dst, _ in fixture.uploads))
        self.assertNotIn("apk_install", [name for name, _ in fixture.commands])
        self.assertEqual(fixture.commands[-1][0], "apk_cleanup")


if __name__ == "__main__":
    unittest.main()
