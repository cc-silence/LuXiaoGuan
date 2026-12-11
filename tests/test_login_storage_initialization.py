"""Storage failure must not abort construction of its own feedback interface."""
import os
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid
from modules import resources_rc  # noqa: F401
from modules.capture_services.capture_service import CaptureService
from modules.main_pages.info_panel import InfoPanel
from modules.main_pages.packet_capture.openwrt.router_login_page import RouterLoginPage
from modules.platform_services.credentials import CredentialError


APP = QApplication.instance() or QApplication([])


class LoginStorageInitializationTests(unittest.TestCase):
    def setUp(self):
        self.service = CaptureService()
        self.widgets = []
        self.addCleanup(self._cleanup)

    def _cleanup(self):
        for widget in self.widgets:
            if isValid(widget):
                widget.deleteLater()
        self.service.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        APP.processEvents()

    def _page(self):
        info = InfoPanel()
        info.append_info = Mock()
        self.widgets.append(info)
        page = RouterLoginPage(self.service, dict(host="192.0.2.1", port=22,
                               user="root", remember_password=True), info_panel=info)
        self.widgets.append(page)
        return page, info

    def test_linux_immediate_queue_rejection_reports_error_and_opens_page(self):
        with patch("modules.main_pages.packet_capture.openwrt.login_credentials.is_linux", return_value=True), \
                patch.object(self.service.credentials, "submit", side_effect=CredentialError("busy")):
            page, info = self._page()
        self.assertEqual(page._credential_ui.pending, 0)
        self.assertEqual(page.connection.password.text(), "")
        self.assertTrue(page.connection.remember_password.isChecked())
        info.append_info.assert_called_once()
        self.assertEqual(info.append_info.call_args.args[1], "error")

    def test_windows_immediate_read_failure_reports_error_and_opens_page(self):
        with patch("modules.main_pages.packet_capture.openwrt.login_credentials.is_linux", return_value=False), \
                patch.object(self.service, "load_saved_openwrt_password", side_effect=OSError("unavailable")):
            page, info = self._page()
        self.assertEqual(page.connection.password.text(), "")
        info.append_info.assert_called_once()
        self.assertEqual(info.append_info.call_args.args[1], "error")

    def test_memory_password_still_avoids_storage_on_both_policies(self):
        self.service.set_openwrt_password("synthetic memory password")
        for linux in (False, True):
            with self.subTest(linux=linux), \
                    patch("modules.main_pages.packet_capture.openwrt.login_credentials.is_linux", return_value=linux), \
                    patch.object(self.service.credentials, "submit") as submit, \
                    patch.object(self.service, "load_saved_openwrt_password") as load:
                page, info = self._page()
                self.assertEqual(page.connection.password.text(), "synthetic memory password")
                submit.assert_not_called()
                load.assert_not_called()
                info.append_info.assert_not_called()
