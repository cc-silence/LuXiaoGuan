"""Heavy update settings pages are constructed only on first selection."""
import unittest

from tests.test_standalone import APP
from tests import test_standalone as standalone


class SettingsLazyPageTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        standalone.StandaloneTests.setUpClass()
        cls.window = standalone.StandaloneTests.window

    @classmethod
    def tearDownClass(cls):
        standalone.StandaloneTests.tearDownClass()

    def tearDown(self):
        if self.window.settings_window is not None:
            self.window.settings_window.reject()
        APP.processEvents()

    def test_update_pages_are_deferred_until_selected(self):
        self.window.openSettingsWindow()
        settings = self.window.settings_window
        self.assertIsNone(settings.update_page)
        self.assertIsNone(settings.cracker_update_page)
        self.assertIsNone(settings.cross_system_download_page)
        self.assertEqual(settings.pages.count(), 5)
        settings.pages.setCurrentIndex(2)
        APP.processEvents()
        self.assertIsNotNone(settings.update_page)
        self.assertIsNone(settings.cracker_update_page)
        settings.pages.setCurrentIndex(3)
        APP.processEvents()
        self.assertIsNotNone(settings.cracker_update_page)
        settings.pages.setCurrentIndex(4)
        APP.processEvents()
        self.assertIsNotNone(settings.cross_system_download_page)
        self.assertEqual(settings.nav_panel.buttons[4].text(), "跨系统下载")
