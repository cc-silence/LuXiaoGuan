import os
import sys
import unittest
from unittest.mock import patch
from pathlib import Path
from tempfile import TemporaryDirectory

from modules.platform_services.desktop_environment import system_desktop_environment


class DesktopEnvironmentTests(unittest.TestCase):
    def test_frozen_launch_restores_original_and_preserves_desktop_session(self):
        source = {"LD_LIBRARY_PATH": "/bundle", "LD_LIBRARY_PATH_ORIG": "/system",
                  "DBUS_SESSION_BUS_ADDRESS": "desktop-session"}
        with patch.dict(os.environ, source, clear=True), patch.object(sys, "frozen", True, create=True):
            result = system_desktop_environment()
            self.assertEqual(result["LD_LIBRARY_PATH"], "/system")
            self.assertEqual(result["DBUS_SESSION_BUS_ADDRESS"], "desktop-session")
            self.assertNotIn("LD_LIBRARY_PATH_ORIG", result)
            self.assertEqual(os.environ["LD_LIBRARY_PATH"], "/bundle")

    def test_frozen_launch_removes_library_path_without_original(self):
        with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/bundle"}, clear=True), patch.object(sys, "frozen", True, create=True):
            self.assertNotIn("LD_LIBRARY_PATH", system_desktop_environment())

    def test_source_launch_preserves_environment(self):
        with patch.dict(os.environ, {"LD_LIBRARY_PATH": "/custom"}, clear=True), patch.object(sys, "frozen", False, create=True):
            self.assertEqual(system_desktop_environment(), dict(os.environ))

    def test_only_bundled_qt_plugin_paths_are_removed(self):
        with TemporaryDirectory() as folder:
            bundle = Path(folder) / "bundle"
            system = Path(folder) / "system-plugins"
            source = {"QT_PLUGIN_PATH": os.pathsep.join((str(bundle / "plugins"), str(system))),
                      "QT_QPA_PLATFORM_PLUGIN_PATH": str(bundle / "platforms")}
            with patch.dict(os.environ, source, clear=True), patch.object(sys, "frozen", True, create=True), patch.object(sys, "_MEIPASS", str(bundle), create=True):
                result = system_desktop_environment()
                self.assertEqual(result["QT_PLUGIN_PATH"], str(system))
                self.assertNotIn("QT_QPA_PLATFORM_PLUGIN_PATH", result)
