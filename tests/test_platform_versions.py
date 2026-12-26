"""Per-platform application version source and runtime selection."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from modules import platform_versions as versions


class PlatformVersionTests(unittest.TestCase):
    def test_committed_versions_are_selected_explicitly(self):
        self.assertEqual(versions.version_for('windows'), '1.3.11_alpha')
        self.assertEqual(versions.version_for('linux', 'linux_debian'), '1.3.9_alpha')
        self.assertEqual(versions.version_for('linux', 'linux_mint'), '1.3.8_alpha')
        with self.assertRaises(ValueError):
            versions.version_for('linux', 'unknown')

    def test_linux_source_runtime_uses_detected_variant_and_has_generic_fallback(self):
        with patch.object(versions.sys, 'platform', 'linux'), \
                patch.object(versions.platform, 'system', return_value='Linux'), \
                patch.object(versions, '_bundled_linux_variant', return_value=None), \
                patch('modules.platform_services.linux_update_admission.platform.freedesktop_os_release',
                      return_value={'ID': 'linuxmint', 'VERSION_ID': '22.1'}):
            self.assertEqual(versions.runtime_version(), '1.3.8_alpha')
        with patch.object(versions.sys, 'platform', 'linux'), \
                patch.object(versions.platform, 'system', return_value='Linux'), \
                patch.object(versions, '_bundled_linux_variant', return_value=None), \
                patch('modules.platform_services.linux_update_admission.platform.freedesktop_os_release',
                      side_effect=OSError):
            self.assertEqual(versions.runtime_version(), '1.3.9_alpha')

    def test_packaged_runtime_uses_existing_baseline_variant(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            resource = root / 'resources'
            resource.mkdir()
            (resource / 'app-update-baseline.json').write_text(
                json.dumps({'variant': 'linux_mint'}), encoding='utf-8')
            with patch.object(versions.sys, 'frozen', True, create=True), \
                    patch.object(versions.sys, 'executable', str(root / 'LuXiaoGuan')), \
                    patch.object(versions.sys, 'platform', 'linux'), \
                    patch.object(versions.platform, 'system', return_value='Linux'):
                self.assertEqual(versions.runtime_version(), '1.3.8_alpha')

    def test_windows_runtime_and_builders_keep_windows_version(self):
        with patch.object(versions.sys, 'platform', 'win32'):
            self.assertEqual(versions.runtime_version(), '1.3.11_alpha')
        from scripts import build_release
        self.assertEqual(build_release.app_version(), '1.3.11_alpha')

    def test_linux_builder_selects_each_variant_version(self):
        from scripts import build_linux_release
        self.assertEqual(build_linux_release.application_version(Path('.'), 'linux_debian'), '1.3.9_alpha')
        self.assertEqual(build_linux_release.application_version(Path('.'), 'linux_mint'), '1.3.8_alpha')


if __name__ == '__main__':
    unittest.main()
