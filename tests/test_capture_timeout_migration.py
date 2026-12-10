"""Timeout migration preserves each file and retries failed writes."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from modules.config_services.capture_settings_manager import CaptureSettingsManager
from modules.config_services.config_store import ConfigPair


class CaptureTimeoutMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.manager = CaptureSettingsManager()
        self.manager._primary_dir = self.root / "user"
        self.manager._mirror_dir = self.root / "app"
        self.pair = ConfigPair(self.root / "user/settings.json", self.root / "app/settings.json")
        self.pair_patch = patch.object(self.manager, "_split_pair", side_effect=(
            lambda name: self.pair if name == "openwrt_settings" else None))
        self.pair_patch.start()
        self.addCleanup(self.pair_patch.stop)

    def write(self, path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data), encoding="utf-8")

    def read(self, path):
        return json.loads(path.read_text(encoding="utf-8"))

    def test_both_copies_reset_without_changing_other_fields_or_recency(self):
        for path, timeout, stamp, scan in (
            (self.pair.primary, 120, 20, 30),
            (self.pair.mirror, 60, 10, 45),
        ):
            self.write(path, {"idle_timeout_seconds": timeout, "scan_seconds": scan,
                              "custom": {"keep": True}, "_winbox": {"last_write_ms": stamp}})
        before = self.pair.primary.read_bytes()
        result = self.manager.load()
        self.assertEqual(result["openwrt"]["scan_seconds"], 30)
        self.assertEqual(self.pair.primary.read_bytes(), before)
        self.assertEqual(self.read(self.pair.mirror), {
            "idle_timeout_seconds": 120, "scan_seconds": 45,
            "custom": {"keep": True}, "_winbox": {"last_write_ms": 10}})
        self.assertEqual(self.manager.load()["openwrt"]["scan_seconds"], 30)

    def test_mirror_failure_is_logged_and_save_retries_without_other_changes(self):
        original = {"idle_timeout_seconds": 60, "scan_seconds": 30, "custom": "keep"}
        for path in (self.pair.primary, self.pair.mirror):
            self.write(path, original)
        writer = self.manager._write_json_file

        def fail_mirror(path, content):
            if path == self.pair.mirror:
                raise PermissionError("read only")
            writer(path, content)

        with patch.object(self.manager, "_write_json_file", side_effect=fail_mirror):
            with self.assertLogs("modules.config_services.capture_settings_manager", "WARNING"):
                loaded = self.manager.load()
        self.assertTrue(self.manager._timeout_migration_pending)
        self.assertEqual(loaded["openwrt"]["idle_timeout_seconds"], 120)
        self.assertEqual(self.read(self.pair.mirror)["idle_timeout_seconds"], 60)
        self.manager.save(loaded)
        self.assertFalse(self.manager._timeout_migration_pending)
        for path in (self.pair.primary, self.pair.mirror):
            self.assertEqual(self.read(path), dict(original, idle_timeout_seconds=120))

    def test_primary_failure_still_cleans_mirror_and_retries_on_save(self):
        for path in (self.pair.primary, self.pair.mirror):
            self.write(path, {"idle_timeout_seconds": 180})
        writer = self.manager._write_json_file

        def fail_primary(path, content):
            if path == self.pair.primary:
                raise PermissionError("read only")
            writer(path, content)

        with patch.object(self.manager, "_write_json_file", side_effect=fail_primary):
            with self.assertLogs("modules.config_services.capture_settings_manager", "WARNING"):
                loaded = self.manager.load()
        self.assertTrue(self.manager._timeout_migration_pending)
        self.assertEqual(self.read(self.pair.mirror)["idle_timeout_seconds"], 120)
        self.manager.save(loaded)
        self.assertEqual(self.read(self.pair.primary)["idle_timeout_seconds"], 120)

    def test_legacy_file_reset_preserves_unrelated_values(self):
        path = self.root / "legacy.json"
        original = {"openwrt": {"idle_timeout_seconds": 60, "scan_seconds": 30}, "other": [1, 2]}
        self.write(path, original)
        manager = CaptureSettingsManager(path)
        self.assertEqual(manager.load()["openwrt"]["idle_timeout_seconds"], 120)
        original["openwrt"]["idle_timeout_seconds"] = 120
        self.assertEqual(self.read(path), original)

    def test_portable_single_copy_and_invalid_old_values(self):
        self.pair.primary = self.pair.mirror
        for old in (60, 180, "120", "bad", None, 0):
            with self.subTest(old=old):
                self.write(self.pair.primary, {"idle_timeout_seconds": old})
                self.manager.load()
                self.assertEqual(self.read(self.pair.primary), {"idle_timeout_seconds": 120})

    def test_missing_or_corrupt_files_are_not_overwritten(self):
        self.manager.load()
        self.assertFalse(self.pair.primary.exists())
        self.assertFalse(self.pair.mirror.exists())
        self.write(self.pair.primary, {"scan_seconds": 30})
        self.pair.mirror.parent.mkdir(parents=True, exist_ok=True)
        self.pair.mirror.write_bytes(b"{bad json")
        before = [path.read_bytes() for path in (self.pair.primary, self.pair.mirror)]
        self.assertEqual(self.manager.load()["openwrt"]["idle_timeout_seconds"], 120)
        self.assertEqual([path.read_bytes() for path in (self.pair.primary, self.pair.mirror)], before)


if __name__ == "__main__":
    unittest.main()
