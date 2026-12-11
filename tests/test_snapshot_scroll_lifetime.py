"""Deferred scroll restoration belongs to its page, including during teardown."""
import os
import sys
import unittest
from unittest.mock import Mock, patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid
from modules import resources_rc  # noqa: F401
from modules.capture_services.capture_service import CaptureService
from modules.main_pages.packet_capture.openwrt.router_login_page import RouterLoginPage
from modules.main_pages.packet_capture.openwrt.router_dependency_page import RouterDependencyPage


APP = QApplication.instance() or QApplication([])


class SnapshotScrollLifetimeTests(unittest.TestCase):
    def setUp(self):
        self.service = CaptureService()
        self.service._start_openwrt_worker = Mock()
        self.addCleanup(self._delete, self.service)

    @staticmethod
    def _delete(widget):
        if isValid(widget):
            widget.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def _page(self, kind):
        with patch.object(RouterLoginPage, "_load_saved_password"):
            page = kind(self.service, dict(host="192.0.2.1", port=22, user="root",
                                           remember_password=False))
        self.addCleanup(self._delete, page)
        APP.processEvents()
        return page

    def test_destroyed_page_drops_pending_scroll_restoration(self):
        for kind in (RouterLoginPage, RouterDependencyPage):
            with self.subTest(page=kind.__name__):
                page = self._page(kind)
                errors = []
                with patch.object(sys, "excepthook", side_effect=lambda *args: errors.append(args)):
                    for _ in range(3):
                        page.apply_snapshot(self.service.openwrt_snapshot)
                    self._delete(page)
                    self.assertFalse(isValid(page))
                    APP.processEvents()
                self.assertEqual(errors, [])

    def test_live_page_restores_latest_snapshot_position(self):
        for kind in (RouterLoginPage, RouterDependencyPage):
            with self.subTest(page=kind.__name__):
                page = self._page(kind)
                bar = page.scroll_area.verticalScrollBar()
                bar.setRange(0, 200)
                bar.setValue(42)
                page.apply_snapshot(self.service.openwrt_snapshot)
                bar.setValue(73)
                page.apply_snapshot(self.service.openwrt_snapshot)
                bar.setValue(0)
                APP.processEvents()
                self.assertEqual(bar.value(), 73)
