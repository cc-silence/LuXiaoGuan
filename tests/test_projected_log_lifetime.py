"""The Windows log policy keeps deferred rendering tied to its receiver."""
import os
import sys
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication
from shiboken6 import isValid
from modules.common_widgets.projected_log_edit import ProjectedLogEdit


APP = QApplication.instance() or QApplication([])


class ProjectedLogLifetimeTests(unittest.TestCase):
    def setUp(self):
        # Select the actual Windows class; the Linux factory has its own policy.
        self.box = ProjectedLogEdit()
        self.addCleanup(self._delete)
        self.box.show()
        APP.processEvents()
        self.box.insertPlainText("old")
        self.renders = []
        self.box.projectionRequested.connect(self._render)

    def _render(self):
        self.renders.append(True)
        self.box.setPlainText("latest")

    def _delete(self):
        if isValid(self.box):
            self.box.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)

    def test_destroyed_receiver_drops_queued_refresh(self):
        self.box.invalidate_projection()
        errors = []
        with patch.object(sys, "excepthook", side_effect=lambda *args: errors.append(args)):
            self._delete()
            self.assertFalse(isValid(self.box))
            APP.processEvents()
        self.assertEqual(errors, [])
        self.assertEqual(self.renders, [])

    def test_refresh_remains_deferred_and_coalesces(self):
        for _ in range(5):
            self.box.invalidate_projection()
        self.assertEqual(self.renders, [])
        self.assertTrue(self.box.document().isEmpty())
        APP.processEvents()
        self.assertEqual(self.renders, [True])
        self.assertEqual(self.box.toPlainText(), "latest")

    def test_read_before_delivery_does_not_render_twice(self):
        self.box.invalidate_projection()
        self.assertEqual(self.box.toPlainText(), "latest")
        APP.processEvents()
        self.assertEqual(self.renders, [True])

    def test_clear_before_delivery_keeps_empty_document(self):
        self.box.invalidate_projection()
        self.box.clear()
        APP.processEvents()
        self.assertEqual(self.renders, [])
        self.assertTrue(self.box.document().isEmpty())


class FloatingLogControlLifetimeTests(unittest.TestCase):
    def test_destroyed_panel_drops_initial_overlay_positioning(self):
        from modules import resources_rc  # noqa: F401
        from modules.main_pages.info_panel import InfoPanel
        panel = InfoPanel(floating_zoom_controls=True)
        panel.deleteLater()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
        self.assertFalse(isValid(panel))
        errors = []
        with patch.object(sys, "excepthook", side_effect=lambda *args: errors.append(args)):
            APP.processEvents()
        self.assertEqual(errors, [])

    def test_live_overlay_keeps_bottom_right_position(self):
        from modules import resources_rc  # noqa: F401
        from modules.main_pages.info_panel import InfoPanel
        panel = InfoPanel(floating_zoom_controls=True)
        try:
            panel.resize(640, 360)
            panel.show()
            APP.processEvents()
            overlay, box = panel.zoom_overlay, panel.info_box
            self.assertEqual(overlay.x(), max(0, box.width() - overlay.width()))
            self.assertEqual(overlay.y(), max(0, box.height() - overlay.height()))
        finally:
            panel.deleteLater()
            QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
