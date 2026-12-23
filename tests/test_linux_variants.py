"""linux_debian / linux_mint variant naming and host admission contracts."""
import json
from pathlib import Path
import tempfile
import unittest
import zipfile
from scripts import build_cleanup as cleanup
from scripts import linux_runtime_check as check
from scripts.linux_variants import VARIANTS, build_host_compatibility, get_variant, stage_roots

ROOT = Path(__file__).resolve().parents[1]


class VariantNamingTests(unittest.TestCase):
    def test_variants_have_distinct_packaging_files_that_exist(self):
        seen = set()
        for name, variant in VARIANTS.items():
            for key in ("spec", "requirements", "ci_requirements"):
                self.assertTrue((ROOT / variant[key]).is_file(), variant[key])
                self.assertNotIn(variant[key], seen)
                seen.add(variant[key])
            self.assertIn(name, variant["archive_tag"])
            self.assertIn(name, variant["stage_root"])

    def test_unknown_variant_is_rejected(self):
        with self.assertRaises(ValueError):
            get_variant("linux")
        self.assertEqual(get_variant()["name"], "linux_debian")
        self.assertEqual(get_variant(None)["name"], "linux_debian")

    def test_specs_differ_only_in_variant_docstring(self):
        debian = (ROOT / VARIANTS["linux_debian"]["spec"]).read_text(encoding="utf-8").splitlines()
        mint = (ROOT / VARIANTS["linux_mint"]["spec"]).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(debian), len(mint))
        differing = [(a, b) for a, b in zip(debian, mint) if a != b]
        self.assertEqual(len(differing), 1)
        self.assertIn("linux_debian", differing[0][0])
        self.assertIn("linux_mint", differing[0][1])

    def test_requirement_pins_match_between_variants(self):
        debian = check.pinned_requirements(ROOT / VARIANTS["linux_debian"]["requirements"])
        mint = check.pinned_requirements(ROOT / VARIANTS["linux_mint"]["requirements"])
        self.assertEqual(debian, mint)


class MintHostAdmissionTests(unittest.TestCase):
    def test_mint_and_ubuntu2204_hosts_are_admitted(self):
        for release in ({"ID": "ubuntu", "VERSION_ID": "22.04"},
                        {"ID": "ubuntu", "VERSION_ID": "24.04"},
                        {"ID": "linuxmint", "VERSION_ID": "21.3"},
                        {"ID": "linuxmint", "VERSION_ID": "22"}):
            with self.subTest(release=release):
                self.assertEqual(
                    check.host_errors("Linux", release, (3, 10, 12),
                                      "CPython", "x86_64", "linux_mint"), [])

    def test_other_hosts_are_not_certified_for_mint(self):
        cases = [
            ("Linux", {"ID": "ubuntu", "VERSION_ID": "24.04"}, (3, 12, 3)),
            ("Linux", {"ID": "ubuntu", "VERSION_ID": "23.10"}, (3, 10, 12)),
            ("Linux", {"ID": "debian", "VERSION_ID": "12"}, (3, 10, 22)),
            ("Linux", {"ID": "linuxmint", "VERSION_ID": "20.3"}, (3, 8, 10)),
            ("Linux", {"ID": "ubuntu", "VERSION_ID": "22.04"}, (3, 11, 0)),
            ("Windows", {}, (3, 10, 12)),
        ]
        for system, release, version in cases:
            with self.subTest(release=release, version=version):
                self.assertTrue(check.host_errors(
                    system, release, version, "CPython", "x86_64", "linux_mint"))

    def test_debian_admission_is_unchanged_by_variant_parameter(self):
        self.assertEqual(check.host_errors(
            "Linux", {"ID": "debian", "VERSION_ID": "12"}, (3, 10, 22),
            "CPython", "x86_64", "linux_debian"), [])
        self.assertTrue(check.host_errors(
            "Linux", {"ID": "ubuntu", "VERSION_ID": "22.04"}, (3, 10, 12),
            "CPython", "x86_64", "linux_debian"))


class VariantCleanupTests(unittest.TestCase):
    def _stage(self, root, relative_root, stamp):
        stage = root / relative_root / ("1.3.8_alpha_20261223_" + stamp + "_abcd1234")
        stage.mkdir(parents=True)
        archive = stage / "candidate.zip"
        with zipfile.ZipFile(archive, "w") as zipped:
            zipped.writestr("LuXiaoGuan/test", b"fixture")
        report = dict(status=cleanup.LINUX_COMPLETE, platform="linux-x64",
                      archive=str(archive), sha256=cleanup.digest(archive),
                      zip_crc_verified=True)
        (stage / "report.json").write_text(json.dumps(report), encoding="utf-8")
        return stage

    def test_cleanup_never_deletes_the_other_variant(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder).resolve()
            mint_old = self._stage(root, "build/linux_mint/releases", "100000")
            mint_new = self._stage(root, "build/linux_mint/releases", "110000")
            debian = self._stage(root, "build/linux_debian/releases", "100000")
            legacy = self._stage(root, "build/debian12/releases", "090000")
            result = cleanup.cleanup_linux_candidates(root, mint_new)
            self.assertEqual(result["retained"], str(mint_new))
            self.assertFalse(mint_old.exists())
            self.assertTrue(debian.exists())
            self.assertTrue(legacy.exists())

    def test_stage_roots_include_legacy_debian_root(self):
        self.assertEqual(stage_roots("linux_debian"),
                         ("build/linux_debian/releases", "build/debian12/releases"))
        self.assertEqual(stage_roots("linux_mint"), ("build/linux_mint/releases",))


