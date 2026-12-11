"""Linux proxy settings lifecycle, with the Windows eager policy preserved."""
import configparser
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent, QObject, Signal
from PySide6.QtWidgets import QApplication, QFrame

from modules import resources_rc  # noqa: F401
from modules.config_services.proxy_config_manager import ProxyConfigManager
from modules.settings_pages.proxy_settings_page import build_proxy_page
from modules.ui_scale_manager import UiScaleManager
from router_app.settings import RouterSettings


APP = QApplication.instance() or QApplication([])


class _Shortcuts(QObject):
    activityChanged = Signal(bool)
    active = False

    def add_manually(self):
        pass


class _Owner(QFrame):
    def __init__(self):
        super().__init__()
        config = configparser.ConfigParser()
        config.read_dict({"ui": {}, "runtime": {}})
        self.scale_manager = UiScaleManager()
        self.theme_name = "dark.qss"
        self.config_manager = Mock()
        self.config_manager.theme_path.return_value = None
        self.runtime = SimpleNamespace(
            config=config, desktop_shortcuts=_Shortcuts(self),
            app_updates=Mock(), cracker_updates=Mock(),
        )

    def apply_appearance(self, scale, family, theme):
        self.scale_manager = UiScaleManager(scale, family)
        self.theme_name = theme


class LinuxSettingsLazyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.proxy_path = Path(self.temp.name) / "proxy.json"
        self.owner = _Owner()
        self.addCleanup(self._delete_owner)
        self._start_patch(patch("router_app.settings.sys", SimpleNamespace(platform="linux")))
        self.manager_factory = self._start_patch(patch(
            "router_app.settings.ProxyConfigManager",
            side_effect=lambda: ProxyConfigManager(self.proxy_path),
        ))
        self.builder = self._start_patch(patch("router_app.settings.build_proxy_page", wraps=build_proxy_page))

    def _start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def _delete_owner(self):
        self.owner.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        APP.processEvents()

    def _settings(self):
        return RouterSettings(self.owner)

    def test_global_page_and_close_do_not_create_or_load_proxy(self):
        settings = self._settings()
        finished = Mock()
        settings.finished.connect(finished)
        self.assertEqual(settings.pages.count(), 4)
        self.assertEqual(settings.pages.currentIndex(), 0)
        self.assertFalse(hasattr(settings, "proxy_config_manager"))
        self.assertFalse(hasattr(settings, "_proxy_flush_fn"))
        self.assertIsNone(settings.update_page)
        self.assertIsNone(settings.cracker_update_page)
        settings.accept()
        settings.reject()
        self.assertEqual(finished.call_args_list, [call(1), call(0)])
        self.manager_factory.assert_not_called()
        self.builder.assert_not_called()
        self.assertFalse(self.proxy_path.exists())

    def test_first_proxy_selection_builds_once_without_reentrant_update_selection(self):
        settings = self._settings()
        update_placeholders = list(settings._deferred_page_placeholders)
        indices = []
        settings.pages.currentChanged.connect(indices.append)
        settings.nav_panel.buttons[1].click()
        page = settings.pages.currentWidget()
        self.assertEqual(indices, [1])
        self.assertEqual(settings.pages.currentIndex(), 1)
        self.assertEqual(settings.pages.count(), 4)
        self.assertTrue(settings.nav_panel.buttons[1].isChecked())
        self.assertIsNone(settings._proxy_page_placeholder)
        self.assertIsNone(settings.update_page)
        self.assertIsNone(settings.cracker_update_page)
        self.assertEqual(settings._deferred_page_placeholders, update_placeholders)
        settings.pages.setCurrentIndex(0)
        settings.pages.setCurrentIndex(1)
        self.assertIs(settings.pages.currentWidget(), page)
        self.manager_factory.assert_called_once_with()
        self.builder.assert_called_once_with(settings, immediate=True)

    def test_proxy_reads_latest_file_when_first_selected(self):
        settings = self._settings()
        manager = ProxyConfigManager(self.proxy_path)
        manager.set_proxy({"http_host": "127.0.0.1", "http_port": "8231"})
        manager.save()
        settings.pages.setCurrentIndex(1)
        self.assertEqual(settings.proxy_inputs["http_port"].text(), "8231")

    def test_edit_saves_immediately_and_pending_edit_flushes_on_close_and_reopen(self):
        settings = self._settings()
        settings.pages.setCurrentIndex(1)
        settings.proxy_inputs["http_port"].setText("8232")
        settings.proxy_inputs["http_port"].editingFinished.emit()
        self.assertEqual(ProxyConfigManager(self.proxy_path).get_http_url(), "http://127.0.0.1:8232")
        settings.proxy_inputs["http_port"].setText("8233")
        settings.reject()
        self.assertEqual(ProxyConfigManager(self.proxy_path).get_http_url(), "http://127.0.0.1:8233")
        settings.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        reopened = self._settings()
        self.assertFalse(hasattr(reopened, "_proxy_flush_fn"))
        self.assertEqual(self.manager_factory.call_count, 1)
        reopened.pages.setCurrentIndex(1)
        self.assertEqual(reopened.proxy_inputs["http_port"].text(), "8233")
        self.assertEqual(self.manager_factory.call_count, 2)

    def test_invalid_edit_blocks_close_and_disk_failure_can_retry(self):
        settings = self._settings()
        settings.pages.setCurrentIndex(1)
        settings.proxy_inputs["http_port"].setText("8234")
        settings.proxy_inputs["http_port"].editingFinished.emit()
        before = self.proxy_path.read_bytes()
        finished = Mock()
        settings.finished.connect(finished)
        settings.proxy_inputs["http_port"].setText("70000")
        settings.pages.setCurrentIndex(0)
        settings.reject()
        finished.assert_not_called()
        self.assertEqual(settings.pages.currentIndex(), 1)
        self.assertEqual(self.proxy_path.read_bytes(), before)
        settings.proxy_inputs["http_port"].setText("8235")
        with patch.object(settings.proxy_config_manager, "save", side_effect=OSError("fixture")):
            settings.accept()
        finished.assert_not_called()
        self.assertEqual(self.proxy_path.read_bytes(), before)
        settings.accept()
        finished.assert_called_once_with(1)
        self.assertEqual(ProxyConfigManager(self.proxy_path).get_http_url(), "http://127.0.0.1:8235")

    def test_new_proxy_page_receives_metrics_with_cached_appearance_and_renders(self):
        self.owner.resize(900, 720)
        self.owner.show()
        for theme in ("dark.qss", "light.qss"):
            for scale in (100, 175):
                with self.subTest(theme=theme, scale=scale):
                    settings = self._settings()
                    self.owner.apply_appearance(scale, "Consolas", theme)
                    settings.sync_appearance()
                    key = settings._appearance_key
                    manager = settings.scale_manager
                    with patch.object(manager, "apply_bound_metrics", wraps=manager.apply_bound_metrics) as metrics:
                        settings.pages.setCurrentIndex(1)
                    page = settings.pages.currentWidget()
                    metrics.assert_called_once_with(page)
                    self.assertEqual(settings._appearance_key, key)
                    self.assertEqual(settings.proxy_enabled_check.minimumHeight(), manager.px(28))
                    self.assertEqual(UiScaleManager.for_widget(page).global_scale, scale)
                    settings.resize(760, 650)
                    settings.show()
                    APP.processEvents()
                    self.assertFalse(settings.grab().isNull())
                    self.assertTrue(settings.proxy_inputs["http_port"].isVisible())
                    settings.hide()
                    settings.deleteLater()
                    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_update_pages_keep_existing_lazy_policy_without_loading_proxy(self):
        settings = self._settings()
        with patch("modules.settings_pages.app_update_page.AppUpdatePage", side_effect=lambda _service, parent: QFrame(parent)) as app_page, patch(
            "modules.settings_pages.cracker_update_page.CrackerUpdatePage",
            side_effect=lambda _service, parent: QFrame(parent),
        ) as cracker_page:
            settings.pages.setCurrentIndex(2)
            self.assertIsNotNone(settings.update_page)
            self.assertIsNone(settings.cracker_update_page)
            settings.pages.setCurrentIndex(3)
            self.assertIsNotNone(settings.cracker_update_page)
            settings.pages.setCurrentIndex(2)
            app_page.assert_called_once()
            cracker_page.assert_called_once()
        self.manager_factory.assert_not_called()
        self.builder.assert_not_called()

    def test_windows_policy_still_builds_proxy_before_selection_and_flushes(self):
        with patch("router_app.settings.sys", SimpleNamespace(platform="win32")):
            settings = self._settings()
        self.assertEqual(settings.pages.currentIndex(), 0)
        self.manager_factory.assert_called_once_with()
        self.builder.assert_called_once_with(settings, immediate=True)
        self.assertTrue(callable(settings._proxy_flush_fn))
        self.assertIsNone(settings._proxy_page_placeholder)
        self.assertIsNone(settings.update_page)
        self.assertIsNone(settings.cracker_update_page)
        settings.proxy_inputs["http_port"].setText("8236")
        settings.accept()
        self.assertEqual(ProxyConfigManager(self.proxy_path).get_http_url(), "http://127.0.0.1:8236")


if __name__ == "__main__":
    unittest.main()