class BuildHostCompatibilityTests(unittest.TestCase):
    def test_mint21_base_build_runs_on_both_mint_releases(self):
        for release in ({"ID": "ubuntu", "VERSION_ID": "22.04"},
                        {"ID": "linuxmint", "VERSION_ID": "21.3"}):
            self.assertEqual(build_host_compatibility("linux_mint", release),
                             "linux-mint-21-and-22")

    def test_mint22_base_build_is_mint22_only(self):
        for release in ({"ID": "ubuntu", "VERSION_ID": "24.04"},
                        {"ID": "linuxmint", "VERSION_ID": "22"}):
            self.assertEqual(build_host_compatibility("linux_mint", release),
                             "linux-mint-22-only")

    def test_debian_variant_has_no_mint_compatibility_claim(self):
        self.assertIsNone(build_host_compatibility(
            "linux_debian", {"ID": "debian", "VERSION_ID": "12"}))
        self.assertEqual(build_host_compatibility("linux_mint", {}),
                         "unknown-build-host")


class UpdateChannelSplitTests(unittest.TestCase):
    def test_variant_channels_are_independent_and_legacy_is_debian(self):
        from modules.app_update_services.release_targets import (
            APPLICATION_CHANNELS, LEGACY_LINUX_CHANNELS, channel_key,
            channel_platform, channel_variant, manifest_endpoint, payload_platform)
        self.assertEqual(channel_key("linux_debian-x64", "stable"),
                         "channel/linux_debian-x64/stable.json")
        self.assertEqual(channel_key("linux_mint-x64", "alpha"),
                         "channel/linux_mint-x64/alpha.json")
        self.assertEqual(channel_key("linux-x64", "stable"),
                         "channel/linux_debian-x64/stable.json")
        self.assertEqual(set(LEGACY_LINUX_CHANNELS.values()),
                         {("linux_debian-x64", "stable"), ("linux_debian-x64", "alpha")})
        self.assertEqual(channel_platform({"platform": "linux-x64"}), "linux_debian-x64")
        self.assertEqual(channel_platform(
            {"platform": "linux-x64", "variant": "linux_mint"}), "linux_mint-x64")
        self.assertEqual(payload_platform("linux_mint-x64"), "linux-x64")
        self.assertEqual(channel_variant("linux-x64"), "linux_debian")
        self.assertEqual(manifest_endpoint("linux_mint-x64"),
                         "/manifest?platform=linux_mint-x64")
        linux_slots = [k for k in APPLICATION_CHANNELS if "linux" in k]
        self.assertEqual(len(linux_slots), 4)

    def test_manifest_variant_round_trip_and_rejection(self):
        from tests.test_linux_update_catalog import signed, PUBLIC
        from modules.app_update_services.manifest import verify_manifest
        payload = dict(schema=1, product="RouterManager", platform="linux-x64",
                       variant="linux_mint", version="1.0.9", notes="",
                       url="https://example.invalid/files/linux_mint-x64/x.zip",
                       sha256="a" * 64, size=7,
                       published_at="2026-12-23T12:00:00+08:00")
        release = verify_manifest(signed(payload), PUBLIC, expected_platform="linux-x64")
        self.assertEqual(release.variant, "linux_mint")
        with self.assertRaises(ValueError):
            verify_manifest(signed(dict(payload, variant="linux_other")), PUBLIC,
                            expected_platform="linux-x64")

    def test_checker_keeps_mint_variant_from_baseline(self):
        # Regression: _load_revision ran before the default variant was
        # assigned, so the default overwrote a Mint baseline with Debian.
        import json, tempfile
        from pathlib import Path
        from modules.app_update_services.checker import UpdateChecker
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "resources").mkdir(); (root / "cfg").mkdir()
            (root / "resources/app-update-baseline.json").write_text(json.dumps(
                {"version": "1.3.8", "variant": "linux_mint", "resource_revision": 0}))
            checker = UpdateChecker("1.3.9", root / "cfg/x.json")
            self.assertEqual(checker._linux_variant, "linux_mint")


if __name__ == "__main__":
    unittest.main()
